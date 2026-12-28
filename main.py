#!/usr/bin/env python3
"""ominicoach: a private, per-session front end for the PineaCAM O5 runtime."""
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from guide import INSTALL

BASE = Path("/maixapp/modelbest")
ENGINE = BASE / "current/apps/map_omni_cam2"
BUSY = BASE / "run/busy"
CREDENTIAL = Path("/etc/ominicoach/map.key")
MODEL = "minicpm-o5-realtime"
ENDPOINT = "wss://api.modelbest.cn/v1/realtime?model=" + MODEL
FONT = "/maixapp/share/font/SourceHanSansCN-Regular.otf"
PROMPT = INSTALL
STOP = False
SETTLE = .6  # seconds the video-output driver needs after its last owner exits
PAUSE_FILE = "pause.request"


def request_stop(*_):
    global STOP
    STOP = True


def event(tag, **facts):
    # Only fixed diagnostic labels and counts. Never forward native log lines.
    print("COACH " + json.dumps({"event": tag, **facts}, separators=(",", ":")), flush=True)


def welcome(error=False, paused=False, example_only=False, duplex_only=False):
    from maix import app, display, image, touchscreen
    image.load_font("coach", FONT, size=28)
    image.set_default_font("coach")
    screen = touch = None
    try:
        screen = display.Display()
        touch = touchscreen.TouchScreen()
        c = image.Color.from_rgb
        dark, white, mint = c(11, 28, 36), c(240, 248, 247), c(90, 235, 192)
        muted, panel = c(164, 192, 198), c(29, 54, 63)
        canvas = image.Image(640, 480, image.Format.FMT_RGB888, bg=dark)
        art_offset = 0
        def rect(x, y, w, h, color):
            canvas.draw_rect(x, y + art_offset, w, h, color, thickness=-1)
        def text(x, y, label, color=white, scale=1):
            canvas.draw_string(x, y, label, color, scale=scale)
        def center(y, label, color=white, scale=1):
            text(max(0, int((640-image.string_size(label,scale=scale).width())/2)), y, label, color, scale)
        from coach_display import rounded_rect

        amber = c(255, 199, 109)
        def box(x, y, w, h, fill=panel, radius=16):
            rounded_rect(canvas, x, y + art_offset, w, h, radius, fill)

        def line(x, y, u, v, ink=mint, width=3):
            canvas.draw_line(x, y + art_offset, u, v + art_offset, ink, thickness=width)

        def button(x, y, w, h, label, primary=False):
            box(x, y, w, h, mint if primary else panel)
            ink = dark if primary else white
            mid = y + h // 2
            scale = .94 if primary else .8
            # The wide start button centers its CJK label and arrow as one group.
            if w == 584:
                group = int(image.string_size(label, scale=scale).width()) + 48
                left = x + (w - group) // 2
                end = left + group
            else:
                left, end = x + 22, x + w - 26
            text(left, mid - (14 if primary else 12), label, ink, scale)
            if primary:
                line(end - 24, mid, end, mid, ink)
            line(end - 8, mid - 8, end, mid, ink)
            line(end - 8, mid + 8, end, mid, ink)

        # Exploded view of two plates and the fasteners that join them.
        def assembly():
            for y, face, edge in ((166, c(47, 108, 111), panel), (120, mint, c(31, 161, 139))):
                rect(440, y, 152, 10, edge)
                for offset, ink in ((10, edge), (0, face)):
                    for dy in range(-24, 25):
                        half = 76 - 3 * abs(dy)
                        rect(516 - half, y + dy + offset, 2 * half, 1, ink)
                for x in (477, 555):
                    box(x - 9, y - 4, 18, 8, dark, 4)
            for x in (477, 555):
                for y in (109, 143, 153):
                    rect(x - 1, y, 3, 5, white)
                box(x - 5, 85, 10, 18, amber, 5)
                box(x - 13, 78, 26, 12, amber, 6)
                rect(x - 6, 82, 12, 3, dark)

        box(28, 19, 34, 34, mint, 11)
        line(37, 36, 43, 42, dark, 3)
        line(43, 42, 54, 30, dark, 3)
        text(73, 23, "OmniCoach", white, .78)
        box(516, 14, 96, 44, panel, 14)
        text(544, 24, "退出", white, .72)
        rect(28, 71, 584, 1, panel)
        if error:
            center(160, "暂时无法启动对话", amber, 1.15)
            center(224, "请检查设备配置和网络后重试", muted, .82)
        else:
            demo = example_only and not duplex_only and not paused
            trial = (example_only or duplex_only) and not paused
            # The single-row action screens have more space for the illustration.
            art_offset = 26 if trial or paused else 6
            for x in range(420, 612, 22):
                for y in range(86, 220, 22):
                    rect(x, y, 2, 2, c(39, 70, 79))
            if paused:
                box(454, 100, 120, 110, panel, 32)
                for x in (491, 522):
                    box(x, 131, 15, 48, amber, 7)
                title, first, second = "已暂停采集", "摄像头和麦克风已暂停", "继续时将建立新的实时会话"
            elif demo:
                title, first, second = "纸飞机折叠", "准备一张 A4 纸，短边朝上", "每步折好后松手，等镜头核对"
            elif duplex_only:
                title, first, second = "双工对话", "边听边说，随时接话", "想追问、补充或换个话题，直接开口"
                # Two voices, with the reply overlapping the first speech bubble.
                box(426, 84, 116, 78, mint, 25)
                for row in range(17):
                    rect(444, 161 + row, 22 - row, 1, mint)
                for i, height in enumerate((12, 26, 42, 21, 33, 16)):
                    box(448 + i * 12, 116 - height // 2, 7, height, dark, 3)
                box(489, 134, 127, 74, dark, 26)
                box(494, 139, 117, 64, c(35, 82, 93), 21)
                for row in range(15):
                    rect(570 + row, 202 + row, 22 - row, 1, c(35, 82, 93))
                for i, height in enumerate((12, 22, 14, 36, 26, 12)):
                    box(519 + i * 12, 171 - height // 2, 7, height, amber, 3)
            else:
                title, first, second = "安装助手", "告诉我你想安装什么", "对准零件和说明书，逐步核对"
            if demo:
                # Three paper facets share a nose at the upper right.
                def facet(a, b, ink):
                    for i in range(201):
                        x = a[0] + round((b[0] - a[0]) * i / 200)
                        y = a[1] + round((b[1] - a[1]) * i / 200)
                        line(600, 88, x, y, ink, 2)
                facet((423, 143), (484, 157), white)
                facet((484, 157), (493, 207), c(34, 151, 141))
                facet((493, 207), (518, 177), c(25, 105, 109))
                facet((493, 166), (567, 206), mint)
                for x, y in ((414, 204), (433, 193), (452, 182)):
                    line(x, y, x + 9, y - 5, amber, 3)
            elif not paused and not duplex_only:
                assembly()
            top = 90 + art_offset
            art_offset = 0
            text(28, top, title, white, 1.52)
            text(29, top + 59, first, mint, .86)
            text(29, top + 95, second, muted, .72)

            if demo:
                quote = "我陪你把一张纸折成翅膀，剩下的路，交给风。"
            elif paused:
                quote = "让双手歇一歇，给灵感留点空白。等你回来，我陪你接着拼。"
            elif trial:
                quote = "不必等我说完，灵感来了，就让它插句话。"
            else:
                quote = "我陪你把零件一件件拼好，让图纸上的线条，慢慢站起来。"
            y = 292 if paused else 281 if trial else 237
            box(28, y, 584, 56, c(18, 43, 52), 14)
            for x in (47, 59):
                box(x, y + 22, 8, 9, amber, 3)
                line(x + 1, y + 24, x + 6, y + 17, amber, 3)
            scale = .68
            width = image.string_size(quote, scale=scale).width()
            if width > 510:
                scale *= 510 / width
            text(81, y + 17, quote, c(204, 228, 228), scale)
            if trial:
                button(28, 364, 584, 82, "开始五步折叠" if demo else "开始对话", True)
            else:
                if not paused:
                    button(28, 314, 282, 58, "纸飞机折叠")
                    button(330, 314, 282, 58, "双工对话")
                button(28, 386, 352, 74, "继续会话" if paused else "安装指导", True)
                button(396, 386, 216, 74, "结束退出" if paused else "自由对话")
        screen.show(canvas)
        armed = False
        start = time.monotonic()
        deadline = float(os.environ.get("COACH_TRIAL_DEADLINE", "0"))
        displayed = None
        while not app.need_exit() and not STOP:
            if deadline:
                remaining = max(0, int(deadline - time.monotonic()))
                if remaining != displayed:
                    displayed = remaining
                    rect(284,18,216,50,dark)
                    text(295,29,"试跑剩余 %02d:%02d" % divmod(remaining, 60),
                         mint if remaining > 60 else c(255,174,96), .72)
                    screen.show(canvas)
            x,y,down = touch.read()
            if not down:
                armed = True
            elif armed:
                armed = False
                if x >= 500 and y <= 82:
                    return 0
                if not error and not paused and (example_only or duplex_only):
                    if 28 <= x < 612 and 364 <= y < 446:
                        return 13 if duplex_only else 12
                    continue
                if not error and not paused and 314 <= y < 372:
                    if 28 <= x < 310:
                        return 12
                    if 330 <= x < 612:
                        return 13
                if not error and 386 <= y < 460:
                    if 28 <= x < 380:
                        return 11
                    if 396 <= x < 612:
                        return 0 if paused else 10
            if error and time.monotonic()-start > 7:
                return 1
            time.sleep(.03)
        return 0
    finally:
        for obj in (touch, screen):
            if obj is not None:
                with contextlib.suppress(Exception):
                    obj.close()


@contextlib.contextmanager
def claim():
    BUSY.parent.mkdir(exist_ok=True)
    with BUSY.open("x") as fp:
        fp.write(str(os.getpid()))
        marker = os.fstat(fp.fileno())
    try:
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            if os.path.samestat(marker, BUSY.lstat()) and BUSY.read_text().strip()==str(os.getpid()):
                BUSY.unlink()


def private_config():
    parent = CREDENTIAL.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid or parent.st_mode & 0o077:
        raise PermissionError()
    with os.fdopen(os.open(CREDENTIAL, os.O_RDONLY | os.O_NOFOLLOW),"rb") as fp:
        info = os.fstat(fp.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o077 or not 1 <= info.st_size <= 4096:
            raise PermissionError()
        key = fp.read().strip().decode("ascii")
    if not key or any(not 33 <= ord(ch) <= 126 for ch in key):
        raise ValueError()
    return key


def speaker_profile(cfg, assets):
    # The signature voice is an on-device asset. Never bundle or replace it.
    for name in ("ref_minicpm_signature_fix.wav", "zh-female-bright.wav", "zh-female-calm.wav"):
        if any(p.is_file() for p in assets.rglob(name)):
            cfg["foreground"]["voice"] = "builtin:" + name
            break
    # Application settings only. Do not write ALSA controls, suppress the
    # microphone, or alter a Bluetooth route or the vendor AEC implementation.
    cfg["audio"].update(echoCancel=True, outputVolume=26, inputVolume=85,
                        nearAgc=False, micGateWhilePlaying=False, micDuckWhilePlaying=1.0,
                        echoMaxDelayMs=1600)


def prepare(folder, source):
    if not source.is_relative_to((BASE/"releases").resolve()):
        raise ValueError("Unexpected release directory")
    for filename in ("o5-harness-rs", "o5-axera-capture", "o5-hwref-capture",
                     "feeder_camera.py", "feeder_display.py"):
        dest = folder/filename
        shutil.copyfile(source/filename, dest)
        dest.chmod(0o700)
    (folder/"assets").symlink_to(source/"assets", target_is_directory=True)
    cfg = json.loads((source/"config.example.json").read_text())
    cfg["foreground"].update(endpoint=ENDPOINT, protocolVersion="5", mode="omni",
                             omniMode="video", queueGate=True, autoStartSession=True,
                             taskPrompt=PROMPT, tlsInsecureSkipVerify=False,
                             apiKey="")
    speaker_profile(cfg, source/"assets")
    cfg["foregroundMemory"].update(enabled=False, prewarm=False, database=str(folder/"memory.db"))
    cfg["video"].update(enabled=True, width=512, height=384, fps=15, jpegQuality=60)
    cfg["audio"].update(micDebugDump=False,
                        echoDebugDump=False, echoTrace=False, micDumpPath=str(folder/"unused.pcm"))
    if cfg["audio"]["echoMode"] in ("", "off", "none"):
        raise ValueError("AEC unavailable")
    cfg["network"].update(mode="wifi", publicNetwork=False)
    cfg["device"].update(label="ominicoach",cameraFeederPath=str(folder/"feeder_camera.py"),
                         displayFeederPath=str(folder/"feeder_display.py"))
    cfg["asr"].update(enabled=False,apiKey="")
    cfg["background"].update(enabled=False,apiKey="")
    cfg["tools"]={"custom":{}}
    cfg["log"].update(file=str(folder/"session.log"),level="info")
    return cfg


def session_pids(session):
    """Live PIDs left in the session of one supervised command (Linux /proc)."""
    found = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return found
    for name in names:
        if not name.isdigit():
            continue
        try:
            stat = Path("/proc", name, "stat").read_bytes()
            fields = stat.rsplit(b")", 1)[1].split()
            if fields[0] != b"Z" and int(fields[3]) == session:
                found.append(int(name))
        except (OSError, ValueError, IndexError):
            continue
    return found


def reap_session(session):
    # The native engine's camera/display feeders and audio capture helpers are
    # grandchildren. Some have their own process group, so killpg alone can
    # leave them holding VO/audio after the engine has exited. Stop everything
    # in the child's session, then let the VO driver release before the
    # launcher opens its display again.
    remaining = session_pids(session)
    if remaining:
        for pid in remaining:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 1.5
        while remaining and time.monotonic() < deadline:
            time.sleep(.05)
            remaining = session_pids(session)
        for pid in remaining:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 1.5
        while session_pids(session) and time.monotonic() < deadline:
            time.sleep(.05)
    time.sleep(SETTLE)


def supervise(cmd, env, cwd, report=None, pause=None):
    # start_new_session gives the command (and all of its children) a private
    # session. Kill the whole session instead of only its process group: the
    # audio capture helper starts its own group.
    paused = False
    with report.open("wb") if report else open(os.devnull, "wb") as out:
        child = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                 stdout=out, stderr=out, start_new_session=True)
        try:
            while child.poll() is None and not STOP:
                if pause is not None and pause.exists():
                    break
                time.sleep(.15)
        finally:
            if child.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGTERM)
                try:
                    child.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    pass
            if child.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                try:
                    child.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    pass
            finished = child.poll() is not None
            # The shared native end key can finish before the feeder's next
            # touch poll writes its action. Give that marker a short moment
            # before reaping the session; normal pauses already have it.
            if finished and pause is not None:
                deadline = time.monotonic() + .4
                while not pause.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
            if finished:
                reap_session(child.pid)
            # Read the action after the display feeder has stopped.
            if pause is not None and pause.exists():
                if pause.read_text(encoding="ascii") == "exit":
                    request_stop()
                else:
                    paused = True
                with contextlib.suppress(OSError):
                    pause.unlink()
            elif child.returncode == 0:
                # Only our numeric pause marker means pause. A native quit with
                # no marker is a real exit, never a reason to show the pause page.
                request_stop()
        # Both controls share the native end key. Honor the selected action.
        return 0 if paused or STOP else child.returncode


def metrics(folder):
    # Only counters are returned. Raw session files are deleted with the private tmpfs folder.
    patterns = {
        "created":r"session\.created",
        "interrupt":r"\[打断\]|让位收束|on_interrupted",
        "native_interrupt":r"\[打断\]|让位收束|on_interrupted",
        "playback_cleared":r"播放缓冲已清空|合块作废",
        "turns":r"\[口播回合\]|response\.spoken\.done",
        "camera":r"摄像头|camera|video_frames",
        "aec":r"\bAEC\b|swref|axfixed|回声消除",
        "speech":r"aplay|播放线程|口播|PCM",
        "vision_off":r"继续纯语音|摄像头启动失败|摄像头.*没出帧",
        "auth_error":r"(?:HTTP(?:/\d(?:\.\d)?)?|status(?:_code)?)\s*[:= ]\s*40[13]\b|Unauthorized|未绑定",
        "resource_error":r"Device or resource busy|Open display failed",
        "connection_error":r"握手失败|连接失败|session_failed|queue_full|worker_busy",
        "panic":r"panicked at|Traceback \(most recent call last\)",
    }
    # The native logger mirrors session.log to stderr. Count each line once.
    raw = ""
    primary = "session.log" if (folder/"session.log").is_file() else "engine.txt"
    for name in (primary, "welcome.txt"):
        if (folder/name).is_file():
            with (folder/name).open("rb") as f:
                raw += f.read(2_000_000).decode("utf8",errors="replace")
    counts = {label:sum(bool(re.search(rx,line,re.I)) for line in raw.splitlines())
              for label,rx in patterns.items()}
    # Last native AEC reading: fixed-format numeric diagnostics only. The
    # native logger prints these every ~10 s while an echo canceller is on.
    aec_raw = raw
    matched = re.findall(r"\[aec\][^\n]*?抑制\s*([\d.]+)\s*dB[^\n]*?回声延迟\s*([\d.]+)\s*ms", aec_raw)
    loose = re.findall(r"\[aec\][^\n]*?未收敛[^\n]*?锁定=(true|false)[^\n]*?"
                       r"延迟=([\d.]+)\s*ms[^\n]*?抑制=([\d.]+)\s*dB", aec_raw)
    if not matched and not loose and primary != "engine.txt" and (folder/"engine.txt").is_file():
        with (folder/"engine.txt").open("rb") as f:
            aec_raw = f.read(2_000_000).decode("utf8", errors="replace")
        matched = re.findall(r"\[aec\][^\n]*?抑制\s*([\d.]+)\s*dB[^\n]*?回声延迟\s*([\d.]+)\s*ms", aec_raw)
        loose = re.findall(r"\[aec\][^\n]*?未收敛[^\n]*?锁定=(true|false)[^\n]*?"
                           r"延迟=([\d.]+)\s*ms[^\n]*?抑制=([\d.]+)\s*dB", aec_raw)
    counts["aec_locked"] = len(matched)
    counts["aec_unlocked"] = len(loose)
    if matched:
        counts["aec_erle_db"] = float(matched[-1][0])
        counts["aec_delay_ms"] = float(matched[-1][1])
    elif loose:
        counts["aec_erle_db"] = float(loose[-1][2])
        counts["aec_delay_ms"] = float(loose[-1][1])
    return counts


def engine_command(folder, config, cgroup):
    # The native launcher has special behavior inside launcher.service. When
    # started from the desktop, keep it in a transient scope of its own.
    prefix = (["systemd-run","--quiet","--scope","--collect","--"]
              if "launcher.service" in cgroup else [])
    return prefix + ["unshare","--mount","--propagation","private","--","sh","-ec",
                     'mount --bind /etc /etc; mount -o remount,bind,ro /etc; exec "$@"',
                     "ominicoach",str(folder/"o5-harness-rs"),"--config",str(config),
                     "--mode","omni","--log-file",str(folder/"session.log")]


def engine_environment(folder, env):
    """The parent launcher or MaixPy mode exit owns the desktop, even on pause."""
    # The vendor UI starts launcher.service unconditionally on exit. Defer
    # just this specific request in the child. Never edit a system executable.
    shim = folder / "systemctl"
    shim.write_text(
        '#!/bin/sh\n'
        'if [ "$#" = 2 ] && [ "$1" = start ] && [ "$2" = launcher.service ]; then\n'
        '  : > "$HOME/home-deferred"\n'
        '  exit 0\n'
        'fi\n'
        'exec /usr/bin/systemctl "$@"\n', encoding="ascii")
    shim.chmod(0o700)
    return dict(env, PATH=str(folder) + os.pathsep + env.get("PATH", os.defpath))


def launch():
    os.umask(0o077)
    # The MaixPy trial runs from /tmp. The packaged app uses its own title screen.
    script=str(Path(__file__).resolve())
    with claim(), tempfile.TemporaryDirectory(prefix="ominicoach-",dir="/run") as path:
        folder=Path(path)
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HOME=path, TMPDIR=path,
                 O5_HARNESS_CONFIG=str(folder/"session.json"))
        duration = env.get("MAIXPY_SKILL_TIMEOUT_SEC", "")
        if duration.isdigit() and 0 < int(duration) <= 86400:
            env["COACH_TRIAL_DEADLINE"] = str(time.monotonic() + int(duration))
        try:
            cfg=prepare(folder, ENGINE.resolve(strict=True))
            dialog=[sys.executable,"-B",script,"--welcome"]
            if "--example-only" in sys.argv:
                dialog.append("--example-only")
            if "--duplex-only" in sys.argv:
                dialog.append("--duplex-only")
            event("waiting_for_tap")
            selected=supervise(dialog,env,path,folder/"welcome.txt")
            if selected==0 or STOP:
                event("cancelled")
                return 0
            if selected not in (10, 11, 12, 13):
                event("screen_error",code=selected)
                return 2
            event("start", video=True, duplex=True, aec=cfg["audio"]["echoMode"])
            key=private_config()
            engine_env=engine_environment(folder,env)

            def run_engine(endpoint, token, prompt):
                cfg["foreground"].update(endpoint=endpoint, apiKey=token, taskPrompt=prompt)
                config=folder/"session.json"
                try:
                    with config.open("x",encoding="utf8") as f:
                        json.dump(cfg,f,ensure_ascii=False)
                    if STOP:
                        return 0
                    command=engine_command(folder,config,Path("/proc/self/cgroup").read_text())
                    return supervise(command,engine_env,path,folder/"engine.txt",pause=folder/PAUSE_FILE)
                finally:
                    config.unlink(missing_ok=True)
                    cfg["foreground"]["apiKey"]=""

            if selected==10:
                import asyncio
                from bridge import guided_session
                from guide import Guide
                guide=Guide()
                guide.free=True
                rc=asyncio.run(guided_session(guide,folder,key,ENDPOINT,run_engine,PROMPT,cfg["audio"]))
            else:
                import asyncio
                from bridge import guided_session
                from guide import Guide, tabletop_example
                guide=Guide()
                guide.duplex=selected==13
                if guide.duplex:
                    event("duplex_selected")
                if selected==12:
                    guide.invoke("propose",tabletop_example())
                    guide.invoke("confirm",{"revision":guide.revision})
                    guide.example=True
                    event("example_selected")
                shutil.copyfile(Path(script).with_name("coach_display.py"),folder/"feeder_display.py")
                while True:
                    rc=asyncio.run(guided_session(guide,folder,key,ENDPOINT,run_engine,audio_config=cfg["audio"]))
                    if STOP or rc != 0:
                        break
                    event("paused",completed=len(guide.completed))
                    if supervise(dialog+["paused"],env,path,folder/"welcome.txt")!=11 or STOP:
                        break
            event("engine_exit",code=rc,stopped=STOP,home_deferred=(folder/"home-deferred").exists())
            good=(rc==0 or STOP)
            if not good:
                supervise(dialog+["error"],env,path)
            return 0 if good else 3
        finally:
            event("stats",**metrics(folder))
            # MaixPy trial runner leaves the last development-mode framebuffer
            # on the glass after Python exits. Its parent is not restored until
            # the helper's separate `mode exit` command. Restore the vendor
            # desktop ourselves, but only inside that explicitly marked trial;
            # an installed app keeps its normal launcher-owned exit behavior.
            if os.environ.get("MAIXPY_SKILL_RUN_DIR") and hasattr(os, "geteuid") and os.geteuid() == 0:
                try:
                    subprocess.run(["systemctl","start","launcher.service"],
                                   stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                   timeout=8,check=False)
                except (OSError,subprocess.SubprocessError):
                    pass


def main():
    signal.signal(signal.SIGINT,request_stop)
    signal.signal(signal.SIGTERM,request_stop)
    if "--welcome" in sys.argv:
        return welcome("error" in sys.argv, "paused" in sys.argv, "--example-only" in sys.argv,
                       "--duplex-only" in sys.argv)
    try:
        return launch()
    except Exception as exc:
        event("startup_error",kind=type(exc).__name__)
        return 1

if __name__=="__main__":
    sys.exit(main())
