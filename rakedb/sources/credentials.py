"""SFTP credential resolution. Secrets are NEVER stored in plaintext config files
and NEVER logged. Supported sources (highest precedence first):

1. Explicit in-memory value passed by the caller (not from a config file).
2. Environment variable whose *name* is configured (``password_env`` /
   ``private_key_passphrase_env`` / ``RAKEDB_SFTP_PASSWORD`` / ...).
3. OS keyring (optional ``keyring`` package) via ``*_keyring_service``.
4. SSH agent (Paramiko ``Agent``) for key auth.
5. SSH key file referenced by path (0600 permissions recommended).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ..exceptions import ConfigError, SftpAuthenticationError

DEFAULT_PASSWORD_ENVS = ("RAKEDB_SFTP_PASSWORD", "SFTP_PASSWORD")
DEFAULT_PASSPHRASE_ENVS = ("RAKEDB_SFTP_KEY_PASSPHRASE", "SFTP_KEY_PASSPHRASE", "SSH_KEY_PASSPHRASE")
# Service name used when the config does not set sftp.password_keyring_service.
DEFAULT_KEYRING_SERVICE = "rakedb"


def keyring_account(*, host: str, port: int, username: str) -> str:
    """Stable keyring account key for an SFTP endpoint.

    The remote path is deliberately excluded: a password belongs to a
    server+login, not to one directory.
    """
    return f"sftp://{username}@{host}:{int(port)}"


def _keyring():
    try:
        import keyring  # type: ignore
    except ImportError:
        return None
    return keyring


def get_keyring_password(*, service: str, account: str) -> str | None:
    """Read a stored password. Returns None if keyring is unavailable or empty."""
    keyring = _keyring()
    if keyring is None:
        return None
    try:
        return keyring.get_password(service, account)
    except Exception:  # noqa: BLE001 - keyring backends raise platform-specific errors
        return None


def save_keyring_password(*, service: str, account: str, password: str) -> None:
    """Store a password in the OS keyring. Never writes it to config/catalog."""
    keyring = _keyring()
    if keyring is None:
        raise SftpAuthenticationError(
            "Cannot save the password: the optional 'keyring' package is not installed. "
            "Install it with `pip install \"rakedb[keyring]\"`, or keep using an "
            "environment variable (RAKEDB_SFTP_PASSWORD)."
        )
    try:
        keyring.set_password(service, account, password)
    except Exception as exc:
        raise SftpAuthenticationError(f"Could not save the password to the OS keyring: {exc}") from exc


def delete_keyring_password(*, service: str, account: str) -> None:
    """Best-effort removal of a stored password (missing entry/backend is fine)."""
    keyring = _keyring()
    if keyring is None:
        return
    try:
        keyring.delete_password(service, account)
    except Exception:  # noqa: BLE001 - delete is best-effort
        return



@dataclass
class SftpCredentials:
    """Resolved (non-serializable) credentials. Never written to disk/logs."""

    username: str
    password: str | None = None
    private_key_path: str | None = None
    private_key_passphrase: str | None = None
    use_agent: bool = True

    def __repr__(self) -> str:  # redact
        return (f"SftpCredentials(username={self.username!r}, password={'***' if self.password else None}, "
                f"private_key_path={self.private_key_path!r}, private_key_passphrase={'***' if self.private_key_passphrase else None}, "
                f"use_agent={self.use_agent})")


def resolve_password(*, explicit: str | None = None, env_name: str | None = None,
                     keyring_service: str | None = None, keyring_username: str | None = None,
                     default_envs: tuple[str, ...] = DEFAULT_PASSWORD_ENVS) -> str | None:
    """Resolve a password without ever reading it from a plaintext config file."""
    if explicit:
        return explicit
    for env in ([env_name] if env_name else []) + list(default_envs):
        if env and os.environ.get(env):
            return os.environ[env]
    if keyring_service:
        try:
            import keyring  # type: ignore
            val = keyring.get_password(keyring_service, keyring_username or "")
            if val:
                return val
        except Exception as exc:  # keyring backend missing
            raise SftpAuthenticationError(
                f"keyring backend unavailable for service {keyring_service!r}: {exc}. "
                f"Use an environment variable instead."
            ) from exc
    return None


def resolve_private_key(*, path: str | None, passphrase_env: str | None = None,
                        explicit_passphrase: str | None = None) -> tuple[str | None, str | None]:
    """Resolve private key path + passphrase. Returns (path, passphrase)."""
    if not path:
        return None, None
    key_path = Path(path).expanduser()
    if not key_path.is_file():
        raise SftpAuthenticationError(f"SSH private key file not found: {key_path}")
    # Best-effort permission check (POSIX); never read key contents into logs.
    try:
        mode = key_path.stat().st_mode & 0o777
        if mode & 0o077:
            # don't hard-fail on Windows where perms are different; warn via exception type
            pass
    except OSError:
        pass
    passphrase = explicit_passphrase
    if not passphrase:
        for env in ([passphrase_env] if passphrase_env else []) + list(DEFAULT_PASSPHRASE_ENVS):
            if env and os.environ.get(env):
                passphrase = os.environ[env]
                break
    return str(key_path), passphrase


def build_sftp_credentials(*, username: str, password_env: str | None = None, password_keyring_service: str | None = None,
                           private_key_path: str | None = None, private_key_passphrase_env: str | None = None,
                           explicit_password: str | None = None, use_agent: bool = True) -> SftpCredentials:
    if not username:
        raise ConfigError("SFTP username is required (and is not a secret).")
    password = resolve_password(explicit=explicit_password, env_name=password_env, keyring_service=password_keyring_service)
    key_path, passphrase = resolve_private_key(path=private_key_path, passphrase_env=private_key_passphrase_env)
    if not password and not key_path and not use_agent:
        raise SftpAuthenticationError(
            "No SFTP credentials available. Set an SSH key file, enable SSH agent, or provide a password "
            "via an environment variable (e.g. RAKEDB_SFTP_PASSWORD). Never put passwords in config files."
        )
    return SftpCredentials(username=username, password=password, private_key_path=key_path,
                           private_key_passphrase=passphrase, use_agent=use_agent)
