"""笔阵流水线的稳定领域错误类型。"""

from __future__ import annotations


class PipelineError(RuntimeError):
    code = "E_PIPELINE"

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(PipelineError):
    code = "E_VALIDATION"


class NotFoundError(PipelineError):
    code = "E_NOT_FOUND"


class ConflictError(PipelineError):
    code = "E_CONFLICT"


class AuthorizationError(PipelineError):
    code = "E_AUTHORIZATION"
