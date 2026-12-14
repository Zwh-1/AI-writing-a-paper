"""ASGI response adapter: preserve raw headers, downloads and streaming frames."""
import json
import logging

from starlette.responses import JSONResponse
from .contracts import failure, request_id, success
from ...http_io import run as run_io
from ...database_errors import is_busy, busy_detail

logger = logging.getLogger(__name__)


class ApiContractMiddleware:
    def __init__(self, app, registry):
        self.app, self.registry = app, registry

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        v2 = path == "/api/v2" or path.startswith("/api/v2/")
        if scope["type"] not in ("http", "websocket") or not v2:
            return await self.app(scope, receive, send)
        original_scope = scope
        scope = dict(scope)
        scope["state"] = dict(scope.get("state", {}))
        rid = request_id(scope.get("headers", []))
        scope["state"].update(request_id=rid, api_version="v2", public_path=path)
        binding, target = self.registry.resolve(path, scope.get("method", "WEBSOCKET"))
        scope["path"], scope["raw_path"] = target, target.encode("utf-8")
        if scope["type"] == "websocket":
            return await self.app(scope, receive, send)

        started = None
        chunks = []
        wrapped = False
        sent = False

        async def adapted_send(message):
            nonlocal started, wrapped, sent
            if message["type"] == "http.response.start":
                started = dict(message)
                headers = [(k, v) for k, v in message["headers"] if k.lower() not in (b"x-request-id", b"x-api-version")]
                headers += [(b"x-request-id", rid.encode("ascii")), (b"x-api-version", b"v2")]
                started["headers"] = headers
                ctype = next((v.lower() for k, v in headers if k.lower() == b"content-type"), b"")
                attachment = any(k.lower() == b"content-disposition" for k, _ in headers)
                wrapped = (b"application/json" in ctype or b"+json" in ctype) and not attachment and scope.get("method") != "HEAD" and message["status"] not in (204, 304)
                if not wrapped:
                    sent = True
                    await send(started)
                return
            if message["type"] != "http.response.body" or not wrapped:
                return await send(message)
            chunks.append(message.get("body", b""))
            if message.get("more_body", False):
                return
            raw = b"".join(chunks)
            try:
                raw = await run_io(_encode_contract, raw, started["status"], rid, self.registry, lane='serialization')
                headers = [(k, v) for k, v in started["headers"] if k.lower() not in (b"content-type", b"content-length", b"etag", b"content-md5")]
                headers += [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(raw)).encode())]
                started["headers"] = headers
            except (ValueError, UnicodeDecodeError):
                pass
            sent = True
            await send(started)
            await send({"type": "http.response.body", "body": raw})

        try:
            await self.app(scope, receive, adapted_send)
        except Exception as error:
            if sent:
                raise
            # Log traceback locally; never include passwords, source text or keys in the response.
            logger.exception("API request failed request_id=%s", rid)
            status = 503 if is_busy(error) else 500
            detail = busy_detail() if status == 503 else '本机服务处理失败，请凭请求编号查看日志'
            headers = {"X-Request-Id": rid, "X-API-Version": "v2"}
            if status == 503:
                headers['Retry-After'] = '2'
            response = JSONResponse(failure({"detail": detail,
                "outcome_unknown": scope.get("method") not in ("GET", "HEAD", "OPTIONS")},
                status, rid, self.registry.service), status_code=status, headers=headers)
            await response(original_scope, receive, send)


def _encode_contract(raw,status,rid,registry):
    data=json.loads(raw)
    payload=(failure(data,status,rid,registry.service) if status>=400
             else success(data,rid,registry.service,registry))
    return json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode('utf-8')
