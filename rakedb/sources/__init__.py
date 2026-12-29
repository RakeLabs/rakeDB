"""Local filesystem + SFTP source adapters + local cache manager."""

from __future__ import annotations

from .base import RemoteFileInfo, SourceAdapter
from .cache import CacheManager
from .credentials import SftpCredentials, build_sftp_credentials, resolve_password, resolve_private_key
from .http import HttpSource, http_auth_headers, is_file_url
from .local import LocalSource
from .remote import (
                     RemoteFileStream,
                     RemoteSelection,
                     SftpLocation,
                     build_sftp_uri,
                     list_remote_files,
                     local_target,
                     parse_sftp_location,
                     resolve_remote_source,
)
from .resolve import is_uri, resolve_http_source, resolve_source_uri
from .sftp import SftpSource, parse_sftp_uri
from .staging import StagedSelection, choose_pull_mode, stage_remote_source

__all__ = [
                     "CacheManager",
                     "HttpSource",
                     "LocalSource",
                     "RemoteFileInfo",
                     "RemoteFileStream",
                     "RemoteSelection",
                     "SftpCredentials",
                     "SftpLocation",
                     "SftpSource",
                     "SourceAdapter",
                     "StagedSelection",
                     "build_sftp_credentials",
                     "build_sftp_uri",
                     "choose_pull_mode",
                     "http_auth_headers",
                     "is_file_url",
                     "is_uri",
                     "list_remote_files",
                     "local_target",
                     "parse_sftp_location",
                     "parse_sftp_uri",
                     "resolve_http_source",
                     "resolve_password",
                     "resolve_private_key",
                     "resolve_remote_source",
                     "resolve_source_uri",
                     "stage_remote_source",
]
