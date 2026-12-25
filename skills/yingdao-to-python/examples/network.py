"""Standard-library replacements for explicit HTTP workflows and text webhooks."""
import base64
import hmac
import time
import json
import os
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def rest_request(url, method="GET", headers=None, body=None, timeout=30, *, commit=False):
    method = method.upper()
    if urlsplit(url).scheme not in {"https", "http"}:
        raise ValueError("HTTP URL required")
    if method not in {"GET", "HEAD"} and commit is not True:
        raise PermissionError("Write request requires commit=True")
    if isinstance(body, str):
        body = body.encode()
    with urlopen(Request(url, data=body, headers=headers or {}, method=method), timeout=timeout) as response:
        return response.status, dict(response.headers), response.read()


def download(url, dest, timeout=30):
    _, _, content = rest_request(url, timeout=timeout)
    with open(dest, "xb") as stream:
        return stream.write(content)


def notify_text(service, text, *, commit=False, error_channel=False):
    if service == "feishu":
        host = "open.feishu.cn"
        key = "FEISHU_ERROR_WEBHOOK" if error_channel else "FEISHU_WEBHOOK"
        payload = {"msg_type": "text", "content": {"text": text}}
    elif service == "wxwork":
        host, key = "qyapi.weixin.qq.com", "WXWORK_WEBHOOK"
        payload = {"msgtype": "text", "text": {"content": text}}
    else:
        raise ValueError("Unknown webhook")
    if commit is not True:
        return {"preview": True, "payload": payload}
    url = os.environ[key]
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != host:
        raise ValueError("Unexpected webhook host")
    secret = os.environ.get(key + "_SECRET")
    if service == "feishu" and secret:
        stamp = str(int(time.time()))
        digest = hmac.digest(f"{stamp}\n{secret}".encode(), b"", "sha256")
        payload.update(timestamp=stamp, sign=base64.b64encode(digest).decode())
    _, _, body = rest_request(url, "POST", {"Content-Type": "application/json"},
                              json.dumps(payload), commit=True)
    data = json.loads(body)
    if data.get("code" if service == "feishu" else "errcode") != 0:
        raise RuntimeError("Message rejected")
    return data
