class InfrastructureError(Exception):
    """Base exception for external infrastructure failures."""

    def __init__(
        self,
        message: str,
        status_code: int = 503,
        original_error: Exception | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.original_error = original_error

    def __str__(self) -> str:
        if self.original_error:
            return f"{self.message} (Root cause: {type(self.original_error).__name__})"
        return self.message


class DatabaseConnectionError(InfrastructureError):
    """Raised when Neon PostgreSQL pool or query execution fails."""

    def __init__(
        self,
        message: str = "Database connection or query execution failed.",
        original_error: Exception | None = None,
    ) -> None:
        super().__init__(
            message=message,
            status_code=503,
            original_error=original_error,
        )


class StorageVaultError(InfrastructureError):
    """Raised when Supabase Storage initialization or bucket access fails."""

    def __init__(
        self,
        message: str = "Storage bucket initialization or access failed.",
        original_error: Exception | None = None,
    ) -> None:
        super().__init__(
            message=message,
            status_code=502,
            original_error=original_error,
        )


class DuplicateDocumentError(InfrastructureError):
    """Raised when an identical file (SHA-256) already exists or is processing."""

    def __init__(
        self,
        message: str = "Duplicate document detected.",
        existing_record: dict | None = None,
    ) -> None:
        super().__init__(message=message, status_code=409)
        self.existing_record = existing_record


class InvalidDocumentError(InfrastructureError):
    """Raised when the uploaded file is empty, oversized, or has invalid content."""

    def __init__(self, message: str = "Invalid or unsupported document format.") -> None:
        super().__init__(message=message, status_code=400)


