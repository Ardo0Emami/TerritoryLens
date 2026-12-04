"""Error envelope (doc 04 section 4): every non-2xx body is {"error": {...}} with a trace_id."""

import re
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

RID = re.compile(r"[A-Za-z0-9._-]{8,64}")
TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}")
MAX_BODY = 16 * 1024  # shortcut: Content-Length only; chunked bodies are not cut, add with uploads


class ErrorBody(BaseModel):
    code: str
    message: str
    trace_id: str
    details: dict[str, Any]


class ErrorEnvelope(BaseModel):
    error: ErrorBody


ERRORS: dict[int | str, dict[str, Any]] = {
    c: {"model": ErrorEnvelope} for c in (400, 401, 403, 404, 409, 410, 413, 422)
}


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.details, self.headers = details or {}, headers or {}


def not_found() -> ApiError:  # one body for absent and out-of-scope (doc 04 section 4)
    return ApiError(404, "not_found", "Not found.")


def response_headers(request: Request) -> dict[str, str]:
    s = request.state
    rid = getattr(s, "request_id", None) or str(uuid.uuid4())
    trace = getattr(s, "trace_id", None) or uuid.uuid4().hex
    return {
        "X-Request-ID": rid,
        "traceparent": f"00-{trace}-{uuid.uuid4().hex[:16]}-01",
        "Cache-Control": "private, no-store",
    }


def error_response(
    request: Request,
    status: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    trace = getattr(request.state, "trace_id", None) or uuid.uuid4().hex
    body = {
        "error": {"code": code, "message": message, "trace_id": trace, "details": details or {}}
    }
    return JSONResponse(body, status, {**response_headers(request), **(headers or {})})


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        rid = request.headers.get("x-request-id", "")
        m = TRACEPARENT.fullmatch(request.headers.get("traceparent", ""))
        request.state.request_id = rid if RID.fullmatch(rid) else str(uuid.uuid4())
        request.state.trace_id = m.group(1) if m else uuid.uuid4().hex
        cl = request.headers.get("content-length", "")
        if cl.isdigit() and int(cl) > MAX_BODY:
            return error_response(
                request, 413, "payload_too_large", "Body too large.", {"max_bytes": MAX_BODY}
            )
        resp = await call_next(request)
        resp.headers.update(response_headers(request))
        return resp

    @app.exception_handler(ApiError)
    async def _api(request: Request, e: ApiError) -> JSONResponse:
        return error_response(request, e.status, e.code, e.message, e.details, e.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, e: RequestValidationError) -> JSONResponse:
        fields = [{"loc": [str(p) for p in x["loc"]], "msg": x["msg"]} for x in e.errors()]
        return error_response(
            request, 422, "validation_error", "Invalid request.", {"fields": fields}
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, e: StarletteHTTPException) -> JSONResponse:
        if e.status_code == 404:
            return error_response(request, 404, "route_not_found", "No such route.")
        return error_response(request, e.status_code, "invalid_request", "Request not allowed.")

    @app.exception_handler(OperationalError)
    async def _db(request: Request, e: OperationalError) -> JSONResponse:
        return error_response(
            request, 503, "service_unavailable", "Try again shortly.", None, {"Retry-After": "5"}
        )

    @app.exception_handler(Exception)
    async def _any(request: Request, e: Exception) -> JSONResponse:
        return error_response(request, 500, "internal_error", "Internal error.")
