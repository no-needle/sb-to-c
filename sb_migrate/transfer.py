"""Streaming upload to short-lived destinations issued by an authorized SDK."""
from dataclasses import dataclass, field
from http.client import HTTPSConnection
from ipaddress import ip_address
from urllib.parse import urlsplit


@dataclass(frozen=True)
class UploadTicket:
    url: str = field(repr=False)
    headers: dict = field(default_factory=dict, repr=False)


def put_file(ticket, path, allowed_hosts):
    if not isinstance(ticket, UploadTicket):
        raise ValueError("授权服务未提供有效上传许可")
    parts = urlsplit(ticket.url)
    if (parts.scheme != "https" or not parts.hostname or parts.hostname not in allowed_hosts
            or parts.username is not None or parts.password is not None or parts.fragment
            or parts.port not in (None, 443) or not parts.path.startswith("/")):
        raise ValueError("上传地址不在授权服务的允许范围内")
    headers = dict(ticket.headers)
    for key in headers:
        if key.lower() in {"host", "content-length", "transfer-encoding", "cookie",
                           "connection", "proxy-authorization"}:
            raise ValueError("上传许可包含不支持的请求头")
    headers["Content-Length"] = str(path.stat().st_size)
    conn = HTTPSConnection(parts.hostname, timeout=60)
    try:
        with path.open("rb") as body:
            conn.request("PUT", parts.path + ("?" + parts.query if parts.query else ""),
                         body=body, headers=headers)
        with conn.getresponse() as response:
            return response.status in (200, 201, 204)
    finally:
        conn.close()


def _public_host(hostname):
    """Reject obvious local and non-public destinations before opening a socket."""
    host = hostname.rstrip(".").lower()
    if not host or host == "localhost" or host.endswith((".local", ".internal")):
        return False
    try:
        address = ip_address(host)
    except ValueError:
        labels = host.split(".")
        return len(labels) >= 2 and all(labels)
    return address.is_global


def put_url(url, path, timeout=60):
    """PUT one file to an HTTPS URL issued by the official migration service.

    Unlike put_file, the host is not known in advance because the service returns
    a short-lived object-storage URL. Redirects are not followed and downloaded
    content is never read into memory.
    """
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or not _public_host(parts.hostname)
            or parts.username is not None or parts.password is not None or parts.fragment
            or parts.port not in (None, 443) or not parts.path.startswith("/")):
        raise ValueError("上传地址不受支持")
    headers = {"Content-Length": str(path.stat().st_size)}
    conn = HTTPSConnection(parts.hostname, timeout=timeout)
    try:
        with path.open("rb") as body:
            conn.request("PUT", parts.path + ("?" + parts.query if parts.query else ""),
                         body=body, headers=headers)
        with conn.getresponse() as response:
            return response.status in (200, 201, 204)
    finally:
        conn.close()
