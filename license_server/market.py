"""官网会话与独立应用中心的服务端桥接。授权只绑定已核验的企业账户 ID。"""
# pathlib 从部署时挂载的只读下载目录定位固定发行包，不接受用户提供的路径。
from pathlib import Path
import hashlib
import json
import os
import re
from urllib.request import Request as RemoteRequest, HTTPRedirectHandler, build_opener
from fastapi import HTTPException, Request, Response
# FileResponse 以文件流响应较大的离线安装器，避免并发下载时每个请求再复制一份文件。
from fastapi.responses import FileResponse


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(path, key):
    base = os.getenv("NLING_MARKET_URL", "").rstrip("/")
    if not base.startswith("https://"):
        raise HTTPException(503, "应用中心尚未配置")
    req = RemoteRequest(base + "/api/plugins/market/" + path, headers={"X-Enterprise-Key": key})
    try:
        with build_opener(NoRedirect).open(req, timeout=15) as result:
            data = result.read(4194305)
            if len(data) > 4194304:
                raise HTTPException(502, "响应过大")
            return data
    except OSError as exc:
        raise HTTPException(502, "暂时无法获取授权应用") from exc


def operations(path, body=None):
    """内部网络只接受服务身份，浏览器不能提供目标地址或凭证。"""
    from urllib.error import HTTPError
    from urllib.request import ProxyHandler
    token = os.getenv("ENLING_OPS_TOKEN", "")
    if len(token) < 32:
        raise HTTPException(503, "运营服务未连接")
    req = RemoteRequest("http://operations:8193/" + path, data=body, headers={
        "X-Service-Token":token, "Content-Type":"application/octet-stream" if path=="publish" else "application/json"})
    try:
        with build_opener(ProxyHandler({}), NoRedirect).open(req, timeout=15) as result:
            data = result.read(4194305)
            if len(data)>4194304:
                raise HTTPException(502,"响应过大")
            return data if path.startswith("download?") else json.loads(data)
    except HTTPError as exc:
        if exc.code in (400,403,404,409,413):
            raise HTTPException(exc.code, json.loads(exc.read())["detail"]) from exc
        raise HTTPException(502,"运营服务暂不可用") from exc
    except OSError as exc:
        raise HTTPException(502,"无法连接运营服务") from exc


def manage(op, data, db):
    if op=="app_inventory":
        return operations("inventory")
    account = str(data.get("id",""))
    with db() as q:
        row=q("""SELECT c.active,c.expiry FROM profiles p JOIN cards c ON c.id=p.card
                 WHERE p.card=? AND p.kind='company'""",account).fetchone()
        if not row:
            raise HTTPException(400,"请选择企业用户")
        if data.get("days") != -1 and (not row["active"] or row["expiry"] and row["expiry"]<=__import__("time").time()):
            raise HTTPException(400,"企业账户已失效")
    return operations("grant",json.dumps(dict(account=account,plugin=data.get("plugin"),days=data.get("days"))).encode())


def mount(app, db, current, sessions):
    from urllib.parse import urlencode
    from starlette.concurrency import run_in_threadpool
    import time

    @app.post("/manage/publish")
    async def publish(request: Request):
        if sessions.get(request.headers.get("x-admin", ""),0)<=time.time():
            raise HTTPException(401,"请重新登录")
        data=bytearray()
        async for chunk in request.stream():
            if len(data)+len(chunk)>4194304:
                raise HTTPException(413,"安装包不能超过 4 MB")
            data.extend(chunk)
        return await run_in_threadpool(operations,"publish",bytes(data))

    def grant(request):
        with db() as q:
            user = current(request, q)
            if user["kind"] != "company":
                raise HTTPException(403, "仅限企业账号")
            key = json.loads(os.getenv("NLING_MARKET_ACCOUNTS") or "{}").get(user["id"])
        return user["id"], key if isinstance(key, str) and len(key) >= 32 else None

    def executor_file(request):
        # 执行器对已登录企业开放，业务插件仍由各自的下载接口再次核验授权。
        grant(request)
        # 显式配置优先。默认挂载目录只发布 ZIP 时保留原入口。
        configured = os.getenv("NLING_EXECUTOR_FILE")
        path = Path(configured or "/downloads/Enling-Setup.exe")
        if not configured and not path.is_file():
            path = path.with_name("enling-lite.zip")
        if not path.is_file():
            raise HTTPException(404, "轻量执行器暂未发布")
        return path

    def server_file(request):
        # 固定下载目标，避免把企业授权扩大到任意文件。签名状态仅在发行方确认后标记。
        grant(request)
        path = Path(os.getenv("NLING_SERVER_FILE") or "/downloads/Enling-Server-Setup.exe")
        if not path.is_file():
            raise HTTPException(404, "调度中心暂未发布")
        return path

    @app.get("/account/server/info")
    def server_info(request: Request, response: Response):
        return _release_info(server_file(request), response)

    @app.get("/account/server")
    def server_download(request: Request):
        return FileResponse(server_file(request), media_type="application/octet-stream",
                            filename="Enling-Server-Setup.exe", headers={"Cache-Control": "private, no-store"})

    @app.get("/account/executor/info")
    def executor_info(request: Request, response: Response):
        return _release_info(executor_file(request), response)

    def _release_info(path, response):
        response.headers["Cache-Control"] = "private, no-store"
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return {"size": path.stat().st_size, "sha256": digest.hexdigest(),
                "installer": path.suffix.lower() == ".exe"}

    @app.get("/account/executor")
    def executor_download(request: Request):
        path = executor_file(request)
        installer = path.suffix.lower() == ".exe"
        return FileResponse(path, media_type="application/octet-stream" if installer else "application/zip",
                            filename="Enling-Setup.exe" if installer else "enling-lite.zip",
                            headers={"Cache-Control": "private, no-store"})

    @app.get("/account/apps")
    def applications(request: Request):
        account,key = grant(request)
        if os.getenv("ENLING_OPS_TOKEN") and not key:
            return operations("catalog?"+urlencode({"account":account}))
        if not key:
            return []
        rows = json.loads(fetch("catalog", key))
        return [{k: row[k] for k in ("name","version","id","sha")} for row in rows]

    @app.get("/account/apps/{sha}")
    def package(request: Request, sha: str):
        account,key = grant(request)
        if not re.fullmatch("[a-f0-9]{64}", sha):
            raise HTTPException(403, "未授权")
        if key:
            data = fetch("download?sha=" + sha, key)
        elif os.getenv("ENLING_OPS_TOKEN"):
            data = operations("download?"+urlencode({"account":account,"sha":sha}))
        else:
            raise HTTPException(403, "未授权")
        if hashlib.sha256(data).hexdigest() != sha:
            raise HTTPException(502, "安装包校验失败")
        return Response(data, media_type="application/octet-stream", headers={
            "Content-Disposition": f'attachment; filename="{sha}.enplugin"',
            "Cache-Control": "private, no-store",
        })
