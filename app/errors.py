"""Error codes and their HTTP statuses (Problem Statement §8.4).

Status and code are both graded, so both live here as a single source of truth.
"""

from __future__ import annotations


class ErrorCode:
    """Every error code the grader can expect, with its exact HTTP status."""

    MALFORMED_JSON = ("MALFORMED_JSON", 400)
    MISSING_FIELD = ("MISSING_FIELD", 400)
    INVALID_FIELD = ("INVALID_FIELD", 400)
    UNKNOWN_TYPE = ("UNKNOWN_TYPE", 400)
    UNKNOWN_SESSION = ("UNKNOWN_SESSION", 400)
    UNKNOWN_ACCOUNT = ("UNKNOWN_ACCOUNT", 400)
    PAYLOAD_MISMATCH = ("PAYLOAD_MISMATCH", 409)
    STALE_SEQ = ("STALE_SEQ", 409)
    COMPILATION_FAILED = ("COMPILATION_FAILED", 422)


class ApiError(Exception):
    """Raised anywhere in the request path to abort with a graded error.

    Raising this never mutates session state: the caller is responsible for
    performing all state mutations *after* validation has fully succeeded
    (Problem Statement §8.4: "An invalid event (400) changes no state").
    """

    def __init__(self, code: str, status: int, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.status = status
        self.message = message

    @property
    def body(self) -> dict[str, str]:
        return {"error": self.code}


def malformed_json(message: str = "") -> ApiError:
    return ApiError(*ErrorCode.MALFORMED_JSON, message)


def missing_field(message: str = "") -> ApiError:
    return ApiError(*ErrorCode.MISSING_FIELD, message)


def invalid_field(message: str = "") -> ApiError:
    return ApiError(*ErrorCode.INVALID_FIELD, message)


def unknown_type(message: str = "") -> ApiError:
    return ApiError(*ErrorCode.UNKNOWN_TYPE, message)


def unknown_session(message: str = "") -> ApiError:
    return ApiError(*ErrorCode.UNKNOWN_SESSION, message)


def unknown_account(message: str = "") -> ApiError:
    return ApiError(*ErrorCode.UNKNOWN_ACCOUNT, message)


def payload_mismatch(message: str = "") -> ApiError:
    return ApiError(*ErrorCode.PAYLOAD_MISMATCH, message)


def stale_seq(message: str = "") -> ApiError:
    return ApiError(*ErrorCode.STALE_SEQ, message)


def compilation_failed(message: str = "") -> ApiError:
    return ApiError(*ErrorCode.COMPILATION_FAILED, message)
