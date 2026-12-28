"""Make a single, source-only MaixPy Skill script. No board connection."""
from pathlib import Path
import argparse

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("main.py", "guide.py", "bridge.py", "coach_display.py", "duplex.py", "noise.py")

BOOT = """
import os
from pathlib import Path
import runpy
import sys
import tempfile
os.umask(0o077)
with tempfile.TemporaryDirectory(prefix="coach-trial-",dir="/run") as tmp:
    for name, src in modules.items():
        target = Path(tmp) / name
        target.write_text(src, encoding="utf8")
    sys.path.insert(0,tmp)
    runpy.run_path(str(Path(tmp) / "main.py"),run_name="__main__")
"""


def bundle(example=False, duplex=False):
    src = {name: (ROOT / name).read_text(encoding="utf8") for name in MODULES}
    for name, code in src.items():
        compile(code, name, "exec")
    mode = "duplex" if duplex else "example" if example else "coach"
    out = ROOT / "dist" / (mode + "_trial.py")
    out.parent.mkdir(exist_ok=True)
    text = "modules = " + repr(src) + "\n" + BOOT
    if example or duplex:
        text = text.replace("import sys\nimport tempfile", f"import sys\nsys.argv.append('--{mode}-only')\nimport tempfile")
    compile(text, str(out), "exec")
    if out.is_symlink() or "sk-" + "live-" in text or "-----BEGIN " + "PRIVATE KEY" in text:
        raise ValueError()
    out.write_text(text, encoding="utf8")
    print(out.name, out.stat().st_size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--example", action="store_true")
    group.add_argument("--duplex", action="store_true")
    bundle(**vars(parser.parse_args()))
