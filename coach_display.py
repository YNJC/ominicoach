"""Read the Harness RGB888 display stream. The camera input never sees the overlay."""
import contextlib
import json
import os
from pathlib import Path
import struct
import sys
import threading
import time

FONT = "/maixapp/share/font/SourceHanSansCN-Regular.otf"
# Active-session chrome. Only the native red end key is replaced; microphone/mode/settings
# keep their own pixels, labels and touch targets.
CONTROL_AREA = (0, 370, 170, 110)
EXIT_BUTTON = (548, 8, 80, 36)
NATIVE_EXIT_BUTTON = (570, 8, 62, 36)
PAUSE_BUTTON = (14, 376, 144, 84)  # Same bounds as the native O5 end key.
# Native O5 settings and ended/idle pages are shown byte-for-byte as produced by O5.
# Only the red, actively-running main screen has a stable layout for our chrome.
MENU_BG = (34, 36, 44)
PAUSE_FILE = "pause.request"


def rounded_rect(img, x, y, w, h, r, color):
    """Solid rounded rectangle using only the basic draw_rect call."""
    r = max(0, min(r, w // 2, h // 2))
    if not r:
        img.draw_rect(x, y, w, h, color, thickness=-1)
        return
    if w - 2 * r > 0:
        img.draw_rect(x + r, y, w - 2 * r, h, color, thickness=-1)
    if h - 2 * r > 0:
        img.draw_rect(x, y + r, w, h - 2 * r, color, thickness=-1)
    for row in range(r):
        dy = r - row - .5
        inset = r - int(round((r * r - dy * dy) ** .5))
        if inset < r:
            img.draw_rect(x + inset, y + row, w - 2 * inset, 1, color, thickness=-1)
            img.draw_rect(x + inset, y + h - 1 - row, w - 2 * inset, 1, color, thickness=-1)


def hit(bounds, x, y):
    left, top, width, height = bounds
    return left <= x < left + width and top <= y < top + height


def native_settings(data):
    """Recognize the native O5 settings page from its own raw frame pixels."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) != 640 * 480 * 3:
        return False

    def rgb(x, y):
        pos = (y * 640 + x) * 3
        return data[pos], data[pos + 1], data[pos + 2]

    r, g, b = rgb(20, 10)
    return (rgb(0, 0) == MENU_BG and rgb(5, 51) == MENU_BG and rgb(5, 52) == (24, 24, 28)
            and max(r, g, b) - min(r, g, b) <= 18 and 90 <= r <= 235)


def native_session_active(data):
    """O5 paints the first native key red only while a session is running."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) != 640 * 480 * 3:
        return False
    pos = (380 * 640 + 20) * 3
    r, g, b = data[pos], data[pos + 1], data[pos + 2]
    return r >= 200 and g <= 130 and b <= 130 and r - g >= 80


def pause_hit(x, y):
    return hit(PAUSE_BUTTON, x, y)


def control_at(x, y):
    if hit(EXIT_BUTTON, x, y):
        return "exit"
    if pause_hit(x, y):
        return "pause"
    return None


def passthrough_action(x, y):
    """On native pages only the visible native top-right exit is intercepted.

    Without this, native O5 exits with code 0 and the supervisor mistakes it
    for our pause action, leaving the user on the paused page.
    """
    return "exit" if hit(EXIT_BUTTON, x, y) or hit(NATIVE_EXIT_BUTTON, x, y) else None


def request_control(folder, action):
    """Atomically tell the supervisor how to end the current capture."""
    folder = Path(folder)
    tmp = folder / (PAUSE_FILE + ".tmp")
    tmp.write_text("exit" if action == "exit" else str(time.monotonic()), encoding="ascii")
    tmp.replace(folder / PAUSE_FILE)


def _small_button(img, bounds, label, fill, ink, radius=12):
    x, y, w, h = bounds
    rounded_rect(img, x, y, w, h, radius, fill)
    img.draw_string(x + (w - 40) // 2, y + 8, label, ink, scale=.76)


def session_controls(img, color):
    """Active session: exit sits top-right, pause bottom-left; native keys stay untouched."""
    dark, mint = color(11, 28, 36), color(90, 235, 192)
    white, panel = color(240, 248, 247), color(35, 66, 76)
    img.draw_rect(*CONTROL_AREA, color(24, 24, 28), thickness=-1)
    _small_button(img, EXIT_BUTTON, "退出", panel, white)
    x, y, w, h = PAUSE_BUTTON
    img.draw_rect(x, y, w, h, mint, thickness=-1)
    left, top = x + (w - 78) // 2, y + (h - 24) // 2
    rounded_rect(img, left, top, 6, 24, 3, dark)
    rounded_rect(img, left + 12, top, 6, 24, 3, dark)
    img.draw_string(left + 30, top, "暂停", dark, scale=.92)


def diagram(img, symbol, color):
    def line(x, y, u, v):
        img.draw_line(x + 475, y + 58, u + 475, v + 58, color, thickness=3)

    def arrow(x, y, dx, dy):
        u, v = x + dx * 34, y + dy * 34
        line(x, y, u, v)
        for side in (-1, 1):
            line(u, v, u - 9 * dx + side * 8 * dy, v - 9 * dy + side * 8 * dx)

    if symbol in ("inward", "outward"):
        line(7, 3, 7, 43)
        line(123, 3, 123, 43)
        sign = 1 if symbol == "inward" else -1
        arrow(20 if sign == 1 else 54, 23, sign, 0)
        arrow(110 if sign == 1 else 76, 23, -sign, 0)
    elif symbol == "align":
        for y in (5, 28):
            img.draw_rect(515, 58 + y, 50, 14, color, thickness=2)
        line(65, 0, 65, 46)
    elif symbol != "none":
        dx, dy = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}[symbol]
        arrow(65 - dx * 17, 23 - dy * 17, dx, dy)


def paint(img, state, color):
    badge, title, hint, direction, symbol = state
    dark, mint = color(11, 28, 36), color(90, 235, 192)
    white, warm = color(240, 248, 247), color(255, 201, 118)
    # Own the whole header so the native top-right glyph is replaced by our exit control.
    img.draw_rect(0, 0, 640, 52, dark, thickness=-1)
    panel = color(29, 54, 63)
    rounded_rect(img, 14, 8, 88, 36, 9, mint)
    units = sum(1 if ord(ch) > 127 else .56 for ch in badge)
    scale = min(.81, 74 / (26 * max(1, units)))
    img.draw_string(58 - int(13 * units * scale), 26 - int(15 * scale), badge, dark, scale=scale)
    img.draw_string(118, 9, title[:14], white, scale=1.02)
    img.draw_rect(0, 52, 640, 60, panel, thickness=-1)
    img.draw_rect(16, 64, 4, 36, warm, thickness=-1)
    # Reserve the right-hand column for the direction diagram.
    limit = 22 if symbol != "none" else 28
    img.draw_string(30, 55, hint[:28], warm, scale=min(.76, .76 * limit / max(1, len(hint[:28]))))
    img.draw_string(30, 82, direction[:24], white, scale=.69)
    if symbol != "none":
        img.draw_rect(462, 62, 2, 40, color(58, 90, 98), thickness=-1)
        diagram(img, symbol, mint)
    session_controls(img, color)


def touch_worker(touch, folder, view, done):
    """Poll the slow touchscreen quickly, independently of the ~5 fps video stream.

    Fast taps can start and finish between two displayed frames. Polling only
    after screen.show() missed them while native O5 (polling much faster) saw
    them and exited code 0, which looked like an unresponsive exit button.
    """
    armed = False
    while not done.is_set():
        try:
            x, y, down = touch.read()
        except Exception:
            break
        if not down:
            armed = True
        elif armed:
            armed = False
            mode = view.get("mode", "raw")
            if mode == "active":
                action = control_at(x, y)
            elif mode == "raw":
                action = passthrough_action(x, y)
            else:
                action = None
            if action:
                # Publish the acknowledgement first. The video stream is slow;
                # give it time to put "exiting/pausing" on the glass BEFORE
                # asking the supervisor to tear the engine down.
                view["action"] = action
                done.wait(.6)
                if done.is_set():
                    return
                try:
                    request_control(folder, action)
                except OSError:
                    pass
                return
        done.wait(.012)


def main():
    from maix import app, display, image, touchscreen
    image.load_font("coach", FONT, size=26)
    image.set_default_font("coach")
    screen = display.Display(width=640, height=480)
    touch = None
    try:
        touch = touchscreen.TouchScreen()
    except Exception:
        pass
    src = sys.stdin.buffer
    state_path = Path(__file__).with_name("progress.json")
    last_read = -1
    deadline = float(os.environ.get("COACH_TRIAL_DEADLINE", "0"))
    state = ("准备", "操作指导", "等待连接", "", "none")
    view = {"mode": "raw", "action": None}
    done = threading.Event()
    worker = None
    if touch is not None:
        worker = threading.Thread(target=touch_worker,
                                  args=(touch, Path(__file__).resolve().parent, view, done), daemon=True)
        worker.start()
    try:
        while not app.need_exit():
            header = src.read(4)
            if len(header) != 4 or struct.unpack("<I", header)[0] != 640 * 480 * 3:
                break
            data = src.read(640 * 480 * 3)
            if len(data) != 640 * 480 * 3:
                break
            now = time.monotonic()
            if now - last_read > .12:
                last_read = now
                try:
                    state = json.loads(state_path.read_text(encoding="utf8"))
                except (OSError, ValueError):
                    pass
            menu_open = native_settings(data)
            overlay_active = native_session_active(data) and not menu_open
            view["mode"] = "active" if overlay_active else ("settings" if menu_open else "raw")
            img = image.from_bytes(640, 480, image.Format.FMT_RGB888, data, copy=True)
            if overlay_active:
                paint(img, state, image.Color.from_rgb)
                if deadline:
                    left = max(0, int(deadline - now))
                    img.draw_rect(532, 114, 104, 32, image.Color.from_rgb(11,28,36), thickness=-1)
                    ink = image.Color.from_rgb(90,235,192) if left > 60 else image.Color.from_rgb(255,174,96)
                    img.draw_string(540, 117, "%02d:%02d" % divmod(left, 60), ink, scale=.83)
            pending = view["action"]
            if pending:
                # Full-screen acknowledgement before native teardown (which can
                # take seconds). Never leave the last working screen frozen.
                img.draw_rect(0, 0, 640, 480, image.Color.from_rgb(11,28,36), thickness=-1)
                ink = image.Color.from_rgb(240,248,247) if pending == "exit" else image.Color.from_rgb(255,201,118)
                img.draw_string(244, 218, "正在退出..." if pending == "exit" else "正在暂停...", ink, scale=1.12)
            screen.show(img)
    finally:
        done.set()
        if worker is not None:
            worker.join(timeout=.3)
        if touch is not None:
            with contextlib.suppress(Exception):
                touch.close()
        screen.close()


if __name__ == "__main__":
    main()
