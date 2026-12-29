"""rakeDB exception hierarchy.

All rakeDB errors derive from :class:`RakeDBError`. Callers (CLI, web, library)
can catch the base class, while users get clear, actionable messages.
"""

from __future__ import annotations


class RakeDBError(Exception):
    """Base class for all rakeDB errors."""


class ConfigError(RakeDBError):
    """Configuration is missing, invalid, or inconsistent."""


class SourceError(RakeDBError):
    """A data source could not be located or read."""


class SourceNotFoundError(SourceError):
    """The requested local file/directory or remote object does not exist."""


class JsonParseError(SourceError):
    """A JSON/JSONL document or record could not be parsed."""


class EngineError(RakeDBError):
    """The DuckDB engine failed to execute a query."""


class ReadOnlyViolationError(EngineError):
    """A non-read-only statement was attempted in read-only mode."""


class QueryTimeoutError(EngineError):
    """A query exceeded the configured execution time limit."""


class QueryCancelledError(EngineError):
    """A query was cancelled (e.g. by the user or a shutdown)."""


class ExportError(RakeDBError):
    """An export to CSV/JSON/Parquet/Excel failed."""


class ConversionError(RakeDBError):
    """JSON/JSONL -> Parquet conversion failed."""


class SftpError(RakeDBError):
    """An SFTP operation failed."""


class SftpAuthenticationError(SftpError):
    """SFTP authentication failed (key/password). Credentials are never logged."""


class CacheError(RakeDBError):
    """The local cache operation failed."""


class CatalogError(RakeDBError):
    """The catalog operation failed."""
