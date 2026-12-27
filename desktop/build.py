from pathlib import Path
import subprocess, sys, os
from urllib.parse import urlsplit

root = Path(__file__).resolve().parent.parent
os.chdir(root)
server = os.getenv("YD_SERVER", "http://127.0.0.1:8171")
if server != "http://127.0.0.1:8171" and (
    urlsplit(server).scheme != "https"
    or not urlsplit(server).hostname
    or urlsplit(server).path
):
    sys.exit("请使用 https://域名")
public = (
    Path(os.getenv("YD_PUBLIC") or Path.home() / ".yd-license/public")
    .read_text()
    .strip()
)
if len(bytes.fromhex(public)) != 32:
    raise ValueError()
out = Path("build/desktop")
out.mkdir(parents=True, exist_ok=True)
(out / "build_config.py").write_text(f"SERVER={server!r}\nPUBLIC={public!r}\n")
from sb_migrate.web import skill_zip
Path("dist").mkdir(exist_ok=True)
Path("dist/yingdao-to-python.zip").write_bytes(skill_zip())
args=[]
for name in [
    "sb_migrate/web.html",
    "desktop/license.html",
    "tools/sigfix/sigfix.dll",
    "tools/sigfix/sigfix.runtimeconfig.json",
]:
    args += [
        "--add-data",
        str(root / name)
        + ";"
        + ("." if name.startswith("desktop") else str(Path(name).parent)),
    ]
subprocess.run(
    [
        sys.executable,
        "-m",
        "PyInstaller",
        "-y",
        "--onefile",
        "--windowed",
        "--name",
        "影刀迁移助手",
        "--specpath",
        str(out.absolute()),
        "--paths",
        str(root),
        "--paths",
        str(out.absolute()),
        *args,
        "desktop/launcher.py",
    ],
    check=True,
)
