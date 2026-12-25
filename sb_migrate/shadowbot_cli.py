"""Use the installed ShadowBot CLI. No passwords are read or passed as arguments."""
import json
from pathlib import Path
import subprocess

CLI = Path(r"C:\Program Files\ShadowBot\shadowbot.shell-cli.exe")


def _run(*args, timeout=8):
    if not CLI.is_file():
        raise ValueError("未找到影刀客户端命令行工具")
    try:
        proc = subprocess.run([str(CLI), *args], cwd=CLI.parent,
                              stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
        result = json.loads(proc.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise ValueError("未能读取影刀客户端状态，请检查客户端后重试") from None
    if not isinstance(result, dict) or proc.returncode or result.get("ok") is not True:
        raise ValueError("影刀未确认操作，请检查当前登录状态或客户端提示")
    data = result.get("data")
    return data if isinstance(data, dict) else {}


def remembered():
    data = _run("auth", "account", "list")
    return sorted({row["name"] for row in data.get("items", [])
                   if isinstance(row, dict) and row.get("hasSavedPassword") is True
                   and isinstance(row.get("name"), str) and row["name"]})


def current_matches(user):
    data = _run("auth", "current", "--timeout", "4s", timeout=18)
    # Require an explicit account identifier. Never match by nickname or a log message.
    account = data.get("username") or data.get("userName") or data.get("userAccount")
    if not isinstance(account, str) or not account:
        raise ValueError("客户端没有返回可核对的登录账号，无法确认身份")
    if account != user:
        raise ValueError("当前影刀账号与接收人不一致，未执行迁移")
    return {"verified": True, "user": user}


def login_remembered(user):
    if user not in remembered():
        raise ValueError("影刀客户端未记住此账号，请在官方客户端登录后再验证")
    _run("auth", "login", "--username", user, "--login-timeout", "60s", timeout=80)
    return current_matches(user)
