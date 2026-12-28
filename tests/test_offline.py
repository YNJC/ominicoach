"""No hardware, credentials, or network needed."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import sys
import subprocess
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import main as coach


class OfflineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_exit_skips_pause_dialog(self):
        import coach_display
        marker = self.folder / coach.PAUSE_FILE
        for action in ("pause", "exit"):
            with self.subTest(action=action), patch.object(coach, "STOP", False), \
                    patch.object(coach.subprocess, "Popen") as spawn, patch.object(coach, "reap_session"):
                coach_display.request_control(self.folder, action)
                spawn.return_value.poll.side_effect = [0, 0, 0, 0] if action == "exit" else [None, 0, 0, 0]
                self.assertEqual(coach.supervise([], {}, self.folder, pause=marker), 0)
                self.assertEqual(coach.STOP, action == "exit")
                self.assertFalse(marker.exists())

    def test_action_written_as_shared_native_key_finishes_is_not_lost(self):
        # The native end key can finish first; the feeder marker arrives just after.
        import coach_display
        import threading
        marker = self.folder / coach.PAUSE_FILE
        spawn = Mock()
        spawn.poll.side_effect = [0, 0, 0, 0]
        timer = threading.Timer(.05, lambda: coach_display.request_control(self.folder, "exit"))
        timer.start()
        try:
            with patch.object(coach, "STOP", False), patch.object(coach.subprocess, "Popen", return_value=spawn), \
                    patch.object(coach, "reap_session"):
                self.assertEqual(coach.supervise([], {}, self.folder, pause=marker), 0)
                self.assertTrue(coach.STOP)
        finally:
            timer.join()
        self.assertFalse(marker.exists())

    def test_native_exit_without_marker_never_shows_pause_dialog(self):
        # Even if a very fast native-side quit wins the race, code 0 alone is
        # not our pause request; only the numeric marker authorizes pause.
        marker = self.folder / coach.PAUSE_FILE
        spawn = Mock()
        spawn.returncode = 0
        spawn.poll.side_effect = [0, 0, 0, 0]
        with patch.object(coach, "STOP", False), \
                patch.object(coach.subprocess, "Popen", return_value=spawn), \
                patch.object(coach, "reap_session"):
            self.assertEqual(coach.supervise([], {}, self.folder, pause=marker), 0)
            self.assertTrue(coach.STOP)

    def test_package_identity(self):
        metadata = (ROOT / "app.yaml").read_text(encoding="utf8")
        self.assertEqual(metadata.splitlines()[0], "id: ominicoach")
        self.assertIn("icon: icon.png", metadata)
        icon = (ROOT / "icon.png").read_bytes()
        self.assertEqual(icon[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual([int.from_bytes(icon[i:i+4], "big") for i in (16,20)], [110,110])
        self.assertNotIn("/maixapp/apps/first_lens", (ROOT/"main.py").read_text(encoding="utf8"))

    def test_busy_lock(self):
        with patch.object(coach,"BUSY", self.folder / "busy"):
            with coach.claim():
                with self.assertRaises(FileExistsError):
                    with coach.claim():
                        self.fail("acquired busy marker twice")
            self.assertFalse(coach.BUSY.exists())

    def test_exit_before_consent(self):
        with patch.object(coach,"BUSY",self.folder/"busy"), \
             patch.object(coach,"ENGINE",self.folder), \
             patch.object(coach,"prepare",return_value={}), \
             patch.object(coach,"private_config") as key, \
             patch.object(coach,"supervise",return_value=0) as start, \
             patch.object(coach.tempfile,"TemporaryDirectory",return_value=tempfile.TemporaryDirectory(dir=self.folder)), \
             patch.object(coach.os,"umask"), redirect_stdout(io.StringIO()):
            self.assertEqual(coach.launch(),0)
            key.assert_not_called()
            self.assertEqual(start.call_count,1)
            self.assertIn("--welcome",start.call_args.args[0])
            self.assertFalse(coach.BUSY.exists())

    def test_desktop_scope(self):
        for source in ("launcher.service","session.scope"):
            cmd=coach.engine_command(self.folder,self.folder/"session.json",source)
            self.assertEqual("--scope" in cmd,source=="launcher.service")
            self.assertIn("unshare",cmd)
            self.assertEqual(cmd[cmd.index("--mode")+1],"omni")
            self.assertNotIn("apiKey"," ".join(cmd))

    @unittest.skipUnless(os.name=="posix", "requires POSIX shell")
    def test_defer_only_child_launcher_request(self):
        env = dict(os.environ, HOME=str(self.folder))
        private = coach.engine_environment(self.folder, env)
        self.assertNotEqual(env["PATH"], private["PATH"])
        subprocess.run([str(self.folder/"systemctl"), "start", "launcher.service"],
                       env=private, check=True)
        self.assertTrue((self.folder/"home-deferred").is_file())

    def test_reap_session_signals_and_settles(self):
        phases = iter(([501, 502], []))
        with (
            patch.object(coach, "session_pids", side_effect=lambda session: next(phases, [])),
            patch.object(coach.os, "kill") as kill,
            patch.object(coach.time, "sleep") as sleep,
        ):
            coach.reap_session(77)
        self.assertEqual(
            [call.args for call in kill.call_args_list],
            [(501, coach.signal.SIGTERM), (502, coach.signal.SIGTERM)],
        )
        self.assertEqual(sleep.call_args_list[-1].args, (coach.SETTLE,))

    @unittest.skipUnless(os.name == "posix" and Path("/proc").is_dir(), "needs Linux /proc")
    def test_session_scan(self):
        self.assertIn(os.getpid(), coach.session_pids(os.getsid(0)))

    def test_private_report(self):
        msg="swref echo\n[打断] 让位收束\nsession.created\nprivate utterance\n"
        for n in ("session.log","engine.txt"):
            (self.folder/n).write_text(msg,encoding="utf8")
        metrics=coach.metrics(self.folder)
        self.assertEqual(metrics["interrupt"],1)
        self.assertEqual(metrics["created"],1)
        self.assertEqual(metrics["aec"],1)
        self.assertNotIn("utterance",json.dumps(metrics))

    def test_no_auth_failure_from_standalone_time_or_count(self):
        (self.folder/"session.log").write_text("401 ms\nunit 403\nHTTP/1.1 401\nstatus=403\n")
        self.assertEqual(coach.metrics(self.folder)["auth_error"],2)

    def test_aec_diagnostics_are_numeric_only(self):
        (self.folder/"session.log").write_text(
            "[aec] 未收敛 锁定=false 延迟=975ms 抑制=0.0dB far=3.0s\n"
            "[aec] 抑制 12.4dB 回声延迟 975ms\n"
            "private utterance\n", encoding="utf8")
        metrics = coach.metrics(self.folder)
        self.assertEqual(metrics["aec_locked"], 1)
        self.assertEqual(metrics["aec_unlocked"], 1)
        self.assertEqual(metrics["aec_erle_db"], 12.4)
        self.assertEqual(metrics["aec_delay_ms"], 975.0)
        self.assertNotIn("private", json.dumps(metrics))

    def test_speaker_profile_preserves_duplex_and_voice_fallback(self):
        cfg={"audio":{"echoMode":"swref_axfixed", "micDuckWhilePlaying":0},
             "foreground":{"voice":"original"}}
        coach.speaker_profile(cfg,self.folder)
        self.assertEqual(cfg["foreground"]["voice"],"original")
        for name in ("zh-female-calm.wav","zh-female-bright.wav","ref_minicpm_signature_fix.wav"):
            (self.folder/name).touch()
            coach.speaker_profile(cfg,self.folder)
            self.assertEqual(cfg["foreground"]["voice"],"builtin:"+name)
        audio=cfg["audio"]
        self.assertEqual(audio["echoMode"],"swref_axfixed")
        self.assertTrue(audio["echoCancel"])
        self.assertFalse(audio["micGateWhilePlaying"])
        self.assertGreater(audio["micDuckWhilePlaying"],0)
        self.assertFalse(audio["nearAgc"])
        self.assertEqual((audio["outputVolume"],audio["inputVolume"]),(26,85))
        self.assertEqual(audio["echoMaxDelayMs"],1600)

    def test_configuration(self):
        source=self.folder/"releases"/"test"
        out=self.folder/"out"
        source.mkdir(parents=True)
        out.mkdir()
        for name in ("o5-harness-rs","o5-hwref-capture","o5-axera-capture","feeder_camera.py","feeder_display.py"):
            (source/name).touch()
        (source/"assets").mkdir()
        cfg={k:{} for k in ["foregroundMemory","foreground","audio","video","network","device","asr","background","log"]}
        cfg["audio"]["echoMode"]="swref_axfixed"
        (source/"config.example.json").write_text(json.dumps(cfg))
        with patch.object(coach,"BASE",self.folder):
            try:
                c=coach.prepare(out,source)
            except OSError as exc:
                if getattr(exc,"winerror",None)!=1314:raise
                self.skipTest("Host does not permit directory symlinks. Run on Linux.")
        self.assertEqual(c["foreground"]["omniMode"],"video")
        self.assertEqual(c["foreground"]["protocolVersion"],"5")
        self.assertIn("model=minicpm-o5-realtime",c["foreground"]["endpoint"])
        self.assertFalse(c["foreground"]["apiKey"])
        self.assertFalse(c["foreground"]["tlsInsecureSkipVerify"])
        self.assertTrue(c["audio"]["echoCancel"])
        self.assertFalse(c["audio"]["micGateWhilePlaying"])
        self.assertEqual(c["tools"]["custom"],{})
        self.assertFalse(c["background"]["enabled"])


if __name__=="__main__":
    unittest.main()
