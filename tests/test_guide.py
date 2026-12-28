"""Synthetic observations and v5 packets. No real scene, account or camera."""
import asyncio
import base64
import copy
import inspect
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bridge
import coach_display
from guide import Guide, verdict, validate, tabletop_example


def step(action, target, direction, diagram, *checks):
    return dict(action=action, target=target, direction=direction, diagram=diagram, checks=list(checks))


RACK = step("放入长连接板", "长连接板", "连接孔朝两侧板之间", "inward", "左端就位", "右端就位")
CASES = [
    ("家具", RACK),
    ("积木", step("把蓝砖放在黄砖上", "蓝色方砖", "两块左边缘齐平", "align", "蓝砖在黄砖上方")),
    ("断电硬件", step("放置外壳盖板", "白色盖板", "缺口朝右", "right", "四角齐平", "开口露出")),
    ("手工", step("给卡片贴花", "纸花", "", "none", "花心位于圆框中")),
]


def plan(steps=None):
    return dict(goal="按示例操作", reference="用户展示的示意图及明确描述", risk="visual",
                steps=copy.deepcopy(steps or [RACK, step("放好底板", "底板", "", "none", "四角入槽")]))


def ok(s=RACK, **overrides):
    return dict(dict(clear=True, position="work", part="right",
                     direction="yes" if s["direction"] else "na", checks=["yes"] * len(s["checks"])), **overrides)


def active(steps=None):
    g = Guide()
    g.connect()
    g.invoke("propose", plan(steps))
    g.invoke("confirm", {"revision": g.revision})
    assert g.active
    return g


def feed(g, t, data, key=None):
    return g.observe(g.frame(t, key or str(t).encode()), data, t + .1)


class GuideTests(unittest.TestCase):
    def test_fixed_plan_is_immutable_during_demo(self):
        g = active(tabletop_example()["steps"])
        g.example = True
        g.invoke("propose", plan())
        self.assertIn("左右对折", g.step["action"])
        system = json.loads(bridge.initialize(init(), g))["payload"]["system"]
        self.assertEqual([t["function"]["name"] for t in system["tools"]], ["recheck"])
        self.assertIn("左长边对齐右长边", system["segments"][-1]["text"])

    def test_tool_argument_compatibility(self):
        body = plan()
        body["steps"][0]["checks"] = json.dumps(body["steps"][0]["checks"])
        body["steps"] = json.dumps(body["steps"])
        name, result = bridge.tool_args({"name":"propose", "call":{"arguments":None},
                                         "args_raw":json.dumps(body)})
        self.assertEqual(name, "propose")
        validate(result)
        self.assertEqual(result, plan())
        self.assertEqual(bridge.tool_args({"name":"confirm", "arguments":{"revision":"1"}}),
                         ("confirm", {"revision":1}))
        with self.assertRaises(ValueError):
            bridge.tool_args({"call":{"name":"confirm","arguments":"[]"}})

    def test_json_requires_one_unambiguous_object(self):
        raw = json.dumps(ok())
        self.assertEqual(bridge.parse_result("```json\n"+raw+"\n```"), ok())
        for bad in (raw+raw, "maybe "+raw, '{"clear":false,"clear":true}'):
            with self.assertRaises(ValueError):
                bridge.parse_result(bad)

    def test_paper_reply_formats(self):
        def decode(raw, reason="stop"):
            choice = {"message": {"content": raw}, "finish_reason": reason}
            return bridge.decode_review_reply(json.dumps({"choices": [choice]}).encode())["match"]
        for raw in (" YES. ", "是", "答案：符合", '{"match":"YES"}', {"match": True},
                    "\x60\x60\x60json\n{\"result\":true}\n\x60\x60\x60",
                    [{"type":"text","text":"ye"},{"type":"text","text":"s"}]):
            self.assertEqual(decode(raw), "yes")
        self.assertEqual(decode("<think>yes</think>no"), "no")
        self.assertEqual(decode("看不清"), "unknown")
        self.assertEqual(decode("没有纸"), "absent")
        for raw in ("yes or no", "not yes", "yes, but unsure", '{"match":"yes","match":"no"}',
                    {"match":"yes","answer":"no"}, "<think>yes", None, "", [], 1):
            with self.assertRaises(bridge.ReviewFormatError):
                decode(raw)
        with self.assertRaises(bridge.ReviewFormatError) as error:
            decode("yes", "length")
        self.assertEqual(error.exception.stage, "unfinished")
        for body in (b"{", b'{"choices":[]}', b"x"*65537):
            with self.assertRaises(bridge.ReviewFormatError):
                bridge.decode_review_reply(body)

    def test_explicit_example(self):
        g = Guide()
        g.connect()
        g.invoke("propose", tabletop_example())
        g.invoke("confirm", {"revision": g.revision})
        g.example = True
        checks = [step["checks"][0] for step in g.plan["steps"]]
        for i, expected in enumerate(checks):
            prompt = bridge.review_criteria(g)
            self.assertTrue(prompt.startswith(bridge.PAPER_PROMPT + expected))
            if i == 3:
                self.assertIn("手捏", prompt)
                self.assertIn("摊开", prompt)
            else:
                self.assertEqual(prompt, bridge.PAPER_PROMPT + expected)
            for j, other in enumerate(checks):
                if j != i:
                    self.assertNotIn(other, prompt)
            t = 10*i
            stale = g.frame(t, b"old")
            for j, data in enumerate(({"match": "absent"}, {"match": "unknown"}, {"match": "no"},
                                      {"shape": "roof"}, {"match": "yes", "extra": True},
                                      {"match": ["yes"]}, {"match": True})):
                feed(g, t+j, data)
                self.assertEqual(g.index, i)
            self.assertIn("已核对", feed(g, t+7, {"match": "yes"}))
            self.assertEqual(g.index, i+1)
            self.assertIsNone(g.observe(stale, {"match": "yes"}, t+8))
            self.assertEqual(g.index, i+1)
        self.assertFalse(g.active)
        self.assertEqual(len(g.completed), 5)

    def test_current_install_question_and_reply(self):
        g = active()
        text = bridge.review_criteria(g)
        self.assertEqual(json.loads(text.removeprefix(bridge.VISION_PROMPT)),
                         {key: g.step[key] for key in ("action", "target", "direction", "checks")})
        self.assertNotIn("放好底板", text)
        self.assertNotIn("纸张", text)
        old = g.frame(0, b"before-recheck")
        g.invoke("recheck", {})
        g.observe(old, {"installed":"yes"}, 1)
        for t, answer in enumerate(("unknown", "absent", "no", "bad", True), 2):
            feed(g, t, {"installed":answer})
        self.assertEqual(g.index, 0)
        with patch.object(bridge.http.client, "HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"choices":[{"message":{"content":"YES"}}]}).encode()
            answer = bridge.verify("dummy", text, "image")
            self.assertEqual(answer, {"installed":"yes"})
            self.assertEqual(bridge.verify("dummy", bridge.PAPER_PROMPT+"test", "image"), {"match":"yes"})
        self.assertIn("已核对", feed(g, 8, answer))
        self.assertEqual(g.index, 1)
        self.assertIn("放好底板", bridge.review_criteria(g))

    def test_paper_result_cannot_pass_install(self):
        g = active()
        self.assertTrue(bridge.review_criteria(g).startswith(bridge.VISION_PROMPT))
        for t in range(2):
            feed(g, t, {"match": "yes"})
        self.assertEqual(g.index, 0)

    def test_four_domains(self):
        for label, s in CASES:
            with self.subTest(domain=label):
                g = active([s])
                self.assertIsNone(feed(g, 1, ok(s)))
                self.assertIn("核对", feed(g, 2, ok(s)))
                self.assertEqual(g.completed, [(1, 0)])
                self.assertFalse(g.active)
                self.assertIsNone(g.frame(3, b"new"))

    def test_rack_walkthrough(self):
        g = active()
        for t, result, hint in (
                (0, ok(part="wrong", position="held"), "换成"),
                (2, ok(direction="no", position="held"), None),
                (4, ok(direction="no"), "连接孔"),
                (6, ok(direction="no"), None),
                (8, ok(checks=["yes", "no"]), "右端")):
            self.assertIsNone(feed(g, t, result))
            self.assertEqual(g.index, 0)
            notice = feed(g, t+1, result)
            if hint:
                self.assertIn(hint, notice)
            else:
                self.assertIsNone(notice)
        self.assertIsNone(feed(g, 10, ok()))
        stale = g.frame(11, b"late")
        self.assertIn("放好底板", feed(g, 11, ok()))
        self.assertIsNone(g.observe(stale, ok(), 11.2))
        self.assertEqual(g.index, 1)
        self.assertEqual(g.completed, [(1, 0)])

    def test_malformed_occluded_and_incomplete(self):
        for bad in (None, {}, ok(part="multiple"), ok(clear=1), ok(direction="na"),
                    ok(clear=False), ok(direction="unknown"), ok(checks=["yes"]),
                    ok(checks=["yes", "unknown"]), ok(extra="pass"), ok(checks=[True, True])):
            g = active()
            feed(g, 0, ok())
            self.assertEqual(verdict(g.step, bad), "unclear")
            feed(g, 1, bad)
            feed(g, 2, ok())
            self.assertEqual(g.index, 0)

    def test_duplicate_early_expired_out_of_order(self):
        g = active()
        feed(g, 0, ok(), b"A")
        feed(g, 1, ok(), b"A")
        feed(g, 1.2, ok(), b"B")
        feed(g, .8, ok())
        g.observe(g.frame(2, b"C"), ok(), 6.1)
        feed(g, 7, ok())
        feed(g, 14, ok())
        self.assertFalse(g.completed)

    def test_recheck_pause_reconnect(self):
        g = active()
        feed(g, 1, ok())
        late = g.frame(2, b"old")
        g.invoke("recheck", {})
        g.observe(late, ok(), 2.1)
        feed(g, 3, ok())
        late = g.frame(4, b"old")
        g.pause()
        self.assertIsNone(g.frame(5, b"A"))
        g.connect()
        g.observe(late, ok(), 5.1)
        feed(g, 6, ok())
        self.assertEqual(g.index, 0)
        feed(g, 7, ok())
        self.assertEqual(g.index, 1)
        g.pause()
        g.connect()
        self.assertEqual(g.index, 1)

    def test_plan_revision_consent_and_risk(self):
        g = active()
        old = g.frame(1, b"A")
        g.invoke("propose", plan())
        for r in (1, True, "2", 2.0):
            g.invoke("confirm", {"revision": r})
            self.assertFalse(g.active)
        g.invoke("confirm", {"revision": 2})
        self.assertFalse(g.current(old))
        for bad in (dict(risk="unknown"), dict(goal="燃气管改造"), dict(steps=[]),
                    dict(steps=[dict(RACK, checks=[])]), dict(steps=[dict(RACK, diagram="fake")])):
            g.invoke("propose", dict(plan(), **bad))
            self.assertFalse(g.active)
            self.assertIsNone(g.step)

    def test_schematic(self):
        for _, s in CASES:
            image = Mock()
            coach_display.paint(image, ["1/1", s["action"], "核对中", s["direction"], s["diagram"]],
                                lambda *args: args)
            self.assertEqual(image.draw_line.called, s["diagram"] != "none")

    def test_pause_bottom_left_and_exit_top_right(self):
        image = Mock()
        coach_display.paint(image, ["1/5", "纸张竖放，左右对折", "核对中", "左长边对齐右长边，压实后先别展开", "right"],
                            lambda *args: args)
        labels = [(c.args[0], c.args[1], c.args[2]) for c in image.draw_string.call_args_list]
        pauses = [(x, y) for x, y, label in labels if label == "暂停"]
        exits = [(x, y) for x, y, label in labels if label == "退出"]
        self.assertEqual(len(pauses), 1)
        self.assertEqual(len(exits), 1)
        x, y = pauses[0]
        px, py, pw, ph = coach_display.PAUSE_BUTTON
        self.assertTrue(px <= x < px + pw and py <= y < py + ph)
        self.assertLess(px, 640 // 2)
        self.assertGreater(py, 480 // 2)
        x, y = exits[0]
        ex, ey, ew, eh = coach_display.EXIT_BUTTON
        self.assertTrue(ex <= x < ex + ew and ey <= y < ey + eh)
        self.assertGreater(ex, 640 // 2)
        self.assertLess(ey + eh, 52)
        # The former top-right label position is gone; the new full-width header owns that area.
        self.assertFalse(any(x >= 500 and y < 52 and label != "退出" for x, y, label in labels))
        rects = [c.args[:4] for c in image.draw_rect.call_args_list]
        self.assertIn((0, 0, 640, 52), rects)

    def test_overlay_owns_only_pause_in_bottom_row_and_never_redraws_native_keys(self):
        # The video status and native-control mirroring were removed after real-device feedback.
        for name in ("VIDEO_STATUS", "NATIVE_BUTTONS", "NATIVE_CENTERS", "compose_controls",
                     "control_template", "BARS", "video_active", "menu_controls", "MENU_PATCH",
                     "MENU_PAUSE_BUTTON"):
            self.assertFalse(hasattr(coach_display, name), name)
        image = Mock()
        coach_display.paint(image, ["1/5", "纸张竖放，左右对折", "核对中", "左长边对齐右长边", "right"],
                            lambda *args: args)
        labels = [(c.args[0], c.args[1], c.args[2]) for c in image.draw_string.call_args_list]
        bottom_labels = [(x, y, label) for x, y, label in labels if y >= 370]
        self.assertEqual([label for _, _, label in bottom_labels], ["暂停"])
        self.assertFalse(any("视频" in label for _, _, label in labels))
        rects = [c.args[:4] for c in image.draw_rect.call_args_list]
        bottom_rects = [r for r in rects if r[1] >= 370]
        self.assertIn(coach_display.CONTROL_AREA, bottom_rects)
        self.assertGreater(len(bottom_rects), 8)
        left, top, width, height = coach_display.CONTROL_AREA
        for x, y, w, h in bottom_rects:
            self.assertGreaterEqual(x, left)
            self.assertGreaterEqual(y, top)
            self.assertLessEqual(x + w, left + width)
            self.assertLessEqual(y + h, top + height)
        # Native microphone/mode/settings occupy x >= 170; all app drawing stays left of them.
        for c in image.draw_rect.call_args_list:
            x, y, w, h = c.args[:4]
            if y >= 370:
                self.assertLessEqual(x + w, 170)
        for c in image.draw_line.call_args_list:
            x, y, u, v = c.args[:4]
            self.assertTrue(max(x, u) < 170 or min(y, v) < 370)
        for x, y, _ in bottom_labels:
            self.assertTrue(left <= x < left + width)
            self.assertEqual(coach_display.control_at(x + 8, y + 8), "pause")

    def test_session_and_settings_touch_targets_do_not_steal_native_keys(self):
        ex, ey, ew, eh = coach_display.EXIT_BUTTON
        px, py, pw, ph = coach_display.PAUSE_BUTTON
        # Active session: exit is upper-right, pause is the only bottom-left control.
        self.assertGreater(ex, 500)
        self.assertEqual(coach_display.control_at(ex + ew // 2, ey + eh // 2), "exit")
        self.assertEqual(coach_display.control_at(px + pw // 2, py + ph // 2), "pause")
        self.assertFalse(coach_display.pause_hit(600, 26))
        for x in range(0, 640):
            if px <= x < px + pw:
                continue
            self.assertIsNone(coach_display.control_at(x, py + ph // 2))
        for x in range(170, 640):
            self.assertIsNone(coach_display.control_at(x, 425))
        self.assertLessEqual(px + pw, 170)
        # The app has no settings-page controls at all: only native back/rows respond there.
        self.assertFalse(hasattr(coach_display, "menu_controls"))
        self.assertFalse(hasattr(coach_display, "MENU_PAUSE_BUTTON"))
        self.assertEqual(list(inspect.signature(coach_display.control_at).parameters), ["x", "y"])
        # Native passthrough pages intercept their visible top-right exit as a real app exit.
        for x in (572, 600, 628, 631):
            self.assertEqual(coach_display.passthrough_action(x, 26), "exit")
        for x, y in ((132, 425), (94, 438), (600, 60), (540, 26), (280, 420)):
            self.assertIsNone(coach_display.passthrough_action(x, y))
        with tempfile.TemporaryDirectory() as folder:
            coach_display.request_control(folder, "exit")
            self.assertEqual((Path(folder) / "pause.request").read_text(), "exit")

    def test_settings_and_non_running_pages_bypass_all_custom_drawing(self):
        body = bytes((24, 24, 28))
        frame = bytearray(body * (640 * 480))

        def put(x, y, rgb):
            pos = (640 * y + x) * 3
            frame[pos:pos + 3] = bytes(rgb)

        put(0, 0, coach_display.MENU_BG)
        put(5, 51, coach_display.MENU_BG)
        put(20, 10, (110, 112, 120))
        self.assertTrue(coach_display.native_settings(bytes(frame)))
        put(20, 10, (222, 222, 227))  # pressed gray back key stays gray
        self.assertTrue(coach_display.native_settings(bytes(frame)))
        put(20, 10, (30, 31, 37))  # idle O5 header
        self.assertFalse(coach_display.native_settings(bytes(frame)))
        put(0, 0, (30, 31, 37))
        self.assertFalse(coach_display.native_settings(bytes(frame)))
        self.assertFalse(coach_display.native_settings(b"short"))
        # Only the native red end key means an active session is safe to overlay.
        running = bytearray(body * (640 * 480))
        pos = (380 * 640 + 20) * 3
        running[pos:pos + 3] = bytes((235, 92, 92))
        self.assertTrue(coach_display.native_session_active(bytes(running)))
        running[pos:pos + 3] = bytes((72, 199, 118))  # native "开始对话" idle/ended green
        self.assertFalse(coach_display.native_session_active(bytes(running)))
        self.assertFalse(coach_display.native_session_active(b"short"))
        # Settings wins over any other state and is never painted by the feeder.
        put(0, 0, coach_display.MENU_BG)
        put(5, 51, coach_display.MENU_BG)
        put(20, 10, (110, 112, 120))
        frame[pos:pos + 3] = bytes((235, 92, 92))
        self.assertTrue(coach_display.native_settings(bytes(frame)))

    def test_pause_hit_target_and_request_marker(self):
        px, py, pw, ph = coach_display.PAUSE_BUTTON
        self.assertTrue(coach_display.pause_hit(px, py))
        self.assertTrue(coach_display.pause_hit(px + pw - 1, py + ph - 1))
        for x, y in [(px - 1, py), (px, py - 1), (px + pw, py), (px, py + ph), (600, 26), (14, 14)]:
            self.assertFalse(coach_display.pause_hit(x, y))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            coach_display.request_control(root, "pause")
            self.assertTrue((root / "pause.request").is_file())
            self.assertFalse((root / "pause.request.tmp").exists())
            marker = (root / "pause.request").read_text(encoding="ascii")
            self.assertGreater(float(marker), 0)

    def test_touch_worker_catches_fast_exit_between_video_frames(self):
        # Frame display is slow; touch polling must not wait for screen.show().
        touch = Mock()
        touch.read.side_effect = [(0, 0, False), (627, 12, True)]
        view = {"mode": "active", "action": None}
        with tempfile.TemporaryDirectory() as folder:
            coach_display.touch_worker(touch, Path(folder), view, threading.Event())
            self.assertEqual(view["action"], "exit")
            self.assertEqual((Path(folder) / "pause.request").read_text(), "exit")

    def test_touch_worker_only_maps_visible_controls_by_current_native_page(self):
        for mode, point, expected in [
            ("active", (88, 425), "pause"),
            ("raw", (600, 26), "exit"),
            ("raw", (94, 438), None),
            ("settings", (600, 26), None),
            ("settings", (112, 12), None),
        ]:
            with self.subTest(mode=mode, point=point), tempfile.TemporaryDirectory() as folder:
                touch = Mock()
                touch.read.side_effect = [(0, 0, False), (point[0], point[1], True)]
                view = {"mode": mode, "action": None}
                coach_display.touch_worker(touch, Path(folder), view, threading.Event())
                self.assertEqual(view["action"], expected)
                self.assertEqual((Path(folder) / "pause.request").exists(), expected is not None)


def packet(number):
    raw = b"\xff\xd8" + bytes([number]) * 2000 + b"\xff\xd9"
    return {"type": "input.append", "input": {"video_frames": [base64.b64encode(raw).decode()]}}


def init():
    return {"type": "session.init", "payload": {"protocol_version": "5", "input_mode": "omni",
                                                "system": {"segments": [], "tools": []}}}


class Wire:
    def __init__(self, *msgs):
        self.msgs, self.out = msgs, []

    async def __aiter__(self):
        for msg in self.msgs:
            yield json.dumps(msg)

    async def send(self, wire):
        self.out.append(json.loads(wire))


class TransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.g = active()
        self.t = 10
        self.stream = bridge.Stream(self.g, self.folder, "fake", lambda: self.t)
        self.stream.created = True

    async def test_progress_has_only_the_five_original_fields(self):
        # Removing the video status also removes its per-frame progress rewrites.
        self.stream.show()
        state = json.loads((self.folder / "progress.json").read_text())
        self.assertEqual(len(state), 5)
        self.assertEqual(state[0], "1/2")
        self.assertEqual(state[-1], "inward")
        await self.stream.uplink(Wire(packet(1)), Wire())
        again = json.loads((self.folder / "progress.json").read_text())
        self.assertEqual(len(again), 5)

    async def test_declare_and_recover(self):
        payload = json.loads(bridge.initialize(init(), self.g))["payload"]
        self.assertEqual([v["function"]["name"] for v in payload["system"]["tools"]],
                         ["propose", "confirm", "recheck", "take_turn"])
        self.assertIn("恢复进度", payload["system"]["segments"][-1]["text"])
        voice = init()
        voice["payload"]["input_mode"] = "audio"
        self.assertEqual([v["function"]["name"] for v in json.loads(
            bridge.initialize(voice, self.g))["payload"]["system"]["tools"]],
            ["propose", "confirm", "recheck", "take_turn"])
        bad = init()
        bad["payload"]["input_mode"] = "text-only-unknown"
        with self.assertRaises(ValueError):
            bridge.initialize(bad, self.g)

    async def test_audio_mode_never_treats_missing_video_frames_as_failure(self):
        voice = bridge.Stream(self.g, self.folder, "fake", lambda: self.t, mode="audio")
        voice.created = True
        with patch.object(voice, "sample") as sample:
            await voice.uplink(Wire(packet(1)), Wire())
            sample.assert_not_called()
        self.assertNotIn(self.g.hint, ("视频不可用，暂停判断", "未取得相机画面"))
        # The existing omni/video path still asks the frame sampler.
        with patch.object(self.stream, "sample") as sample:
            await self.stream.uplink(Wire(packet(1)), Wire())
            sample.assert_called_once()

    async def test_plan_preview_then_new_reply_and_revision(self):
        from test_duplex import audio, voiced, event
        from guide import ASK_PLAN
        s = self.stream
        def call(cid, name, args):
            return json.loads(s.tool_result({"tool_call_id":cid,"name":name,"arguments":args}))["content"]
        preview = call("p","propose",plan())
        for label in ("放入长连接板","放好底板",ASK_PLAN):
            self.assertIn(label,preview)
        self.assertIsNone(self.g.frame(10,b"a"))
        call("too-soon","confirm",{"revision":2})
        self.assertFalse(self.g.active)
        await s.downlink(Wire(),Wire(audio,event("spoken.end",reason="turn_eos")))
        await s.uplink(Wire(voiced(0,0)),Wire())
        call("silence","confirm",{"revision":2})
        self.assertFalse(self.g.active)
        await s.uplink(Wire(voiced(1,30)),Wire())
        preview = call("change","propose",plan([RACK]))
        self.assertNotIn("放好底板",preview)
        self.assertIn(ASK_PLAN,preview)
        call("stale-reply","confirm",{"revision":3})
        self.assertFalse(self.g.active)
        await s.downlink(Wire(),Wire(audio,event("spoken.end",reason="turn_eos")))
        await s.uplink(Wire(voiced(1,30)),Wire())
        call("old","confirm",{"revision":2})
        self.assertFalse(self.g.active)
        call("latest","confirm",{"revision":3})
        self.assertTrue(self.g.active)
        self.assertEqual(self.g.index,0)

    async def test_interrupt_silence_and_recheck_tool(self):
        stale = self.g.frame(10, b"A")
        delta = {"type": "response.spoken.delta", "text": "unlogged"}
        end = {"type": "response.spoken.end", "reason": "listen"}
        tool = {"type": "response.tool_call.done", "tool_call_id": "one", "call": {"name": "recheck"}}
        upstream = Wire(delta, end, tool, tool)
        local = Wire()
        await self.stream.downlink(local, upstream)
        self.assertFalse(self.g.current(stale))
        self.assertEqual(self.g.index, 0)
        self.assertEqual(local.out, [delta, end])
        self.assertEqual(upstream.out[0], upstream.out[1])
        self.assertNotIn("unlogged", (self.folder / "progress.json").read_text())
        before = self.g.turn
        await self.stream.downlink(local, Wire(end))
        self.assertEqual(before, self.g.turn)

    async def test_frozen_video(self):
        self.stream.sample(packet(1))
        self.assertIsNotNone(self.stream.pending)
        self.t += 3
        self.stream.sample(packet(1))
        self.assertIsNone(self.stream.pending)
        self.stream.sample({"input": {}})
        self.assertIsNone(self.stream.pending)

    async def test_concurrent_speech_and_tool(self):
        tool = {"type":"response.tool_call.begin", "tool_call_id":"plan"}
        done = {"type":"response.tool_call.done", "tool_call_id":"plan",
                "call":{"name":"propose", "arguments":plan()}}
        speak = {"type":"response.spoken.delta","text":"请稍等"}
        stop = {"type":"response.spoken.end","reason":"listen"}
        await self.stream.downlink(Wire(), Wire(tool, speak, done))
        self.assertEqual(self.g.revision, 2)
        tool["tool_call_id"] = done["tool_call_id"] = "old"
        await self.stream.downlink(Wire(), Wire(tool, stop, done))
        self.assertEqual(self.g.revision, 2)

    async def test_analysis_event_and_disconnect(self):
        feed(self.g, 9, ok(direction="no"))
        self.stream.sample(packet(1))
        upstream = Wire()
        with patch.object(bridge, "verify", return_value=ok(direction="no")):
            watcher = asyncio.create_task(self.stream.watch(upstream))
            try:
                for _ in range(100):
                    if upstream.out:
                        break
                    await asyncio.sleep(.01)
                self.assertIn("连接孔", upstream.out[0]["content"])
                self.assertEqual(upstream.out[0]["type"], "input.standalone_event")
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
        self.stream.disconnect()
        self.assertFalse(self.g.session)
        self.assertIsNone(self.stream.pending)

    async def test_network_error_cannot_complete(self):
        feed(self.g, 9, ok())
        self.stream.sample(packet(1))
        with patch.object(bridge, "verify", side_effect=TimeoutError):
            task = asyncio.create_task(self.stream.watch(Wire()))
            try:
                for _ in range(100):
                    if self.stream.failures:
                        break
                    await asyncio.sleep(.01)
                self.assertEqual(self.stream.failures, 1)
                self.assertIsNone(self.g.prev)
                self.assertEqual(self.g.index, 0)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_rate_limit_keeps_progress_and_retries_after_cooldown(self):
        self.assertEqual(bridge.retry_after_seconds("7"), 7.0)
        self.assertEqual(bridge.retry_after_seconds(""), 0.0)
        self.assertEqual(bridge.retry_after_seconds("not-a-date"), 0.0)
        self.stream.review_interval = .02
        self.stream.sample(packet(1))
        before = (self.g.index, self.g.session, self.g.revision)
        with patch.object(bridge, "verify", side_effect=[bridge.VerificationBusy(.05), ok()]) as vision:
            task = asyncio.create_task(self.stream.watch(Wire()))
            try:
                for _ in range(100):
                    if self.stream.counts["http_status"] == 429:
                        break
                    await asyncio.sleep(.005)
                self.assertEqual(self.stream.counts["http_status"], 429)
                self.assertEqual(self.stream.counts["failed"], 1)
                self.assertEqual((self.g.index, self.g.session, self.g.revision), before)
                self.assertEqual(self.g.hint, "复核排队中，稍候自动重试")
                self.assertNotIn("不可用", self.g.hint)
                self.assertGreaterEqual(self.stream.review_next - asyncio.get_running_loop().time(), -.01)
                self.stream.sample(packet(2))
                for _ in range(100):
                    if self.stream.counts["reviewed"] == 1:
                        break
                    await asyncio.sleep(.005)
                self.assertEqual(self.stream.counts["reviewed"], 1)
                self.assertEqual(self.stream.busy_streak, 0)
                self.assertEqual(vision.call_count, 2)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
