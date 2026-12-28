"""V5 event replays. These verify transport behavior, not speech semantics."""
import asyncio
import base64
import struct
import json
import math
import random
import os
import stat
import sys
from array import array
from pathlib import Path
import tempfile
import unittest

from test_guide import Guide, Wire, bridge, init


def event(name, **kwargs):
    return {"type": "response." + name, **kwargs}


audio = event("spoken.delta", audio="sample", text="private")
listen = event("spoken.end", reason="listen")
call = event("tool_call.done", tool_call_id="measure",
             call={"name": "check_stream", "arguments": "{}"})
packet = {"type":"input.append", "input":{"audio_base64":"sample", "video_frames":["test"]}}


def voiced(start, end, level=.06):
    # Alternating polarities give a synthetic AC energy envelope, not speech.
    samples = b"".join(struct.pack("<ff", x, -x)*160 for i in range(50)
                       for x in [level if start <= i < end else 0.0])
    return {"type":"input.append", "input":{"sample_rate":16000,
            "audio_base64":base64.b64encode(samples).decode()}}


class TestDuplex(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.g = Guide()
        self.g.duplex = True
        self.g.connect()
        self.s = bridge.Stream(self.g, Path(self.tmp.name), "offline")
        self.s.created = True
        self.p = self.s.probe
        self.p.seconds = .025
        self.local = Wire()

    async def down(self, *events):
        w = Wire(*events)
        await self.s.downlink(self.local, w)
        return w

    async def test_quiet_mode_switch_prompts_once_after_two_listens(self):
        self.s.mode_changed = True
        upstream = Wire()
        quiet = voiced(0, 0)
        for _ in range(2):
            await self.s.uplink(Wire(quiet), upstream)
            await self.down(listen)
        self.assertEqual(upstream.out, [quiet, quiet])
        await self.s.uplink(Wire(voiced(0, 30)), upstream)
        self.assertEqual(len(upstream.out), 3)
        await self.s.uplink(Wire(quiet, quiet), upstream)
        checks = [e for e in upstream.out if e["type"] == "input.standalone_event"]
        self.assertEqual(len(checks), 1)
        await self.down(audio)
        self.assertEqual(self.local.out[-1], audio)
        self.assertEqual(self.s.counts["listen_before_audio"], 2)

    async def test_no_opening_prompt_for_startup_plan_or_existing_reply(self):
        quiet = voiced(0, 0)
        upstream = Wire()
        await self.down(listen, listen)
        await self.s.uplink(Wire(quiet, quiet), upstream)
        self.s.mode_changed = True
        self.g.example = True
        await self.s.uplink(Wire(quiet), upstream)
        self.g.example = False
        await self.down(event("think.begin"))
        await self.s.uplink(Wire(quiet), upstream)
        await self.down(event("think.end"), audio, listen, listen)
        await self.s.uplink(Wire(quiet), upstream)
        self.assertFalse(self.s.opening_sent)

    async def test_duplex_tools_include_local_turn_control(self):
        msg = json.loads(bridge.initialize(init(), self.g))
        tools = msg["payload"]["system"]["tools"]
        self.assertEqual([t["function"]["name"] for t in tools], ["check_stream","take_turn"])

    async def test_story_instructions_isolated_from_steps_and_measurement(self):
        for mode in ("free","duplex","guide"):
            g = Guide()
            g.free, g.duplex = mode=="free", mode=="duplex"
            system = json.loads(bridge.initialize(init(),g))["payload"]["system"]
            rules = [x.get("text") for x in system["segments"]]
            self.assertEqual(bridge.duplex.DIALOGUE_STYLE in rules,mode!="guide")
            self.assertEqual(len(system["tools"]),{"free":1,"duplex":2,"guide":4}[mode])

    async def test_adaptive_length_preserves_both_short_and_long_answers(self):
        style = bridge.duplex.DIALOGUE_STYLE
        self.assertIn("直接回答",style)
        self.assertIn("有结局",style)
        self.assertIn("问为什么",style)
        self.assertIn("随时让位",style)
        for rule in (style,bridge.duplex.PROMPT,bridge.duplex.FINISH_CHECK,bridge.duplex.QUESTION_CHECK):
            for limit in ("最多一句","六到八句","只说简洁结论","两三句话","一百五十字"):
                self.assertNotIn(limit,rule)

    async def test_no_extra_turn_imposed_on_deliberately_short_story(self):
        up=Wire()
        await self.s.uplink(Wire(voiced(0,0)),up)
        await self.down(dict(audio,text="从前有只小猫，终于找到家了。"),
                        event("spoken.end",reason="turn_eos"))
        await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertIsNone(self.p.finish_at)
        self.assertEqual([m["type"] for m in up.out],["input.append"]*2)
        self.assertNotIn("小猫",repr(vars(self.p)))

    async def test_auto_window_is_not_model_tool(self):
        wire = await self.down({"type":"session.created"}, audio)
        await self.s.uplink(Wire(packet), Wire())
        await self.p.startup
        self.assertEqual(self.p.stats["auto_overlap"], 1)
        self.assertEqual(self.p.stats["auto_video"], 1)
        self.assertEqual(self.p.stats["auto_done"], 1)
        self.assertEqual(self.p.stats["tool_started"], 0)
        self.assertEqual(self.p.stats["tool_done"], 0)
        self.assertFalse(wire.out)
        self.assertNotRegex("".join(self.p.panel()), "自测|链路|上行|下行|测量")

    async def test_install_opening_once_and_no_diagnostic_announcement(self):
        from guide import GREETING, INSTALL, ASK_PLAN
        for mode in ("duplex", "free", "guide"):
            g = Guide()
            g.free, g.duplex = mode == "free", mode == "duplex"
            system = bridge.initialize(init(), g)
            self.assertEqual(system.count("你好呀，我是安装助手，你想让我帮你做什么？"), 1)
            self.assertNotIn("正在自动检测", system + bridge.duplex.PROMPT)
        self.assertIn(ASK_PLAN, INSTALL)
        self.assertIn("一次只讲一步", INSTALL)
        self.assertIn("完整概述新版", INSTALL)
        from test_guide import active
        self.assertNotIn(GREETING, bridge.initialize(init(), active()))

    @staticmethod
    def pcm(levels):
        return b"".join(struct.pack("<hh", v, -v)*160 for v in levels)

    async def test_early_stop_before_packet_and_first_reply(self):
        await self.down(audio)
        raw = self.pcm([1200,2000]*9)
        self.s.live_audio(self.local,raw[:-1])
        self.assertTrue(self.s.speaking)
        self.s.live_audio(self.local,raw[-1:])
        await self.s.stop_task
        self.assertEqual(self.local.out, [audio,listen])
        self.assertEqual(self.p.stats["audio_in"], 0)
        self.assertEqual(self.p.stats["live_stop"], 1)
        await self.down(audio)
        self.assertEqual(self.local.out, [audio,listen])
        up = Wire()
        await self.s.uplink(Wire(voiced(0,35)),up)
        self.assertEqual(up.out,[voiced(0,35)])
        await self.down(dict(audio,audio="reply"))
        self.assertEqual(self.local.out[-1]["audio"],"reply")
        self.assertEqual(self.p.stats["local_stop"], 1)

    async def test_live_gate_rejects_echo_noise_short_and_idle(self):
        levels = [1200,2100,1700,1050,1800]*10
        self.s.live_audio(self.local,self.pcm(levels))
        await self.down(audio)
        for pattern in ([1200,2000]*7, [120,160]*25, [1600]*50):
            self.p.live.reset()
            self.s.live_audio(self.local,self.pcm(pattern))
            self.assertTrue(self.s.speaking)
        self.p.live.reset()
        now = self.p.clock()
        self.p.gate.reference.blocks.extend((now-1+i/50,v/32768) for i,v in enumerate(levels))
        for v in levels:
            self.s.live_audio(self.local,self.pcm([v]))
        self.assertTrue(self.s.speaking)
        self.assertEqual(self.p.stats["live_stop"],0)

    async def test_live_tail_cancels_delayed_marker(self):
        await self.down(dict(audio,audio=base64.b64encode(bytes(96000)).decode()),
                        event("spoken.end",reason="turn_eos"))
        self.assertIsNotNone(self.s.deferred_end)
        self.s.live_audio(self.local,self.pcm([1200,2000]*9))
        await self.s.stop_task
        await asyncio.gather(self.s.end_task,return_exceptions=True)
        self.assertIsNone(self.s.deferred_end)
        self.assertEqual(self.local.out[-1],listen)
        self.assertEqual(self.p.stats["tail_stop"],1)

    @staticmethod
    def soft_pcm(periods, noise=False):
        rng = random.Random(125)
        raw = array("h")
        for i, period in enumerate(periods):
            amp = (410, 660, 890, 580)[i%4]
            raw.extend(int(amp*(rng.uniform(-1,1) if noise else math.sin(2*math.pi*j/(4*period))))
                       for j in range(320))
        if sys.byteorder != "little":
            raw.byteswap()
        return raw.tobytes()

    async def test_soft_voiced_interruption_and_delayed_story_units(self):
        await self.down(audio)
        up = Wire()
        def packet_for(ident, start=0, end=0):
            msg = voiced(start,end,.012)
            msg["input"].update(input_id=ident, video_frames=["frame"])
            return msg
        await self.s.uplink(Wire(packet_for("old")),up)
        self.s.live_audio(self.local,bytes(640*3).join(self.soft_pcm([p]*7) for p in (24,20,17)))
        self.assertIsNotNone(self.s.stop_task)
        await self.s.stop_task
        self.assertEqual(self.p.stats["voiced_stop"],1)
        self.assertEqual(self.local.out[-1],listen)
        interrupt = packet_for("new",7,40)
        await self.s.uplink(Wire(interrupt),up)
        self.assertEqual(up.out[1]["input"],interrupt["input"])
        self.assertEqual(up.out[2]["type"],"input.standalone_event")
        self.assertIn("新请求",up.out[2]["content"])
        self.assertNotIn("笑话",up.out[2]["content"])
        await self.down(event("unit.started",input_id="old",unit_index=3),
                        dict(audio,text="故事继续"),event("spoken.end",reason="slot_eos"),
                        audio,event("unit.committed",input_id="old",unit_index=3),
                        event("unit.started",input_id="new",unit_index=4), listen)
        await self.s.uplink(Wire(packet_for("next")),up)
        self.assertNotIn("force_listen",up.out[-1]["input"])
        reply = dict(audio,text="换个话题",audio="fresh")
        await self.down(event("unit.started",input_id="next",unit_index=5),reply)
        self.assertEqual([m["audio"] for m in self.local.out if m.get("audio")],["sample","fresh"])
        self.assertEqual(self.p.stats["late_deltas"],2)
        self.assertEqual(self.p.stats["handoff_yields"],1)
        self.assertEqual(self.p.stats["handoff_checks"],1)
        self.assertEqual(self.p.stats["question_checks"],0)

    async def test_no_soft_stop_for_hum_noise_brief_voice_or_echo(self):
        await self.down(audio)
        for raw in (self.soft_pcm([20]*50),self.soft_pcm([20]*50,noise=True),
                    self.soft_pcm([24]*7+[16]*7)):
            self.p.live.reset()
            self.s.live_audio(self.local,raw)
            self.assertTrue(self.p.speaking)
        self.p.live.reset()
        levels = [v/32768/math.sqrt(2) for v in (410,660,890,580)*13]
        now = self.p.clock()
        self.p.gate.reference.blocks.extend((now-1+i/50,v) for i,v in enumerate(levels))
        self.s.live_audio(self.local,self.soft_pcm([24]*7+[20]*6+[17]*7))
        self.assertTrue(self.p.speaking)
        self.assertEqual(self.p.stats["live_stop"],0)

    async def test_spaced_voiced_bursts_and_echo_of_same_phrase(self):
        raw = (self.soft_pcm([23]*5) + bytes(640*5) + self.soft_pcm([19]*5)
               + bytes(640*5) + self.soft_pcm([16]*5))
        for echo in (True, False):
            self.p.live.reset()
            self.p.gate.reference.blocks.clear()
            await self.down(audio)
            if echo:
                samples = array("h",raw)
                encoded = base64.b64encode(array("f",(v/32768 for v in samples)).tobytes()).decode()
                self.p.gate.reference.add(encoded,16000,self.p.clock()-.5)
            for start in range(0,len(raw),640):
                self.s.live_audio(self.local,raw[start:start+640])
            self.assertEqual(self.p.speaking,echo)
        await self.s.stop_task
        self.assertEqual(self.p.stats["voiced_stop"],1)

    @staticmethod
    def quiet_group(period, count=6):
        raw = array("h")
        for i in range(count):
            amplitude = (96,135,161,115)[i%4]
            raw.extend(round(amplitude*math.sin(2*math.pi*j/(4*period))) for j in range(320))
        if sys.byteorder != "little":
            raw.byteswap()
        return raw.tobytes()

    @staticmethod
    def quiet_packet(raw, ident):
        pcm = array("h",raw)
        if sys.byteorder != "little":
            pcm.byteswap()
        samples = array("f",(x/32768 for x in pcm))
        if sys.byteorder != "little":
            samples.byteswap()
        return {"type":"input.append","input":{"input_id":ident,"sample_rate":16000,
                "audio_base64":base64.b64encode(samples.tobytes()).decode()}}

    def short_phrase(self, loud=False):
        raw = self.quiet_group(22,10) + bytes(640*6) + self.quiet_group(16,10)
        if loud:
            raw = b"".join(struct.pack("<h",x*16) for x, in struct.iter_unpack("<h",raw))
        return raw

    def connected_request(self):
        # Two energy groups, but several sustained changes within the vowels.
        return (self.quiet_group(24,6)+self.quiet_group(19,6)+bytes(640*3)
                +self.quiet_group(21,5)+self.quiet_group(16,6))

    async def test_connected_request_interrupts_without_semantic_tool(self):
        raw = self.connected_request()
        await self.down(audio)
        for pos in range(0,len(raw),640):
            self.s.live_audio(self.local,raw[pos:pos+640])
        self.assertIsNotNone(self.s.stop_task)
        await self.s.stop_task
        self.assertEqual(self.local.out,[audio,listen])
        self.assertEqual(self.p.stats["connected_stop"],1)
        req = self.quiet_packet(raw+bytes(640*24),"new")
        up = Wire()
        await self.s.uplink(Wire(req),up)
        self.assertEqual(up.out[0],req)
        self.assertEqual(up.out[1]["content"],bridge.duplex.HANDOFF)
        self.assertEqual(self.p.stats["intent_checks"],0)
        answer = dict(audio,input_id="new",audio="answer")
        await self.down(answer)
        self.assertEqual(self.local.out,[audio,listen,answer])

    async def test_connected_request_crosses_packet_boundary_without_live_mic(self):
        raw = self.connected_request()
        first = self.quiet_packet(bytes(640*34)+raw[:640*16],"first")
        second = self.quiet_packet(raw[640*16:]+bytes(640*40),"second")
        await self.down(audio)
        up = Wire()
        await self.s.uplink(Wire(first),up)
        self.assertTrue(self.p.speaking)
        await self.s.uplink(Wire(second),up)
        self.assertFalse(self.p.speaking)
        self.assertEqual(up.out[-1]["content"],bridge.duplex.HANDOFF)
        self.assertEqual(self.p.stats["local_stop"],1)
        self.assertEqual(self.p.stats["connected_stop"],1)
        await self.down(self.intent())
        self.assertEqual(self.p.stats["semantic_switch"],1)
        self.assertEqual(self.p.stats["post_switch_prompts"],1)
        self.assertEqual(self.p.stats["semantic_reject_cancelled"],0)

    async def test_local_cut_keeps_decision_only_until_new_speech(self):
        raw = self.connected_request()
        first = self.quiet_packet(bytes(640*34)+raw[:640*16],"first")
        second = self.quiet_packet(raw[640*16:]+bytes(640*40),"second")
        await self.down(audio)
        await self.s.uplink(Wire(first),Wire())
        await self.s.uplink(Wire(second),Wire())
        self.assertTrue(self.p.decisions)
        await self.down(dict(audio,audio="new first"))
        self.assertFalse(self.p.decisions)
        await self.down(self.intent())
        self.assertEqual(self.p.stats["semantic_switch"],0)
        self.assertEqual(self.p.stats["semantic_reject_cancelled"],1)

    async def test_connected_playback_echo_does_not_interrupt(self):
        raw = self.connected_request()
        req = self.quiet_packet(raw+bytes(640*24),"echo")
        await self.down(audio)
        self.p.gate.reference.add(req["input"]["audio_base64"],16000,self.p.clock()-.52)
        self.s.live_audio(self.local,raw)
        self.assertIsNone(self.s.stop_task)
        await self.s.uplink(Wire(req),Wire())
        self.assertTrue(self.p.speaking)
        self.assertEqual(self.p.stats["local_stop"],0)

    async def test_two_gliding_vowels_stay_protected(self):
        glide = [17,17,18,19,19,20,21,22,23,24]
        raw = self.soft_pcm(glide)+bytes(640*6)+self.soft_pcm(glide[::-1])
        await self.down(audio)
        self.s.live_audio(self.local,raw)
        self.assertIsNone(self.s.stop_task)
        await self.s.uplink(Wire(self.quiet_packet(raw+bytes(640*24),"ack")),Wire())
        self.assertTrue(self.p.speaking)
        self.assertEqual(self.p.stats["brief_held"],1)
        self.assertEqual(self.p.stats["connected_stop"],0)

    @staticmethod
    def intent(turn=1, action="reply", cid="classify"):
        return event("tool_call.done",tool_call_id=cid,
                     call={"name":"take_turn","arguments":{"turn":turn,"action":action}})

    async def test_acknowledgement_keeps_queued_speech_in_both_paths(self):
        block = dict(audio,audio=base64.b64encode(bytes(96000)).decode())
        for loud in (False,True):
            s = bridge.Stream(self.g,Path(self.tmp.name),"offline")
            s.created = True
            local,up = Wire(),Wire()
            await s.downlink(local,Wire(block,block))
            raw = self.short_phrase(loud)
            for i in range(0,len(raw),640):
                s.live_audio(local,raw[i:i+640])
            self.assertIsNone(s.stop_task)
            unit = self.quiet_packet(raw+bytes(640*24),"user")
            src = Wire(unit)
            await s.uplink(src,up)
            self.assertEqual(src.out,[])
            self.assertEqual(up.out[0]["input"]["input_id"],"user")
            self.assertEqual(up.out[-1]["content"],bridge.duplex.intent_check(1))
            self.assertEqual(s.media.stats["local_stop"],0)
            self.assertEqual(s.media.stats["handoff_checks"],0)
            await s.downlink(local,Wire(listen))
            self.assertIsNotNone(s.deferred_end)
            await s.downlink(local,Wire(audio))
            self.assertNotIn(listen,local.out)
            self.assertEqual(local.out[-1],audio)
            self.assertEqual(s.media.stats["clear_queue_ms"],0)
            s.disconnect()

    async def test_short_request_can_switch_during_tail_without_losing_first_word(self):
        block = dict(audio,audio=base64.b64encode(bytes(96000)).decode())
        up = Wire()
        prior = self.quiet_packet(bytes(32000),"old")
        await self.s.uplink(Wire(prior),up)
        await self.down(block,block,event("spoken.end",reason="turn_eos"))
        src = Wire(self.quiet_packet(self.short_phrase()+bytes(640*24),"new"))
        await self.s.uplink(src,up)
        self.assertFalse(src.out)
        self.assertEqual(self.p.stats["intent_checks"],1)
        switch = self.intent()
        response = await self.down(switch,switch)
        self.assertEqual(self.local.out,[block,block,listen])
        self.assertIsNone(self.s.deferred_end)
        self.assertEqual(len(response.out),2)
        self.assertIn("当前必须回答它",response.out[0]["content"])
        self.assertEqual(response.out[1]["content"],bridge.duplex.SWITCH_CHECK)
        self.assertEqual(self.p.stats["post_switch_prompts"],1)
        reply = dict(audio,text="有一天",audio="joke",input_id="new")
        await self.down(dict(audio,input_id="old"),reply,dict(listen,input_id="old"))
        self.assertEqual(self.local.out[-1],reply)
        self.assertTrue(self.p.speaking)
        self.assertEqual(self.p.stats["semantic_switch"],1)
        self.assertEqual(self.p.stats["local_stop"],1)
        self.assertEqual(self.p.stats["late_deltas"],1)

    async def test_stale_or_cancelled_decision_cannot_stop_new_speech(self):
        t=[1.]
        self.s.clock=self.p.clock=lambda:t[0]
        await self.down(audio)
        await self.s.uplink(Wire(self.quiet_packet(self.short_phrase()+bytes(640*24),"new")),Wire())
        await self.down(self.intent(turn=0,cid="early"),self.intent(action="other",cid="bad"),
                        event("tool_call.abort",tool_call_id="cancel"),self.intent(cid="cancel"))
        t[0]+=9
        await self.down(self.intent())
        self.assertEqual(self.local.out,[audio])
        self.assertEqual(self.p.stats["local_stop"],0)

    async def test_semantic_reject_reasons_are_counted(self):
        t = [10.]
        d = bridge.duplex.Duplex(clock=lambda: t[0])
        d.speaking = True
        d.request_intent()
        self.assertIsNone(d.resolve_intent({"turn": 1, "action": "other"}, False))
        self.assertEqual(d.stats["semantic_reject_args"], 1)
        self.assertIsNone(d.resolve_intent({"turn": 99, "action": "reply"}, False))
        self.assertEqual(d.stats["semantic_reject_turn"], 1)
        self.assertIsNone(d.resolve_intent({"turn": 1, "action": "reply", "extra": 1}, False))
        self.assertEqual(d.stats["semantic_reject_args"], 2)
        t[0] += 9
        self.assertIsNone(d.resolve_intent({"turn": 1, "action": "reply"}, False))
        self.assertEqual(d.stats["semantic_reject_expired"], 1)
        fresh = bridge.duplex.Duplex(clock=lambda: 10.)
        self.assertIsNone(fresh.resolve_intent({"turn": 1, "action": "reply"}, False))
        self.assertEqual(fresh.stats["semantic_reject_cancelled"], 1)

    async def test_explicit_stop_does_not_resume(self):
        await self.down(audio)
        up=Wire()
        await self.s.uplink(Wire(self.quiet_packet(self.short_phrase()+bytes(640*24),"x")),up)
        result=await self.down(self.intent(action="stop"))
        self.assertIn("保持安静",result.out[0]["content"])
        self.assertEqual(self.local.out[-1],listen)
        self.assertEqual(self.p.stats["semantic_stop"],1)
        self.assertIsNone(self.p.stop_at)
        self.assertIsNone(self.p.review_at)
        self.assertIsNone(self.p.finish_at)

    async def test_late_switch_can_stop_after_natural_turn_boundary(self):
        await self.down(audio)
        await self.s.uplink(Wire(self.quiet_packet(self.short_phrase()+bytes(640*24),"q")),Wire())
        self.assertIsNotNone(self.p.decision)
        fresh = dict(audio,audio="answer")
        await self.down(event("spoken.end",reason="turn_eos"),fresh,self.intent())
        self.assertEqual(self.local.out[-1],listen)
        self.assertEqual(self.p.stats["semantic_switch"],1)
        self.assertEqual(self.p.stats["local_stop"],1)
        self.assertEqual(self.p.stats["post_switch_prompts"],1)

    async def test_quiet_paused_voice_rejects_its_echo_then_cuts(self):
        phrase = bytes(640*5).join(self.quiet_group(p) for p in (21,18,16))
        history = self.quiet_packet(phrase,"echo")["input"]["audio_base64"]
        await self.down(audio)
        self.p.gate.reference.add(history,16000,self.p.clock()-.56)
        for i in range(0,len(phrase),640):
            self.s.live_audio(self.local,phrase[i:i+640])
        self.assertTrue(self.p.speaking)
        self.p.live.reset()
        self.p.gate.reference.blocks.clear()
        for i in range(0,len(phrase),510):
            self.s.live_audio(self.local,phrase[i:i+510])
        await self.s.stop_task
        self.assertEqual(self.local.out,[audio,listen])
        self.assertEqual(self.p.stats["quiet_stop"],1)
        self.assertEqual(self.p.stats["live_stop"],1)

    async def test_streamed_reply_cuts_before_done_once_and_accepts_missing_final_args(self):
        now = [10.]
        self.s.clock = self.p.clock = lambda: now[0]
        await self.down(audio)
        self.p.request_intent()
        start = event("tool_call.begin",tool_call_id="a")
        chunk = event("tool_call.delta",tool_call_id="a",text='{"turn":1,')
        await self.down(start,chunk)
        self.assertEqual(self.local.out,[audio])
        now[0]+=.45
        partial = await self.down(event("tool_call.delta",tool_call_id="a",
            steps=[{"kind":"text","text":'"action":'},{ "kind":"text","text":'"reply"}'}]))
        self.assertEqual(self.local.out,[audio,listen])
        self.assertFalse(partial.out)
        now[0]+=1.7
        done = event("tool_call.done",tool_call_id="a",call={"name":"take_turn"})
        result = await self.down(done,done)
        self.assertEqual(len(result.out),2)
        self.assertEqual(self.p.stats["fast_lead_ms"],[1700])
        self.assertEqual(self.p.stats["check_to_cut_ms"],[450])
        self.assertEqual(self.p.stats["decision_ms"],[2150])
        self.assertEqual(self.p.stats["local_stop"],1)
        self.assertEqual(self.p.stats["semantic_switch"],1)
        await self.down(dict(audio,audio="first"))
        self.assertEqual(self.local.out[-1]["audio"],"first")

    async def test_early_reply_defers_question_check_until_after_done(self):
        now = [10.]
        self.s.clock = self.p.clock = lambda: now[0]
        await self.down(audio)
        self.p.request_intent()
        await self.down(event("tool_call.begin",tool_call_id="a"),
                        event("tool_call.delta",tool_call_id="a",text='{"turn":1,"action":"reply"}'))
        self.assertEqual(self.local.out,[audio,listen])
        up = Wire()
        now[0]+=2.0
        await self.s.uplink(Wire(voiced(0,0)),up)
        now[0]+=.1
        await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertFalse([m for m in up.out if "content" in m])
        self.assertEqual(self.p.stats["question_checks"],0)
        result = await self.down(self.intent(cid="a"))
        self.assertEqual(self.p.stats["semantic_switch"],1)
        self.assertEqual(self.p.stats["question_checks"],0)
        self.assertEqual(self.p.stats["post_switch_prompts"],1)
        self.assertEqual([m["type"] for m in result.out],
                         ["input.tool_result","input.standalone_event"])

    async def test_early_stop_defers_question_check_until_after_done(self):
        now = [10.]
        self.s.clock = self.p.clock = lambda: now[0]
        await self.down(audio)
        self.p.request_intent()
        await self.down(event("tool_call.begin",tool_call_id="a"),
                        event("tool_call.delta",tool_call_id="a",text='{"turn":1,"action":"stop"}'))
        self.assertEqual(self.local.out,[audio,listen])
        up = Wire()
        now[0]+=2.0
        await self.s.uplink(Wire(voiced(0,0)),up)
        now[0]+=.1
        await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertFalse([m for m in up.out if "content" in m])
        self.assertEqual(self.p.stats["question_checks"],0)
        await self.down(self.intent(action="stop",cid="a"))
        self.assertEqual(self.p.stats["semantic_stop"],1)
        self.assertEqual(self.p.stats["question_checks"],0)
        self.assertIsNone(self.p.stop_at)

    async def test_null_done_arguments_use_streamed_turn_args(self):
        await self.down(audio)
        self.p.request_intent()
        await self.down(event("tool_call.begin",tool_call_id="a"),
                        event("tool_call.delta",tool_call_id="a",text='{"turn":1,"action":"reply"}'))
        await self.down(event("tool_call.done",tool_call_id="a",
                              call={"name":"take_turn","arguments":None}))
        self.assertEqual(self.p.stats["semantic_switch"],1)
        self.assertEqual(self.p.stats["post_switch_prompts"],1)

    def test_empty_tool_arguments_fall_back_to_args_raw(self):
        name, args = bridge.tool_args({"name":"take_turn","call":{"arguments":""},
                                       "args_raw":'{"turn":1,"action":"reply"}'})
        self.assertEqual((name,args),("take_turn",{"turn":1,"action":"reply"}))

    async def test_request_without_input_id_keeps_previous_id_retired(self):
        now = [10.]
        self.s.clock = self.p.clock = lambda: now[0]
        await self.down(audio)
        await self.down(event("unit.started",unit_index=0,input_id="a"),audio,
                        event("unit.committed",unit_index=0))
        self.p.route_input({"audio_base64":"sample","input_id":"a"})
        self.p.request_intent(None)
        snapshot = self.p.decisions[1][1]
        self.p.cut(now[0],False,snapshot)
        before = len(self.local.out)
        await self.down(dict(audio,audio="old-late",unit_index=0))
        self.assertEqual(len(self.local.out),before)
        self.assertEqual(self.p.stats["stale_by_unit"],1)

    async def test_late_done_still_confirms_accepted_preview(self):
        now = [10.]
        self.s.clock = self.p.clock = lambda: now[0]
        await self.down(audio)
        self.p.request_intent()
        await self.down(event("tool_call.begin",tool_call_id="a"),
                        event("tool_call.delta",tool_call_id="a",text='{"turn":1,"action":"reply"}'))
        now[0]+=10.1
        await self.s.uplink(Wire(voiced(0,0)),Wire())
        await self.down(self.intent(cid="a"))
        self.assertEqual(self.p.stats["semantic_switch"],1)
        self.assertEqual(self.p.stats["semantic_reject_expired"],0)
        self.assertEqual(self.p.stats["post_switch_prompts"],1)
        self.assertEqual(self.p.stats["question_checks"],0)

    async def test_invalid_partial_aborted_and_none_never_cut(self):
        await self.down(audio)
        self.p.request_intent()
        for i,raw in enumerate(('{"turn":1,"action":"none"}','{"turn":2,"action":"reply"}',
               '{"turn":1,"action":"reply"', '{"turn":1,"action":"reply","action":"none"}',
               '{"turn":1,"action":"stop","extra":0}',"x"*257)):
            cid = str(i)
            await self.down(event("tool_call.begin",tool_call_id=cid),
                            event("tool_call.delta",tool_call_id=cid,text=raw),
                            event("tool_call.abort",tool_call_id=cid),
                            event("tool_call.delta",tool_call_id=cid,text="}"))
        await self.down(event("tool_call.begin",tool_call_id="other",call={"name":"check_stream"}),
                        event("tool_call.delta",tool_call_id="other",text='{"turn":1,"action":"reply"}'))
        await self.down(self.intent(action="none"))
        self.assertEqual(self.local.out,[audio])
        self.assertEqual(self.p.stats["fast_cut"],0)
        self.assertEqual(self.p.stats["semantic_none"],1)

    async def test_streamed_stop_before_done_with_newer_pending_check(self):
        await self.down(audio)
        self.p.request_intent()
        self.p.request_intent()
        await self.down(event("tool_call.begin",tool_call_id="a"),
                        event("tool_call.delta",tool_call_id="a",text='{"turn":"1","action":"stop"}'))
        self.assertEqual(self.local.out,[audio,listen])
        result = await self.down(self.intent(action="stop",cid="a"))
        self.assertEqual(len(result.out),1)
        self.assertEqual(self.p.stats["semantic_stop"],1)
        self.assertIsNone(self.p.stop_at)
        self.assertFalse(self.p.decisions)

    async def test_aborted_preview_sends_no_prompt_after_silence(self):
        now=[10.]
        self.p.clock=self.s.clock=lambda:now[0]
        await self.down(audio)
        self.p.request_intent()
        result=await self.down(event("tool_call.begin",tool_call_id="a"),
            event("tool_call.delta",tool_call_id="a",text='{"turn":1,"action":"reply"}'),
            event("tool_call.abort",tool_call_id="a"),self.intent(cid="a"))
        self.assertFalse(result.out)
        self.assertEqual(self.p.stats["fast_cancelled"],1)
        self.assertIsNone(self.p.stop_at)
        up=Wire()
        for _ in range(3):
            now[0]+=1
            await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertFalse(any("content" in item for item in up.out))

    async def test_new_answer_between_delta_and_done_cannot_be_cut_or_reprompted(self):
        await self.down(audio)
        self.p.request_intent()
        first = dict(audio,audio="first")
        out=await self.down(event("tool_call.begin",tool_call_id="a",call={"name":"take_turn"}),
                            event("tool_call.delta",tool_call_id="a",text='{"turn":1,"action":"reply"}'),
                            first,self.intent(cid="a"))
        self.assertEqual(self.local.out,[audio,listen,first])
        self.assertEqual(len(out.out),1)
        self.assertEqual(self.p.stats["post_switch_prompts"],0)
        self.assertEqual(self.p.stats["fast_cancelled"],1)

    async def test_old_unit_after_ack_and_expired_window_never_reaches_player(self):
        t=[10.]
        self.p.clock=self.s.clock=lambda:t[0]
        await self.s.uplink(Wire(self.quiet_packet(bytes(32000),"old")),Wire())
        await self.down(event("unit.started",unit_index=0,input_id="old"),audio,
                        event("unit.committed",unit_index=0))
        q = voiced(0,35)
        q["input"]["input_id"]="new"
        await self.s.uplink(Wire(q),Wire())
        t[0]+=2.7
        await self.down(dict(audio,unit_index=0),dict(audio,input_id="old"),dict(listen,unit_index=0))
        self.assertEqual(self.p.stats["audio_after_stop"],0)
        first = dict(audio,audio="first")
        await self.down(first,dict(listen,input_id="old"),dict(audio,unit_index=0))
        self.assertEqual(self.local.out[-1],first)
        self.assertTrue(self.p.speaking)
        self.assertEqual(self.p.stats["dropped_audio"],3)
        await self.down(event("unit.started",unit_index=0,input_id="new"),dict(audio,unit_index=0))
        self.assertEqual(self.local.out[-1],dict(audio,unit_index=0))

    async def test_semantic_cut_retires_only_units_before_question(self):
        await self.down(event("unit.started",unit_index=0),audio,event("unit.committed",unit_index=0))
        self.p.request_intent()
        await self.down(event("unit.started",unit_index=1),self.intent())
        await self.down(dict(audio,unit_index=0))
        self.assertEqual(self.local.out[-1],listen)
        await self.down(dict(audio,unit_index=1))
        self.assertEqual(self.local.out[-1],dict(audio,unit_index=1))
        self.assertEqual(self.p.stats["stale_by_unit"],1)

    async def test_untagged_exact_replay_blocked_but_immediate_first_word_passes(self):
        block = base64.b64encode(bytes(range(256))*24).decode()
        old = dict(audio,audio=block)
        await self.down(old)
        await self.s.uplink(Wire(voiced(0,35)),Wire())
        first = dict(audio,audio="fresh")
        await self.down(old,first)
        self.assertEqual(self.local.out,[old,first])
        self.assertEqual(self.p.stats["stale_replay"],1)
        self.assertEqual(self.p.stats["unknown_first"],1)
        await self.down(dict(old,input_id="confirmed-new"))
        self.assertEqual(self.local.out[-1]["input_id"],"confirmed-new")

    async def test_same_speech_history_still_accepts_nonlatest_valid_decision(self):
        await self.down(audio)
        self.p.request_intent()
        self.p.request_intent()
        await self.down(self.intent(turn=1))
        self.assertEqual(self.local.out,[audio,listen])
        self.assertEqual(self.p.stats["semantic_switch"],1)
        await self.down(dict(audio,audio="first"),self.intent(turn=2,cid="later"))
        self.assertEqual(self.local.out[-1]["audio"],"first")

    async def test_quiet_cross_packet_protects_onset_then_yields_once(self):
        low = self.pcm([15]*44)
        first = self.quiet_packet(low + self.quiet_group(22),"first")
        second = self.quiet_packet(bytes(640*7)+self.quiet_group(19)+bytes(640*4)
                                   +self.quiet_group(16)+bytes(640*27),"second")
        await self.down(audio)
        up = Wire()
        await self.s.uplink(Wire(first), up)
        self.assertTrue(self.p.speaking)
        before = base64.b64decode(first["input"]["audio_base64"])
        after = base64.b64decode(up.out[0]["input"]["audio_base64"])
        self.assertNotEqual(before[:1280],after[:1280])
        self.assertEqual(before[-6*1280:],after[-6*1280:])
        local = Wire(second)
        await self.s.uplink(local, up)
        self.assertEqual(local.out,[listen])
        self.assertEqual(self.p.stats["live_stop"],0)
        self.assertEqual(self.p.stats["quiet_stop"],1)
        self.assertEqual(up.out[-2]["input"],second["input"])
        self.assertIn("新请求",up.out[-1]["content"])
        self.assertEqual(self.p.stats["handoff_checks"],1)

    async def test_quiet_hum_short_backchannel_unrelated_bursts_and_noise(self):
        await self.down(audio)
        rng = random.Random(127)
        first = self.quiet_group(21)
        second = self.quiet_group(16)
        hiss = array("h",(rng.randint(-155,155) for _ in range(16000))).tobytes()
        for raw in (first+second, first+bytes(640*30)+second, first+bytes(640*16)+first,
                    self.quiet_group(20,50), hiss, first+hiss[:640*16]+second):
            self.p.live.reset()
            self.s.live_audio(self.local,raw)
            self.assertTrue(self.p.speaking)
        self.assertEqual(self.p.stats["quiet_stop"],0)

    async def test_quiet_phrase_history_does_not_cross_capture_gap(self):
        now = [10.]
        self.p.clock = lambda:now[0]
        await self.down(audio)
        self.s.live_audio(self.local,self.quiet_group(24)+bytes(640*15))
        now[0] += .7
        self.s.live_audio(self.local,self.quiet_group(17))
        self.assertTrue(self.p.speaking)
        self.assertEqual(self.p.stats["quiet_stop"],0)

    async def test_lost_handoff_boundary_expires_and_never_replays(self):
        t = [10.]
        self.p.clock = self.s.clock = lambda: t[0]
        old, utterance = voiced(0,0), voiced(0,35)
        old["input"]["input_id"]="old"
        utterance["input"]["input_id"]="spoken"
        up = Wire()
        await self.s.uplink(Wire(old),up)
        await self.down(audio)
        await self.s.uplink(Wire(utterance),up)
        await self.down(event("unit.started",input_id="old",unit_index=4),audio)
        self.assertEqual(self.p.stats["late_deltas"],1)
        for i in range(3):
            t[0] += 1
            await self.s.uplink(Wire(voiced(0,0)),up)
        await self.down(audio)
        self.assertTrue(self.p.speaking)
        self.assertEqual([m["content"] for m in up.out if "content" in m],
                         [bridge.duplex.HANDOFF,bridge.duplex.QUESTION_CHECK])
        self.assertEqual(self.p.stats["after_check_audio"],1)
        self.assertEqual(sum(m.get("input",{}).get("input_id")=="spoken" for m in up.out),1)

    async def test_short_switch_without_tool_recovers_after_silent_yield(self):
        now = [10.]
        self.s.clock = self.p.clock = lambda: now[0]
        for reason in ("listen","turn_eos"):
            up = Wire()
            await self.down(audio)
            await self.s.uplink(Wire(self.quiet_packet(self.short_phrase()+bytes(640*24),"q")),up)
            await self.down(event("spoken.end",reason=reason))
            for _ in range(5):
                now[0] += 1
                await self.s.uplink(Wire(voiced(0,0)),up)
            checks = [m["content"] for m in up.out if "content" in m]
            self.assertEqual(checks[1:],[bridge.duplex.RESUME_CHECK])
            self.assertIsNone(self.p.decision)
            reply = dict(audio,audio="reply",input_id="q")
            await self.down(reply)
            self.assertEqual(self.local.out[-1],reply)
        self.assertEqual(self.p.stats["short_followups"],2)

    async def test_single_packet_handoff_cancelled_by_answer_or_explicit_stop(self):
        now = [10.]
        self.s.clock = self.p.clock = lambda: now[0]
        up = Wire()
        await self.down(audio)
        unit = voiced(0,35)
        unit["input"]["input_id"] = "once"
        await self.s.uplink(Wire(unit),up)
        await self.down(listen,dict(audio,input_id="once"),event("spoken.end",reason="turn_eos"))
        for _ in range(4):
            now[0] += 1
            await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertEqual([m["content"] for m in up.out if "content" in m],[bridge.duplex.HANDOFF])
        self.assertEqual(self.p.stats["after_check_audio"],0)
        await self.down(audio)
        await self.s.uplink(Wire(self.quiet_packet(self.short_phrase()+bytes(640*24),"stop")),up)
        await self.down(self.intent(action="stop"))
        for _ in range(4):
            now[0] += 1
            await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertEqual(self.p.stats["question_checks"],0)
        self.assertEqual(self.p.stats["short_followups"],0)

    async def test_multiframe_switch_rechecks_once_only_after_request_ends(self):
        now = [10.]
        self.s.clock = self.p.clock = lambda: now[0]
        await self.down(audio)
        up = Wire()
        for i,n in enumerate((32,26,0,0,0,0)):
            part = voiced(0,n)
            part["input"]["input_id"]=str(i)
            await self.s.uplink(Wire(part),up)
            now[0] += 1
        self.assertEqual([m["content"] for m in up.out if "content" in m],
                         [bridge.duplex.HANDOFF,bridge.duplex.QUESTION_CHECK])
        self.assertEqual([m["input"]["input_id"] for m in up.out if "input" in m],list("012345"))
        self.assertEqual(self.p.stats["question_checks"],1)
        self.assertEqual(self.p.stats["resume_checks"],0)

    async def test_semantic_switch_defers_retry_during_thinking_then_expires(self):
        now = [10.]
        self.s.clock = self.p.clock = lambda: now[0]
        up = Wire()
        await self.down(audio)
        await self.s.uplink(Wire(self.quiet_packet(self.short_phrase()+bytes(640*24),"new")),up)
        response = await self.down(self.intent(),event("think.begin"))
        self.assertEqual([m["content"] for m in response.out if "content" in m],
            ["新要求已经通过刚才的语音给出，当前必须回答它；没听清就向用户确认，禁止继续旧话题。",
             bridge.duplex.SWITCH_CHECK])
        for _ in range(3):
            now[0] += 1
            await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertEqual(self.p.stats["question_checks"],0)
        await self.down(event("think.end"),listen)
        for _ in range(10):
            now[0] += 1
            await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertEqual([m["content"] for m in up.out if "content" in m],
            [bridge.duplex.intent_check(1)])
        self.assertEqual(self.p.stats["silent_after_check"],1)
        self.assertIsNone(self.p.stop_at)

    async def test_short_ack_with_ongoing_story_never_triggers_followup(self):
        now = [10.]
        self.s.clock = self.p.clock = lambda: now[0]
        up = Wire()
        await self.down(audio)
        await self.s.uplink(Wire(self.quiet_packet(self.short_phrase()+bytes(640*24),"ack")),up)
        for _ in range(12):
            now[0] += 1
            await self.down(dict(audio,text="故事还在继续。"))
            await self.s.uplink(Wire(voiced(0,0)),up)
        await self.down(event("spoken.end",reason="turn_eos"))
        for _ in range(4):
            now[0] += 1
            await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertEqual([m["content"] for m in up.out if "content" in m],
            [bridge.duplex.intent_check(1)])
        self.assertNotIn(listen,self.local.out)

    async def test_tagged_short_voice_and_tail_do_not_force_listen(self):
        short = voiced(1,12)
        short["input"]["input_id"]="brief"
        await self.down(dict(audio,audio=base64.b64encode(bytes(96000)).decode()))
        up = Wire()
        await self.s.uplink(Wire(short),up)
        await self.down(listen)
        self.assertIsNotNone(self.s.deferred_end)
        tail = voiced(1,40)
        tail["input"]["input_id"]="tail"
        await self.s.uplink(Wire(tail),up)
        self.assertEqual(up.out[:2],[short,tail])
        self.assertEqual(len(up.out),3)
        self.assertEqual(up.out[-1]["content"],bridge.duplex.HANDOFF)
        self.assertEqual(self.p.stats["forced_listens"],0)
        await asyncio.gather(self.s.end_task,return_exceptions=True)

    @unittest.skipUnless(sys.platform.startswith("linux"),"requires Linux procfd")
    async def test_post_aec_anonymous_pipe_from_child(self):
        mic = bridge.duplex.LiveMic()
        cfg = {"micDebugDump":False,"micDumpPath":"unused"}
        mic.receiver = lambda chunk: self.s.live_audio(self.local,chunk)
        await self.down(audio)
        with mic.attach(cfg):
            path = cfg["micDumpPath"]
            self.assertTrue(cfg["micDebugDump"])
            self.assertTrue(stat.S_ISFIFO(os.stat(path).st_mode))
            child = await asyncio.create_subprocess_exec(sys.executable, "-B", "-c",
                "import sys;open(sys.argv[1],'wb').write(sys.stdin.buffer.read())",path,
                stdin=asyncio.subprocess.PIPE)
            await asyncio.wait_for(child.communicate(self.pcm([1200,2000]*9)),3)
            self.assertEqual(child.returncode,0)
            await asyncio.wait_for(self.s.stop_task,1)
            self.assertEqual(self.local.out,[audio,listen])
        self.assertEqual(cfg,{"micDebugDump":False,"micDumpPath":"unused"})
        self.assertFalse(Path(path).exists())

    async def test_no_procfd_retains_original_packet_path(self):
        from unittest.mock import patch
        cfg = {"micDebugDump":False,"micDumpPath":"unused"}
        with patch("os.pipe",side_effect=OSError("unavailable")):
            with bridge.duplex.LiveMic().attach(cfg):
                self.assertEqual(cfg,{"micDebugDump":False,"micDumpPath":"unused"})
        await self.down(audio)
        src = Wire(voiced(0,30))
        await self.s.uplink(src, Wire())
        self.assertEqual(src.out,[listen])
        self.assertEqual(self.p.stats["live_stop"],0)
        self.assertEqual(self.p.stats["local_stop"],1)

    async def test_short_and_weak_audio_do_not_cut_playback(self):
        await self.down(audio)
        packets = [voiced(0, 12), voiced(0, 50, .002), voiced(0, 50, float('nan'))]
        upstream = Wire()
        await self.s.uplink(Wire(*packets), upstream)
        self.assertEqual(len(upstream.out), 3)
        self.assertEqual(upstream.out[0], packets[0])  # near speech stays exact
        self.assertEqual(upstream.out[2], packets[2])  # invalid input untouched
        before = array("f"); before.frombytes(base64.b64decode(packets[1]["input"]["audio_base64"]))
        after = array("f"); after.frombytes(base64.b64decode(upstream.out[1]["input"]["audio_base64"]))
        self.assertLess(max(abs(x) for x in after), max(abs(x) for x in before))
        self.assertGreater(max(abs(x) for x in after), 0)
        self.assertTrue(self.s.speaking)
        self.assertEqual(self.p.stats["local_stop"], 0)

    async def test_barge_in_discards_only_old_audio(self):
        await self.down(event("unit.started", input_id="old", unit_index=0),audio, call)
        upstream = Wire()
        unit = voiced(10, 42)
        src = Wire(unit)
        await self.s.uplink(src, upstream)
        self.assertEqual(src.out, [listen])
        self.assertEqual(upstream.out,[unit])
        self.assertEqual(self.p.stats["local_stop"], 1)
        self.assertEqual(self.p.stats["yield_events"], 0)
        self.local.out.clear()
        new = event("unit.started",input_id="new",unit_index=1)
        await self.down(audio, new, audio)
        self.assertEqual(self.local.out, [new,audio])
        self.assertEqual(self.p.stats["dropped_audio"], 1)
        self.assertEqual(self.p.stats["audio_after_stop"], 1)
        await self.p.task
        self.assertEqual(self.p.stats["tool_cancelled"], 0)
        self.assertEqual(self.p.stats["tool_done"], 1)
        self.assertEqual(self.p.stats["tool_yields"], 1)

    async def test_first_reply_without_any_turn_marker_is_audible(self):
        await self.down(audio)
        await self.s.uplink(Wire(voiced(0,35)), Wire())
        await self.down(audio)
        self.assertEqual(self.local.out,[audio,audio])
        self.assertEqual(self.p.stats["audio_after_stop"],1)
        self.assertEqual(self.p.stats["dropped_audio"],0)

    async def test_committed_slot_and_missing_boundary(self):
        now = [3.]
        self.p.clock = lambda: now[0]
        for edge in (event("unit.committed",unit_index=2),event("spoken.end",reason="slot_eos"),None):
            await self.down(event("unit.started",unit_index=2),audio)
            await self.s.uplink(Wire(voiced(3,25)),Wire())
            if edge:
                await self.down(edge)
            else:
                now[0] += 1.1
            await self.down(audio)
            self.assertTrue(self.p.speaking)
        self.assertEqual(self.p.stats["audio_after_stop"],3)

    async def test_check_only_after_user_finishes_and_only_once(self):
        now = [1.]
        self.p.clock = lambda: now[0]
        upstream = Wire()
        await self.down(audio)
        for length in (31,22,0,9,0,0,0,0):
            await self.s.uplink(Wire(voiced(0,length)),upstream)
            now[0] += 1
        self.assertEqual([x["type"] for x in upstream.out],
                         ["input.append"]*6+["input.standalone_event"]+["input.append"]*2)
        self.assertIn("保持安静",upstream.out[6]["content"])
        await self.down(audio)
        self.assertEqual(self.p.stats["after_check_audio"],1)

    async def test_do_not_prompt_over_thinking_or_fresh_answer(self):
        now = [1.]
        self.p.clock = lambda: now[0]
        upstream = Wire()
        await self.down(audio)
        await self.s.uplink(Wire(voiced(0,32)),upstream)
        await self.down(event("think.begin"))
        for _ in range(3):
            now[0]+=1
            await self.s.uplink(Wire(voiced(0,0)),upstream)
        await self.down(event("think.end"),audio)
        now[0]+=1
        await self.s.uplink(Wire(voiced(0,0)),upstream)
        self.assertEqual(self.p.stats["question_checks"],0)

    async def test_long_queue_survives_listen_and_ack_passes_immediately(self):
        now = [10.]
        self.p.clock = self.s.clock = lambda: now[0]
        block = dict(audio, audio=base64.b64encode(bytes(96000)).decode())
        ack = event("unit.committed",unit_index=3)
        await self.down(*([block]*5))
        await self.s.uplink(Wire(voiced(0,0)), Wire())
        await self.down(listen,ack)
        now[0]+=3
        await self.down(listen)
        self.assertEqual(self.local.out,[block]*5+[ack])
        self.assertEqual(self.p.stats["peak_queue_ms"],5000)
        self.assertEqual(self.p.stats["quiet_drain"],1)
        src = Wire(voiced(4,39))
        await self.s.uplink(src,Wire())
        self.assertEqual(src.out,[listen])
        await asyncio.gather(self.s.end_task,return_exceptions=True)
        self.assertEqual(self.p.stats["tail_stop"],1)

    async def test_brief_sound_keeps_long_tail_and_user_can_still_stop(self):
        block = dict(audio,audio=base64.b64encode(bytes(96000)).decode())
        await self.down(block,block,block)
        await self.s.uplink(Wire(voiced(2,12)),Wire())
        await self.down(listen)
        self.assertEqual(self.local.out,[block]*3)
        self.assertEqual(self.p.stats["long_drain"],1)
        src = Wire(voiced(0,28))
        await self.s.uplink(src,Wire())
        self.assertEqual(src.out,[listen])
        self.assertIsNone(self.p.finish_at)
        await asyncio.gather(self.s.end_task,return_exceptions=True)

    async def test_one_finish_check_only_for_incomplete_silent_turn(self):
        t = [10.]
        self.s.clock = self.p.clock = lambda: t[0]
        up = Wire()
        block = dict(audio,steps=[dict(kind="text",text="装到最")],
                     audio=base64.b64encode(bytes(96000)).decode())
        await self.down(block,block)
        await self.s.uplink(Wire(voiced(2,9)),up)
        await self.down(listen)
        for _ in range(2):
            t[0]+=1
            await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertEqual(self.p.stats["finish_checks"],0)
        self.s.take_end()
        await asyncio.gather(self.s.end_task,return_exceptions=True)
        for _ in range(2):
            t[0]+=1
            await self.s.uplink(Wire(voiced(0,0)),up)
        self.assertEqual(self.p.stats["finish_checks"],1)
        self.assertEqual(self.p.stats["listen_mid"],1)
        self.assertIn("自然接续",up.out[-2]["content"])
        await self.down(audio,listen)
        self.assertEqual(self.p.stats["finish_audio"],1)
        self.assertIsNone(self.p.finish_at)
        self.assertNotIn("装到最",json.dumps(self.p.stats,ensure_ascii=False))

    async def test_no_finish_on_complete_sentence_or_followup(self):
        end = event("spoken.end",reason="turn_eos")
        await self.s.uplink(Wire(voiced(0,0)),Wire())
        await self.down(dict(audio,text="放好了。”"),end)
        self.assertIsNone(self.p.finish_at)
        await self.down(audio,end)
        self.assertIsNotNone(self.p.finish_at)
        await self.s.uplink(Wire(voiced(0,25)),Wire())
        self.assertIsNone(self.p.finish_at)

    async def test_short_sound_keeps_small_tail_only(self):
        block = dict(audio,audio=base64.b64encode(bytes(11520)).decode())
        await self.down(block)
        await self.s.uplink(Wire(voiced(0,7)),Wire())
        await self.down(listen)
        await self.s.end_task
        self.assertEqual(self.local.out,[block,event("spoken.end",reason="turn_eos")])
        self.assertEqual(self.p.stats["brief_drain"],1)
        self.assertEqual(self.p.stats["tail_released"],1)
        await self.down(block)
        await self.s.uplink(Wire(voiced(0,16)),Wire())
        await self.down(listen)
        self.assertEqual(self.local.out[-1],listen)

    async def test_free_and_guide_keep_separate_tools_with_common_transport(self):
        for free in (True,False):
            g = Guide()
            g.free = free
            msg = json.loads(bridge.initialize(init(),g))
            self.assertEqual(len(msg["payload"]["system"]["tools"]),1 if free else 4)
            s = bridge.Stream(g,Path(self.tmp.name),"offline")
            await s.downlink(self.local,Wire({"type":"session.created"},audio))
            src = Wire(voiced(0,33))
            upstream = Wire()
            await s.uplink(src,upstream)
            self.assertEqual(src.out,[listen])
            self.assertEqual(upstream.out,[voiced(0,33)])
            self.assertIsNone(s.probe)
            s.disconnect()

    async def test_barge_across_units_and_bound_on_suppression(self):
        t = [1.0]
        self.p.clock = lambda: t[0]
        await self.down(audio)
        await self.s.uplink(Wire(voiced(38,50)), Wire())
        self.assertTrue(self.s.speaking)
        t[0] += 1
        await self.s.uplink(Wire(voiced(0,13)), Wire())
        self.assertEqual(self.p.stats["local_stop"], 1)
        t[0] += 2.6
        await self.down(audio)
        self.assertTrue(self.s.speaking)

    async def test_no_local_cut_while_idle(self):
        upstream = Wire()
        await self.s.uplink(Wire(voiced(0,50)), upstream)
        self.assertNotIn("force_listen", upstream.out[0]["input"])

    async def test_short_yield_never_blocks_stop_then_checks_only_after_silence(self):
        t = [1.]
        self.p.clock = lambda: t[0]
        upstream = Wire()
        for _ in range(2):
            await self.down(dict(audio,text="说完了。"))
            await self.s.uplink(Wire(voiced(10,18)), upstream)
            await self.down(listen)
            self.assertEqual(self.local.out[-1], listen)
            t[0] += 1
            await self.s.uplink(Wire(voiced(0,0)), upstream)
            t[0] += 1
        events = [x for x in upstream.out if x["type"] == "input.standalone_event"]
        self.assertEqual(len(events), 1)
        self.assertIn("禁止续讲",events[0]["content"])
        self.assertEqual(self.p.stats["short_yields"], 2)
        self.assertEqual(self.p.stats["resume_checks"], 1)

    async def test_no_review_after_new_input_or_resumed_speech(self):
        t = [1.]
        self.p.clock = lambda: t[0]
        upstream = Wire()
        for next_input in (True, False):
            await self.down(audio)
            await self.s.uplink(Wire(voiced(3,12)), upstream)
            await self.down(listen)
            t[0] += 1
            if next_input:
                await self.s.uplink(Wire(voiced(0,30)), upstream)
            else:
                await self.down(audio)
            await self.s.uplink(Wire(voiced(0,0)), upstream)
        self.assertEqual(self.p.stats["resume_checks"], 0)

    async def test_wait_and_backchannel_transport(self):
        await self.down(*([listen] * 5))
        self.assertEqual(self.p.stats["listen_run"], 5)
        self.assertEqual(self.p.stats["yield_events"], 0)
        await self.down(audio, event("spoken.end", reason="slot_eos"),
                        event("spoken.end", reason="tts_pad"), audio)
        self.assertTrue(self.s.speaking)
        await self.s.uplink(Wire(packet), Wire())
        self.assertEqual(self.p.stats["input_during_speech"], 1)
        await self.down(event("spoken.end", reason="turn_eos"), listen)
        self.assertEqual(self.p.stats["yield_events"], 0)

    async def test_four_way_overlap(self):
        upstream = await self.down(call, event("think.begin"), event("think.delta", text="private"),
                                   audio)
        self.assertFalse(upstream.out)
        await self.s.uplink(Wire(packet, packet), upstream)
        self.assertEqual(upstream.out, [packet, packet])
        await self.down(event("think.end"), event("spoken.end", reason="turn_eos"))
        await self.p.task
        self.assertEqual(upstream.out[-1]["type"], "input.tool_result")
        self.assertIn("2个音频包", upstream.out[-1]["content"])
        self.assertEqual(self.p.stats["input_speech_think_tool"], 2)
        self.assertEqual(self.p.stats["tool_done"], 1)
        self.assertEqual(self.p.stats["think_events"], 1)
        self.assertNotIn("private", json.dumps(self.p.stats))
        self.assertNotIn("private", (Path(self.tmp.name)/"progress.json").read_text())

    async def test_yield_forwards_listen_without_losing_measurement(self):
        w = await self.down(call, audio, listen, listen, call)
        await self.p.task
        self.assertEqual(self.local.out, [audio, listen, listen])
        self.assertEqual(len(w.out), 1)
        self.assertIn("用户最新要求", w.out[0]["content"])
        self.assertIn("音频包", w.out[0]["content"])
        self.assertEqual(self.p.stats["tool_cancelled"], 0)
        self.assertEqual(self.p.stats["tool_done"], 1)
        self.assertEqual(self.p.stats["tool_yields"], 1)
        self.assertEqual(self.p.stats["yield_events"], 1)

    async def test_tail_guard_expires_without_clipping_new_turn(self):
        t = [12.]
        self.s.clock = lambda: t[0]
        end = event("spoken.end", reason="turn_eos")
        await self.down(audio, end)
        t[0] += 1
        await self.down(listen)
        self.assertEqual(self.local.out, [audio, end])
        t[0] += 1.1
        await self.down(listen)
        self.assertEqual(self.local.out, [audio, end, listen])
        await self.down(audio, end, audio, listen)
        self.assertEqual(self.local.out[-4:], [audio, end, audio, listen])
        self.assertEqual(self.p.stats["tail_protected"], 1)
        self.assertEqual(self.p.stats["yield_events"], 1)

    async def test_normal_turn_end_while_tool_is_measuring(self):
        end = event("spoken.end", reason="turn_eos")
        w = await self.down(call, audio, end, listen)
        await self.p.task
        self.assertEqual(self.local.out, [audio, end])
        self.assertEqual(w.out[0]["type"], "input.tool_result")
        self.assertEqual(self.p.stats["tool_done"], 1)
        self.assertEqual(self.p.stats["tool_yields"], 0)

    async def test_stop_during_estimated_playback_tail(self):
        long_audio = dict(audio, audio=base64.b64encode(bytes(96000)).decode())
        end = event("spoken.end",reason="turn_eos")
        await self.down(long_audio, end, listen)
        self.assertEqual(self.local.out,[long_audio])
        self.assertEqual(self.p.stats["tail_held"],1)
        src = Wire(voiced(1,21,level=.045))
        upstream = Wire()
        await self.s.uplink(src, upstream)
        self.assertEqual(src.out,[listen])
        self.assertNotIn("force_listen",upstream.out[0]["input"])
        self.assertEqual(self.p.stats["tail_stop"],1)
        await asyncio.gather(self.s.end_task,return_exceptions=True)
        self.assertIsNone(self.s.deferred_end)
        await self.down(audio)
        self.assertEqual(self.local.out[-1],audio)

    async def test_new_turn_flushes_end_marker_first(self):
        long_audio = dict(audio, audio=base64.b64encode(bytes(96000)).decode())
        end = event("spoken.end",reason="turn_eos")
        await self.down(long_audio, end, listen, audio, listen)
        self.assertEqual(self.local.out,[long_audio,end,audio,listen])
        await asyncio.gather(self.s.end_task,return_exceptions=True)

    async def test_end_marker_delivered_exactly_once(self):
        block = dict(audio,audio=base64.b64encode(bytes(24000)).decode())
        end = event("spoken.end",reason="turn_eos")
        await self.down(block,end,end)
        await self.s.end_task
        self.assertEqual(self.local.out,[block,end])

    async def test_classify_untriggered_packets(self):
        await self.down(audio)
        await self.s.uplink(Wire(packet,voiced(0,0),voiced(10,17)),Wire())
        for k in ("gate_invalid","gate_quiet","gate_below_trigger"):
            self.assertEqual(self.p.stats[k],1)

    async def test_weak_activity_requires_server_yield(self):
        await self.down(audio)
        packet = voiced(1,29,level=.012)
        src, up = Wire(packet), Wire()
        await self.s.uplink(src,up)
        self.assertFalse(src.out)
        self.assertEqual(up.out,[packet])
        self.assertEqual(self.p.stats["soft_candidates"],1)
        self.assertTrue(self.p.speaking)
        await self.down(listen)
        self.assertEqual(self.local.out[-1],listen)
        self.assertFalse(self.p.speaking)

    async def test_playback_envelope_vetoes_echo_but_not_new_speech(self):
        now=[10.]
        self.p.clock = self.s.clock = lambda:now[0]
        def block(values,n):
            return base64.b64encode(b"".join(struct.pack("<ff",v,-v)*n for v in values)).decode()
        levels = [.035 + .01*((i*11)%7) if i%9 else .002 for i in range(50)]
        out=dict(audio,audio=block(levels,240),sample_rate=24000)
        await self.down(out,out)
        now[0]+=1
        echo={"type":"input.append","input":{"audio_base64":block([.6*v for v in levels],160)}}
        up,src=Wire(),Wire(echo)
        await self.s.uplink(src,up)
        self.assertFalse(src.out)
        self.assertEqual(len(up.out), 1)
        self.assertEqual(up.out[0]["type"], "input.append")
        self.assertEqual(self.p.stats["echo_matches"],1)
        await self.down(listen)
        self.assertEqual(self.p.stats["guarded_yields"],1)
        self.assertEqual(self.local.out,[out,out])
        src=Wire(voiced(2,39))
        await self.s.uplink(src,up)
        self.assertEqual(src.out,[listen])
        self.assertFalse(self.p.gate.reference.blocks)
        await asyncio.gather(self.s.end_task,return_exceptions=True)

    async def test_reference_discards_old_and_flat_audio(self):
        ref=self.p.gate.reference
        ref.add(base64.b64encode(bytes(96000)).decode(),24000,10.)
        self.assertFalse(ref.matches([.05]*50,11.))
        self.assertFalse(ref.matches([.01,.04]*25,20.))
        self.p.stop()
        self.assertFalse(ref.blocks)

    async def test_abort_after_yield_still_wins(self):
        w = await self.down(call, audio, listen, event("tool_call.abort", tool_call_id="measure"))
        await asyncio.gather(self.p.task, return_exceptions=True)
        self.assertFalse(w.out)
        self.assertEqual(self.p.stats["cancel_server"], 1)
        self.assertEqual(self.p.stats["tool_cancelled"], 1)

    async def test_abort_and_duplicate(self):
        w = await self.down(call, call, event("tool_call.abort", tool_call_id="measure"), call)
        await asyncio.gather(self.p.task, return_exceptions=True)
        self.assertFalse(w.out)
        self.assertEqual(self.p.stats["tool_started"], 1)
        self.assertEqual(self.p.stats["tool_cancelled"], 1)

    async def test_silent_listen_does_not_cancel(self):
        w = await self.down(call, listen, listen)
        await self.p.task
        self.assertEqual(self.p.stats["tool_done"], 1)
        self.assertEqual(len(w.out), 1)

    async def test_disconnect_preserves_no_late_result(self):
        w = await self.down(call, {"type":"session.closed"})
        await asyncio.gather(self.p.task, return_exceptions=True)
        self.assertFalse(w.out)
        self.assertIsNone(self.p.pending)

    async def test_unknown_tool_is_rejected(self):
        w = await self.down(dict(call, call={"name":"unknown","arguments":"{}"}))
        self.assertEqual(self.p.stats["tool_rejected"], 1)
        self.assertEqual(len(w.out), 1)
        self.assertFalse(self.p.pending)

    async def test_noise_filter_never_touches_the_barge_in_packet(self):
        await self.down(audio)
        packet = voiced(0, 40, level=.03)
        upstream = Wire()
        await self.s.uplink(Wire(packet), upstream)
        self.assertEqual(self.p.stats["local_stop"], 1)
        self.assertEqual(upstream.out, [packet])
