"""Registration email delivery. Configuration lives outside the source tree."""
import json
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path


def normalize(value):
    if not isinstance(value, str):
        return None
    addr = value.strip().lower()
    if len(addr) > 254 or ".." in addr:
        return None
    if not re.fullmatch(r"[a-z0-9_+%-][a-z0-9._+%-]{0,63}@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:[.][a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", addr):
        return None
    return addr if not addr.split("@")[0].endswith(".") else None


def send_code(root, recipient, code):
    config = json.loads(Path(os.getenv("NLING_SMTP_CONFIG") or root / "smtp.json").read_text(encoding="utf8"))
    host, port = config["host"], int(config["port"])
    msg = EmailMessage()
    msg["From"] = config["sender"]
    msg["To"] = recipient
    msg["Subject"] = "恩零 N⁰ 注册验证码"
    msg.set_content(f"您的注册验证码为 {code}，5 分钟内有效。请勿向他人透露验证码。若非本人操作，请忽略此邮件。")
    context = ssl.create_default_context()
    if port == 465:
        smtp = smtplib.SMTP_SSL(host, port, timeout=12, context=context)
    else:
        smtp = smtplib.SMTP(host, port, timeout=12)
    with smtp:
        if port != 465:
            smtp.starttls(context=context)
        smtp.login(config.get("username") or config["sender"], config["password"])
        smtp.send_message(msg)
