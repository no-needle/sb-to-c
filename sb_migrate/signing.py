"""Regenerate a signed copy with the locally installed ShadowBot runtime.

The official runtime exposes PackageHelper.TestPackageSigstore and
WritePackageSigstore.  A small managed helper calls those methods through
reflection on a temporary copy.  No signing key is extracted or forged here.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

from .errors import PublicError

HELPER_DIR = Path(__file__).resolve().parent.parent / "tools" / "sigfix"
HELPER = HELPER_DIR / "sigfix.dll"
RUNTIME_CONFIG = HELPER_DIR / "sigfix.runtimeconfig.json"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _version_key(path):
    match = re.search(r"shadowbot-(\d+(?:\.\d+)*)", path.name, re.I)
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def runtime_dirs():
    """Return installed ShadowBot version directories, newest first."""
    candidates = []
    for name in ("SB_MIGRATE_SHADOWBOT_RUNTIME", "SHADOWBOT_ROOT_X64"):
        value = os.environ.get(name, "").strip()
        if value:
            candidates.append(Path(value))
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(variable, "").strip()
        if not base:
            continue
        root = Path(base) / "ShadowBot"
        if not root.is_dir():
            continue
        candidates.append(root)
        try:
            candidates.extend(child for child in root.iterdir() if child.is_dir())
        except OSError:
            pass
    found = {}
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if (resolved / "ShadowBot.Runtime.dll").is_file():
            found[resolved] = None
    return sorted(found, key=lambda item: (_version_key(item), str(item)), reverse=True)


def host_candidates(runtime):
    """Yield .NET hosts that can run the managed helper and WindowsDesktop."""
    candidates = [
        runtime.parent / "dotnet.win-x64" / "dotnet.exe",
        runtime.parent / "dotnet" / "dotnet.exe",
        runtime / "dotnet.exe",
    ]
    program_files = os.environ.get("ProgramFiles", "").strip()
    if program_files:
        candidates.append(Path(program_files) / "dotnet" / "dotnet.exe")
    found = shutil.which("dotnet")
    if found:
        candidates.append(Path(found))
    seen = set()
    for candidate in candidates:
        key = str(candidate).casefold()
        if key not in seen and candidate.is_file():
            seen.add(key)
            yield candidate


def available():
    if not HELPER.is_file() or not RUNTIME_CONFIG.is_file():
        return False
    return any(any(host_candidates(runtime)) for runtime in runtime_dirs())


def _run(host, runtime, mode, app_root, timeout=120):
    return subprocess.run(
        [str(host), str(HELPER), str(runtime), mode, str(app_root)],
        cwd=str(app_root), stdin=subprocess.DEVNULL, capture_output=True,
        timeout=timeout, creationflags=CREATE_NO_WINDOW)


def _invoke(mode, app_root):
    app_root = Path(app_root).resolve()
    robot = app_root / "xbot_robot"
    if not (robot / "package.json").is_file() or not (robot / "package.sigstore").is_file():
        raise PublicError("待签名的副本缺少 package.json 或 package.sigstore")
    if not HELPER.is_file() or not RUNTIME_CONFIG.is_file():
        raise PublicError("本地签名工具不可用，请确认项目中的 tools/sigfix 文件完整")
    runtimes = runtime_dirs()
    if not runtimes:
        raise PublicError("未找到影刀官方运行时，无法生成有效的签名副本")
    errors = []
    for runtime in runtimes:
        for host in host_candidates(runtime):
            try:
                completed = _run(host, runtime, mode, app_root)
            except (OSError, subprocess.TimeoutExpired) as exc:
                errors.append(type(exc).__name__)
                continue
            if completed.returncode == 0:
                return True
            errors.append(str(completed.returncode))
    raise PublicError("本地签名失败，请确认影刀客户端运行时可用后重试")


def regenerate_sigstore(app_root):
    return _invoke("sign", app_root)


def check_sigstore(app_root):
    return _invoke("check", app_root)
