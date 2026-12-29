"""Authenticated loopback access to one project's queue. No worker or model here."""

import asyncio
import os
import re
import secrets
import sqlite3

import uvicorn
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.routing import request_response

from .audit import Audit, AuditError
from .jobs import Jobs
from .privacy import require_safe
from .project import Project
from .provider import arguments

_HOST = "127.0.0.1"
_BODY_LIMIT = 256 * 1024
_PATH = re.compile(r"/v1/jobs(?:/([0-9a-f]{32})(/cancel)?)?")


def _error(status: int, code: str) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
    return JSONResponse({"error": code}, status_code=status, headers=headers)


def _public(job: dict) -> dict:
    return {key: job[key] for key in ("id", "status", "attempts")}


async def _submit(queue: Jobs, request: Request, body: bytearray) -> JSONResponse:
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "application/json":
        return _error(415, "json_required")
    keys = request.headers.getlist("idempotency-key")
    if len(keys) != 1 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", keys[0]):
        return _error(400, "invalid_request_key")
    try:
        payload = arguments(body.decode("utf-8"))
        question = payload.get("question")
        if (
            set(payload) != {"question"}
            or not isinstance(question, str)
            or not question.strip()
            or len(question) > 48000
            or "\0" in question
        ):
            raise ValueError
        question.encode("utf-8")
        # The process environment may have changed since the server bound its token.
        active_token = request.headers["authorization"].removeprefix("Bearer ")
        if active_token in question or active_token in keys[0]:
            raise ValueError
        require_safe([question, keys[0]])
    except (ValueError, RecursionError):
        return _error(400, "invalid_job")
    try:
        job_id = await asyncio.to_thread(queue.enqueue, question, request_id=keys[0])
    except ValueError:
        return _error(409, "request_key_conflict")
    return JSONResponse({"id": job_id}, status_code=202)


async def _dispatch(queue: Jobs, request: Request) -> JSONResponse:
    match = _PATH.fullmatch(request.scope["path"])
    if not match:
        return _error(404, "not_found")
    job_id, cancel = match.groups()
    allowed = ("POST",) if cancel else ("GET",) if job_id else ("GET", "POST")
    if request.method not in allowed:
        error = _error(405, "method_not_allowed")
        error.headers["Allow"] = ", ".join(allowed)
        return error
    if request.scope["query_string"] or "content-encoding" in request.headers:
        return _error(400, "invalid_request")
    submit = request.method == "POST" and not job_id
    body = bytearray()
    async with asyncio.timeout(10):
        async for part in request.stream():
            if part and not submit:
                return _error(400, "unexpected_body")
            if len(body) + len(part) > _BODY_LIMIT:
                return _error(413, "body_too_large")
            body.extend(part)
    if submit:
        return await _submit(queue, request, body)
    if not job_id:
        jobs = await asyncio.to_thread(queue.list)
        return JSONResponse({"jobs": [_public(job) for job in jobs]})
    try:
        if cancel:
            await asyncio.to_thread(queue.cancel, job_id)
        return JSONResponse(_public(await asyncio.to_thread(queue.get, job_id)))
    except ValueError:
        return _error(404, "not_found")


def serve_runtime(project: Project, port: int, *, audit: Audit | None = None) -> None:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Runtime 端口必须在 1 到 65535 之间")
    if project.sessions is None:
        raise ValueError("只读账本不能提供任务入队与取消接口")
    token = os.getenv("REPORELAY_RUNTIME_TOKEN", "")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", token) or token in (
        os.getenv("OPENAI_API_KEY"),
        os.getenv("REPORELAY_MCP_TOKEN"),
    ):
        raise ValueError("请单独设置 REPORELAY_RUNTIME_TOKEN，使用 32 字节随机值的十六进制表示")
    authorization = ("Bearer " + token).encode("ascii")
    host = _HOST if port == 80 else f"{_HOST}:{port}"
    queue = Jobs(project.db)

    async def endpoint(request: Request) -> JSONResponse:
        headers = request.headers
        values = headers.getlist("authorization")
        if headers.getlist("host") != [host]:
            response = _error(421, "invalid_host")
        elif "origin" in headers or any(
            h == "forwarded" or h.startswith("x-forwarded-") for h in headers
        ):
            response = _error(403, "origin_forbidden")
        elif len(values) != 1 or not secrets.compare_digest(
            values[0].encode("latin-1"), authorization
        ):
            response = _error(401, "unauthorized")
        else:
            name = "runtime_read"
            if request.method == "POST":
                name = (
                    "runtime_cancel"
                    if request.scope["path"].endswith("/cancel")
                    else "runtime_submit"
                )
            try:
                if audit:
                    audit.emit({"event": "effect_start", "name": name})
                response = await _dispatch(queue, request)
            except TimeoutError:
                response = _error(408, "request_timeout")
            except ClientDisconnect:
                response = _error(400, "disconnected")
            except (sqlite3.Error, OSError, AuditError):
                response = _error(503, "queue_unavailable")
            if audit:
                try:
                    audit.emit(
                        {"event": "effect_end", "name": name, "ok": response.status_code < 400}
                    )
                except AuditError:
                    response = _error(503, "queue_unavailable")
        response.headers["Cache-Control"] = "no-store"
        return response

    uvicorn.run(
        request_response(endpoint),
        host=_HOST,
        port=port,
        workers=1,
        lifespan="off",
        ws="none",
        proxy_headers=False,
        access_log=False,
        log_level="error",
    )
