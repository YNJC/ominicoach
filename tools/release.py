"""Build a standard Maix application ZIP and a separate source ZIP."""
from pathlib import Path
import hashlib
import os
import shutil
import sys
import tempfile
import zipfile

import yaml
from maixtool.app_release import pack

ROOT = Path(__file__).resolve().parents[1]
APP = ("app.yaml","icon.png","main.py","guide.py","bridge.py","coach_display.py","duplex.py","noise.py")
SOURCE = APP + ("README.md","trial-1.2.1.md","trial-1.2.3.md","trial-1.2.4.md","trial-1.2.8.md","trial-1.2.15.md","resources/icon.svg","tools/release.py","tools/trial.py","tools/maixpy-home.patch",
                "tests/test_offline.py","tests/test_guide.py","tests/test_loopback.py","tests/test_duplex.py",
                "tests/test_noise.py","tools/test_speech.ps1")


def check(path, files):
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        assert sorted(z.namelist()) == sorted("ominicoach/"+name for name in files)
        for name in files:
            raw=z.read("ominicoach/"+name)
            assert raw==(ROOT/name).read_bytes()
            if b"sk-" + b"live-" in raw or b"-----BEGIN " + b"PRIVATE KEY" in raw:
                raise ValueError("Unexpected credential pattern")
            if name.endswith(".py"):
                compile(raw,name,"exec")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def release():
    if not __debug__:
        raise RuntimeError("Run without -O to enable validation")
    meta=yaml.safe_load((ROOT/"app.yaml").read_text(encoding="utf8"))
    assert meta["id"]=="ominicoach" and meta["icon"]=="icon.png"
    assert sorted(meta["files"])==sorted(APP)
    assert all((ROOT/f).is_file() and not (ROOT/f).is_symlink() for f in SOURCE)
    dest=ROOT/"dist"
    dest.mkdir(exist_ok=True)
    label="ominicoach_v"+meta["version"]
    original=Path.cwd()
    with tempfile.TemporaryDirectory() as folder:
        stage=Path(folder).resolve()
        for name in APP:
            shutil.copyfile(ROOT/name,stage/name)
        try:
            app=Path(pack(str(stage)))
        finally:
            os.chdir(original)
        source=stage/(label+"_source.zip")
        with zipfile.ZipFile(source,"w",compression=zipfile.ZIP_DEFLATED) as z:
            for name in SOURCE:
                z.write(ROOT/name,"ominicoach/"+name)
        lines=[]
        for path, items in ((app,APP),(source,SOURCE)):
            digest=check(path,items)
            target=dest/path.name
            if target.is_symlink():raise ValueError("Unexpected symlink")
            shutil.copyfile(path,target)
            assert check(target,items)==digest
            lines.append(f"{digest}  {path.name}\n")
            print(path.name,target.stat().st_size,"bytes",digest)
        previous = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                    for p in sorted(dest.glob("ominicoach_v*.zip"))
                    if not p.name.startswith(label + ".") and not p.name.startswith(label + "_")]
        (dest/"SHA256SUMS.txt").write_text("".join(previous + lines),encoding="ascii")


if __name__=="__main__":
    release()
