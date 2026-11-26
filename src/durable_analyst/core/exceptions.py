"""Application exceptions, mapped to HTTP once in ``api/errors.py``."""


class AppError(Exception):
    """Base class; subclasses set ``status_code``."""

    status_code = 500

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class SqlGuardError(AppError):
    """Statement rejected by the SQL guard (design from mcp-postgres-server ADR-003)."""

    status_code = 400


class SandboxError(AppError):
    """Sandbox could not run the code at all (daemon down, image missing)."""

    status_code = 502


class BudgetExceededError(AppError):
    """Step budget exhausted before a final answer."""

    status_code = 422


class NotFoundError(AppError):
    """Unknown thread or artifact."""

    status_code = 404


class ApprovalRequiredError(AppError):
    """Run is not in the state the operation needs (e.g. approve on a non-waiting run)."""

    status_code = 409
