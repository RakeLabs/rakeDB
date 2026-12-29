"""Source adapter base."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass
class RemoteFileInfo:
    path: str  # remote or local path
    name: str
    size: int
    mtime: float  # unix seconds; 0 if unknown
    is_dir: bool = False

    def to_safe_dict(self) -> dict:
        """No credentials. Safe for logs/catalog."""
        return {"path": self.path, "name": self.name, "size": self.size, "mtime": self.mtime, "is_dir": self.is_dir}


class SourceAdapter(ABC):
    """Read-only source of dump files."""

    @abstractmethod
    def list_files(self, path: str, *, recursive: bool = True, pattern: str | None = None,
                   date: str | None = None) -> list[RemoteFileInfo]:
        """List files under ``path``. ``date`` (YYYY-MM-DD) selects matching folders/names."""
        ...

    @abstractmethod
    def read_bytes(self, path: str, *, offset: int = 0, length: int | None = None) -> bytes:
        ...

    @abstractmethod
    def download(self, remote: str, local: Path, *, resume: bool = True) -> Path:
        """Download ``remote`` to ``local`` (read-only on source)."""
        ...
