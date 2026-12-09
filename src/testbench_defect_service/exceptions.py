from __future__ import annotations

try:  # noqa: SIM105
    from jira import JIRAError  # type: ignore[import-not-found]
except ImportError:
    pass
from pydantic import ValidationError
from sanic import Forbidden, NotFound, SanicException, ServerError, Unauthorized, response
from sanic.errorpages import exception_response
from sanic.handlers import ErrorHandler
from sanic.request import Request
from sanic.response.types import HTTPResponse

from testbench_defect_service.log import logger
from testbench_defect_service.models.defects import Protocol
from testbench_defect_service.utils.validation import format_validation_error_details


class SyncHookError(SanicException):
    """A pre- or post-sync hook failed, so the sync must not carry on as if it had run.

    TestBench's connector turns any non-2xx answer to `sync/before` into an exception and
    skips the sync; a 200 with errors in the protocol would let it sync against a defect
    file the hook never checked out or refreshed.
    """

    status_code = 424

    def __init__(self, message: str, protocol: Protocol) -> None:
        super().__init__(message)
        self.protocol = protocol


class AppErrorHandler(ErrorHandler):
    """Routes all error logging through the application logger.

    - Debug mode: logs full traceback via the app logger.
    - Production mode: logs only error message via the app logger.
    - Errors with quiet=True are never logged.
    - JSON responses never include exception frames or extra debug data.
    """

    @staticmethod
    def log(request: Request, exception: Exception) -> None:  # type: ignore[override]
        quiet = getattr(exception, "quiet", False)
        noisy = getattr(request.app.config, "NOISY_EXCEPTIONS", False)
        if quiet and not noisy:
            return
        message = f"{type(exception).__name__}: {exception}"
        extra = {
            "method": request.method,
            "path": request.path,
            "status": getattr(exception, "status_code", 500),
        }
        if request.app.debug:
            logger.error(message, exc_info=exception, extra=extra)
        else:
            logger.error(message, extra=extra)

    def default(self, request: Request, exception: Exception) -> HTTPResponse:
        self.log(request, exception)
        fallback = request.app.config.FALLBACK_ERROR_FORMAT
        return exception_response(
            request,
            exception,
            debug=False,
            base=self.base,
            fallback=fallback,
        )


async def handle_jira_error(request: Request, exception: JIRAError):
    status_code = getattr(exception, "status_code", None)
    error_text = getattr(exception, "text", None) or str(exception)
    sanic_exc: SanicException
    if status_code == Unauthorized.status_code:
        sanic_exc = Unauthorized(
            "Invalid Jira credentials (401). Check your authentication configuration."
        )
    elif status_code == Forbidden.status_code:
        sanic_exc = Forbidden(
            "Access denied by Jira (403). The configured credentials lack sufficient permissions."
        )
    elif status_code == NotFound.status_code:
        sanic_exc = NotFound("Jira resource not found (404).")
    else:
        error_message = f"Jira service error ({status_code})"
        if error_text:
            error_message = f"{error_message}: {error_text}"
        sanic_exc = ServerError(error_message)
    sanic_exc.__cause__ = exception
    sanic_exc.__suppress_context__ = True
    return request.app.error_handler.default(request, sanic_exc)


async def handle_validation_error(request: Request, exception: ValidationError):
    errors = format_validation_error_details(exception)
    return response.json(
        {
            "description": "Bad Request",
            "status": 400,
            "message": "Validation error",
            "errors": errors,
        },
        status=400,
    )


async def handle_sync_hook_error(request: Request, exception: SyncHookError):
    request.app.error_handler.log(request, exception)
    return response.json(
        {
            "description": "Failed Dependency",
            "status": SyncHookError.status_code,
            "message": str(exception),
            "protocol": exception.protocol.model_dump(mode="json"),
        },
        status=SyncHookError.status_code,
    )
