"""Real loopback WebSockets on both sides. MAP, Harness and VLM are simulated."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_guide import Guide, bridge, init, ok, packet, plan

try:
    import websockets
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve
    SUPPORTED = int(websockets.__version__.split(".")[0]) >= 15
except ImportError:
    SUPPORTED = False


@unittest.skipUnless(SUPPORTED, "loopback requires websockets >= 15")
class Loopback(unittest.IsolatedAsyncioTestCase):
    async def test_native_audio_mode_is_accepted_and_returns_spoken_audio(self):
        g = Guide()
        seen, errors = {}, []

        async def cloud(ws):
            try:
                seen["path"] = ws.request.path
                await ws.send(json.dumps({"type": "session.created"}))
                initial = json.loads(await asyncio.wait_for(ws.recv(), 3))
                seen["input_mode"] = initial["payload"]["input_mode"]
                await ws.send(json.dumps({"type": "response.spoken.delta", "audio": "YXVkaW8=", "text": "你好"}))
                await ws.send(json.dumps({"type": "response.spoken.end", "reason": "turn_eos"}))
                uplink = json.loads(await asyncio.wait_for(ws.recv(), 3))
                seen["forwarded"] = uplink["type"]
                seen["input_keys"] = sorted(uplink["input"])
                # Audio teardown closes upstream normally instead of sending
                # session.close, avoiding its spurious server_error.
                try:
                    await asyncio.wait_for(ws.recv(), 3)
                    seen["closed"] = "unexpected-text-frame"
                except websockets.exceptions.ConnectionClosed:
                    seen["closed"] = "normal-websocket-close"
            except Exception as exc:
                errors.append(exc)

        async def native(endpoint, token):
            heard = []

            async def dialog():
                async with connect(endpoint + "?mode=audio", proxy=None,
                                   additional_headers={"Authorization": "Bearer " + token}) as ws:
                    async for wire in ws:
                        msg = json.loads(wire)
                        kind = msg["type"]
                        if kind == "session.created":
                            initial = init()
                            initial["payload"]["input_mode"] = "audio"
                            await ws.send(json.dumps(initial, ensure_ascii=False))
                        elif kind == "response.spoken.delta":
                            heard.append((msg.get("audio"), msg.get("text")))
                            await ws.send(json.dumps({"type": "input.append", "input": {
                                "input_id": "voice-1", "sample_rate": 16000, "audio_base64": "YXVkaW8="}}))
                        elif kind == "response.spoken.end":
                            await ws.send(json.dumps({"type": "session.close"}))
                        elif kind == "session.closed":
                            return heard

            return await asyncio.wait_for(dialog(), 4)

        def engine(endpoint, token, prompt):
            return asyncio.run(native(endpoint, token))

        with tempfile.TemporaryDirectory() as root:
            async with serve(cloud, "127.0.0.1", 0) as server:
                remote = "ws://127.0.0.1:%d/mock?model=mock" % server.sockets[0].getsockname()[1]
                heard = await bridge.guided_session(g, Path(root), "offline-test", remote, engine)
        self.assertFalse(errors, errors)
        self.assertIn("mode=audio", seen["path"])
        self.assertEqual(seen["input_mode"], "audio")
        self.assertEqual(seen["forwarded"], "input.append")
        self.assertEqual(seen["input_keys"], ["audio_base64", "input_id", "sample_rate"])
        self.assertEqual(seen["closed"], "normal-websocket-close")
        self.assertEqual(heard, [("YXVkaW8=", "你好")])

    async def test_slow_video_audio_video_returns_audio_after_every_switch(self):
        import base64
        modes = ["video", "audio", "video", "audio", "video"]
        sessions, delivered = [], []

        def pcm(n):
            return base64.b64encode(bytes([n, 0]) * 320).decode()

        async def read(ws):
            return json.loads(await asyncio.wait_for(ws.recv(), 4))

        async def cloud(ws):
            mode = ws.request.path.split("mode=")[-1]
            sessions.append(mode)
            n = len(sessions)
            await ws.send(json.dumps({"type":"session.queue_done"}))
            initial = await read(ws)
            self.assertEqual(initial["payload"]["input_mode"], mode)
            if n in (1, 3):
                # Normal setup can exceed the old 1.6s retry window.
                await asyncio.sleep(1.85)
            await ws.send(json.dumps({"type":"session.created","id":n}))
            message = await read(ws)
            self.assertEqual(message["type"], "input.append")
            media = message["input"]
            self.assertEqual(media["audio_base64"], pcm(n))
            self.assertEqual(bool(media.get("video_frames")), mode == "video")
            await ws.send(json.dumps({"type":"response.spoken.delta","audio":pcm(n+10)}))
            await ws.send(json.dumps({"type":"response.spoken.end","reason":"listen"}))
            await ws.wait_closed()

        async def native(endpoint, token):
            for n, mode in enumerate(modes, 1):
                async with connect(endpoint + "?mode=" + mode, proxy=None,
                                   additional_headers={"Authorization":"Bearer " + token}) as ws:
                    self.assertEqual((await read(ws))["type"], "session.queue_done")
                    initial = init()
                    initial["payload"]["input_mode"] = mode
                    await ws.send(json.dumps(initial))
                    self.assertEqual(await read(ws), {"type":"session.created","id":n})
                    msg = packet(n) if mode == "video" else {"type":"input.append","input":{}}
                    msg["input"].update(input_id=str(n), sample_rate=16000, audio_base64=pcm(n))
                    await ws.send(json.dumps(msg))
                    reply = await read(ws)
                    self.assertEqual(reply["type"], "response.spoken.delta")
                    delivered.append(reply["audio"])
                    self.assertEqual((await read(ws))["type"], "response.spoken.end")
                    await ws.send(json.dumps({"type":"session.close"}))
                    self.assertEqual((await read(ws))["type"], "session.closed")

        def engine(endpoint, token, prompt):
            asyncio.run(native(endpoint, token))
            return 0

        with tempfile.TemporaryDirectory() as root:
            async with serve(cloud, "127.0.0.1", 0) as server:
                remote = "ws://127.0.0.1:%d/mock?model=mock" % server.sockets[0].getsockname()[1]
                await bridge.guided_session(Guide(), Path(root), "offline-test", remote, engine)
        self.assertEqual(sessions, modes)
        self.assertEqual(delivered, [pcm(n+10) for n in range(1, 6)])

    async def test_one_request_silent_handoff_then_spoken_reply(self):
        from test_duplex import voiced, event, audio, listen
        g = Guide()
        g.duplex = True
        now = [10.]
        observed = []
        request = voiced(0,35)
        request["input"]["input_id"] = "switch"
        reply = dict(audio,input_id="switch",audio="first",text="有一天")

        async def relay(ws):
            async with connect(remote,proxy=None) as peer:
                await bridge.Stream(g,Path(tmp),"offline",clock=lambda:now[0]).run(ws,peer)

        async def model(ws):
            for msg in ({"type":"session.created"},audio):
                await ws.send(json.dumps(msg))
            async for wire in ws:
                msg = json.loads(wire)
                if msg["type"] == "input.standalone_event":
                    observed.append(msg["content"])
                    if msg["content"] == bridge.duplex.HANDOFF:
                        # The model yields, but does not produce a reply yet.
                        await ws.send(json.dumps(listen))
                    elif msg["content"] == bridge.duplex.QUESTION_CHECK:
                        await ws.send(json.dumps(reply))
                        await ws.send(json.dumps({"type":"session.closed"}))
                        return
                else:
                    ident = msg["input"]["input_id"]
                    observed.append(ident)
                    if ident != "switch":
                        await ws.send(json.dumps(event("unit.committed",input_id=ident)))

        with tempfile.TemporaryDirectory() as tmp:
            async with serve(model,"127.0.0.1",0) as cloud, serve(relay,"127.0.0.1",0) as gateway:
                remote = "ws://127.0.0.1:%d/" % cloud.sockets[0].getsockname()[1]
                endpoint = "ws://127.0.0.1:%d/" % gateway.sockets[0].getsockname()[1]
                async with connect(endpoint,proxy=None) as native:
                    async def read():
                        return json.loads(await asyncio.wait_for(native.recv(),3))
                    self.assertEqual((await read())["type"],"session.created")
                    self.assertEqual(await read(),audio)
                    await native.send(json.dumps(request))
                    self.assertEqual(await read(),listen)
                    self.assertEqual(await read(),listen)
                    for ident in ("quiet1","quiet2"):
                        now[0] += 1
                        unit = voiced(0,0)
                        unit["input"]["input_id"] = ident
                        await native.send(json.dumps(unit))
                        self.assertEqual(await read(),event("unit.committed",input_id=ident))
                    self.assertEqual(await read(),reply)
                    self.assertEqual((await read())["type"],"session.closed")
        self.assertEqual(observed,["switch",bridge.duplex.HANDOFF,"quiet1","quiet2",
                                   bridge.duplex.QUESTION_CHECK])

    async def test_acknowledge_then_switch_over_websockets(self):
        from test_duplex import TestDuplex, audio, event, listen
        g = Guide()
        g.duplex = True
        ack = TestDuplex.quiet_packet(TestDuplex.quiet_group(20,10)+bytes(640*40),"ack")
        short = TestDuplex.quiet_packet(TestDuplex.quiet_group(22,9)+bytes(640*5)
                                        +TestDuplex.quiet_group(16,8)+bytes(640*28),"short")
        continued = dict(audio,text="故事还在继续",audio="next")
        answer = dict(audio,text="笑话开头",audio="new",input_id="short")
        results = []
        stopped = asyncio.Event()
        async def relay(ws):
            async with connect(remote,proxy=None) as peer:
                await bridge.Stream(g,Path(tmp),"offline").run(ws,peer)

        async def model(ws):
            async def send(msg):
                await ws.send(json.dumps(msg))
            await send({"type":"session.created"})
            await send(audio)
            for packet in (ack,short):
                results.append(json.loads(await ws.recv())["input"]["input_id"])
                results.append(json.loads(await ws.recv())["content"])
                if packet is ack:
                    await send(continued)
            await send(event("tool_call.begin",tool_call_id="switch"))
            await send(event("tool_call.delta",tool_call_id="switch",text='{"turn":2,'))
            await send(event("tool_call.delta",tool_call_id="switch",text='"action":"reply"}'))
            # Do not release done until the native side has received the cut.
            await asyncio.wait_for(stopped.wait(),2)
            await send(event("tool_call.done",tool_call_id="switch",call={
                "name":"take_turn","arguments":json.dumps({"turn":"2","action":"reply"})}))
            results.append(json.loads(await ws.recv())["content"])
            results.append(json.loads(await ws.recv())["content"])
            await send(dict(audio,input_id="ack"))
            await send(answer)
            await send({"type":"session.closed"})

        with tempfile.TemporaryDirectory() as tmp:
            async with serve(model,"127.0.0.1",0) as cloud, serve(relay,"127.0.0.1",0) as gateway:
                remote = "ws://127.0.0.1:%d/" % cloud.sockets[0].getsockname()[1]
                endpoint = "ws://127.0.0.1:%d/" % gateway.sockets[0].getsockname()[1]
                async with connect(endpoint,proxy=None) as native:
                    async def read():
                        return json.loads(await asyncio.wait_for(native.recv(),3))
                    self.assertEqual((await read())["type"],"session.created")
                    self.assertEqual(await read(),audio)
                    await native.send(json.dumps(ack))
                    self.assertEqual(await read(),continued)
                    await native.send(json.dumps(short))
                    self.assertEqual(await read(),listen)
                    stopped.set()
                    self.assertEqual(await read(),answer)
                    self.assertEqual((await read())["type"],"session.closed")
        self.assertEqual(results[:4],["ack",bridge.duplex.intent_check(1),"short",bridge.duplex.intent_check(2)])
        self.assertIn("当前必须回答它",results[4])
        self.assertEqual(results[5],bridge.duplex.SWITCH_CHECK)

    async def test_interrupt_and_first_reply_during_tool_over_real_sockets(self):
        from test_duplex import voiced, event, audio, call, listen
        question = voiced(3, 42)
        question["input"].update(input_id="q2", video_frames=["synthetic"])
        opening = event("unit.started", input_id="q1", unit_index=1)
        fresh = event("unit.started", input_id="q2", unit_index=2)
        answer = dict(audio, audio="new-answer")
        g = Guide()
        g.duplex = True
        observed = []

        async def relay(ws):
            async with connect(remote, proxy=None) as peer:
                s = bridge.Stream(g, Path(tmp), "offline")
                s.probe.seconds = .6
                await s.run(ws, peer)
                observed.append(s.probe.stats)

        async def model(ws):
            for msg in ({"type":"session.created"}, opening, call, audio):
                await ws.send(json.dumps(msg))
            observed.append(json.loads(await ws.recv()))
            for msg in (audio, fresh, answer):
                await ws.send(json.dumps(msg))
            observed.append(json.loads(await ws.recv()))
            await ws.send(json.dumps({"type":"session.closed"}))

        with tempfile.TemporaryDirectory() as tmp:
            async with serve(model,"127.0.0.1",0) as cloud, serve(relay,"127.0.0.1",0) as gateway:
                remote = "ws://127.0.0.1:%d/" % cloud.sockets[0].getsockname()[1]
                endpoint = "ws://127.0.0.1:%d/" % gateway.sockets[0].getsockname()[1]
                async with connect(endpoint,proxy=None) as native:
                    for expected in ({"type":"session.created"},opening,audio):
                        self.assertEqual(json.loads(await asyncio.wait_for(native.recv(),3)),expected)
                    await native.send(json.dumps(question))
                    for expected in (listen,fresh,answer,{"type":"session.closed"}):
                        self.assertEqual(json.loads(await asyncio.wait_for(native.recv(),3)),expected)
        self.assertEqual(observed[0],question)
        self.assertEqual(observed[1]["type"],"input.tool_result")
        self.assertEqual(observed[1]["tool_call_id"],"measure")
        self.assertEqual(observed[2]["dropped_audio"],1)
        self.assertEqual(observed[2]["audio_after_stop"],1)

    async def test_measurement_does_not_block_websocket_forwarding(self):
        g = Guide()
        g.duplex = True
        result = asyncio.get_running_loop().create_future()
        async def relay(ws):
            try:
                async with connect(remote, proxy=None) as peer:
                    stream = bridge.Stream(g, Path(tmp), "offline")
                    stream.probe.seconds = .5
                    await stream.run(ws, peer)
                    result.set_result(stream.probe.stats)
            except Exception as exc:
                result.set_exception(exc)

        async def model(ws):
            await ws.send(json.dumps({"type": "session.created"}))
            await ws.send(json.dumps({"type": "response.tool_call.done", "tool_call_id": "meter",
                                      "call": {"name": "check_stream", "arguments": {}}}))
            await ws.send(json.dumps({"type": "response.think.begin"}))
            await ws.send(json.dumps({"type": "response.spoken.delta", "audio": "offline"}))
            for _ in range(2):
                await ws.send(await asyncio.wait_for(ws.recv(), 2))

        with tempfile.TemporaryDirectory() as tmp:
            async with serve(model, "127.0.0.1", 0) as cloud, serve(relay, "127.0.0.1", 0) as gateway:
                remote = "ws://127.0.0.1:%d/" % cloud.sockets[0].getsockname()[1]
                endpoint = "ws://127.0.0.1:%d/" % gateway.sockets[0].getsockname()[1]
                async with connect(endpoint, proxy=None) as native:
                    async def read():
                        return json.loads(await asyncio.wait_for(native.recv(), 3))
                    for kind in ("session.created", "response.think.begin", "response.spoken.delta"):
                        self.assertEqual((await read())["type"], kind)
                    await native.send(json.dumps({"type":"input.append","input":{"audio_base64":"test"}}))
                    self.assertEqual((await read())["type"], "input.append")
                    self.assertEqual((await read())["type"], "input.tool_result")
                stats = await asyncio.wait_for(result, 3)
                self.assertEqual(stats["input_speech_think_tool"], 1)
                self.assertEqual(stats["tool_done"], 1)

    async def test_native_to_cloud_and_two_frame_review(self):
        await self.run_guided_review(ok(), 2)

    async def test_native_to_cloud_and_install_review(self):
        await self.run_guided_review({"installed": "yes"}, 1)

    async def run_guided_review(self, observed, frames):
        g = Guide()
        events = []
        errors = []
        clock = [10.]
        stream_cls = bridge.Stream

        async def cloud(ws):
            async def send(kind, **data):
                await ws.send(json.dumps(dict(type=kind, **data)))

            async def recv(kind):
                message = json.loads(await asyncio.wait_for(ws.recv(), timeout=3))
                self.assertEqual(message["type"], kind)
                return message

            async def call(name, arguments):
                await send("response.tool_call.begin", tool_call_id=name)
                await send("response.tool_call.done", tool_call_id=name,
                           call=dict(name=name, arguments=json.dumps(arguments)))
                result = await recv("input.tool_result")
                self.assertEqual(result["tool_call_id"], name)

            try:
                self.assertEqual(ws.request.headers["Authorization"], "Bearer offline-test")
                self.assertIn("mode=omni", ws.request.path)
                await send("session.queue_done")
                message = await recv("session.init")
                self.assertEqual(len(message["payload"]["system"]["tools"]), 4)
                await send("session.created")
                await call("propose", plan())
                await send("response.spoken.delta", audio="plan", text="确认计划还是补充要求？")
                await send("response.spoken.end", reason="turn_eos")
                await recv("input.append")
                await call("confirm", {"revision": 1})
                for i in range(1, frames + 1):
                    clock[0] += 1.2
                    await send("response.unit.committed", unit_index=i)
                    self.assertEqual(await recv("input.append"), packet(i))
                    if i < frames:
                        for _ in range(100):
                            if g.prev:
                                break
                            await asyncio.sleep(.01)
                        self.assertIsNotNone(g.prev)
                events.append(await recv("input.standalone_event"))
                await send("response.spoken.delta", text="sample")
                await send("response.spoken.end", reason="listen")
                try:
                    await recv("session.close")
                    await send("session.closed")
                except websockets.exceptions.ConnectionClosed:
                    pass  # Native close is acknowledged locally.
            except Exception as exc:
                errors.append(exc)

        async def client(endpoint, token):
            self.assertNotEqual(token, "offline-test")
            local = endpoint + "?mode=omni"
            async with connect(local, proxy=None) as rejected:
                with self.assertRaises(websockets.exceptions.ConnectionClosed):
                    await rejected.recv()
                self.assertEqual(rejected.close_code, 1008)
            async with connect(local, proxy=None,
                               additional_headers={"Authorization": "Bearer " + token}) as ws:
                async for wire in ws:
                    msg = json.loads(wire)
                    kind = msg["type"]
                    if kind == "session.queue_done":
                        await ws.send(json.dumps(init()))
                    elif kind == "response.unit.committed":
                        await ws.send(json.dumps(packet(msg["unit_index"])))
                    elif kind == "response.spoken.end":
                        if msg["reason"] == "turn_eos":
                            from test_duplex import voiced
                            await ws.send(json.dumps(voiced(1, 26)))
                            continue
                        self.assertEqual(msg["reason"], "listen")
                        await ws.send(json.dumps({"type": "session.close"}))
                    elif kind == "session.closed":
                        return 0
            return 1

        def engine(endpoint, token, prompt):
            self.assertIn("安装助手", prompt)
            return asyncio.run(asyncio.wait_for(client(endpoint, token), 8))

        def stream(*args, **kwargs):
            made = stream_cls(*args, clock=lambda: clock[0], **kwargs)
            made.review_interval = 0  # offline mock must not wait the production quota spacing
            return made

        with tempfile.TemporaryDirectory() as root, patch.object(bridge, "Stream", stream), \
                patch.object(bridge, "verify", return_value=observed) as vision:
            async with serve(cloud, "127.0.0.1", 0) as server:
                remote = "ws://127.0.0.1:%d/mock?model=mock" % server.sockets[0].getsockname()[1]
                status = await bridge.guided_session(g, Path(root), "offline-test", remote, engine)
                if errors:
                    raise errors[0]
                self.assertEqual(status, 0)
                self.assertEqual(g.index, 1)
                self.assertIn("放好底板", events[0]["content"])
                self.assertEqual(vision.call_count, frames)
                self.assertIsNone(g.session)
