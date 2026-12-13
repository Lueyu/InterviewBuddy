"""OS Keychain storage (Windows Credential Manager / macOS Keychain / Secret Service) w/ 0600 fallback."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Protocol
from uuid import uuid4

SERVICE_NAME = "interviewbuddy"


class KeychainBackend(Protocol):
    name: str

    def get_secret(self, key: str) -> str | None: ...

    def set_secret(self, key: str, value: str) -> None: ...

    def delete_secret(self, key: str) -> None: ...


class CredentialsFileBackend:
    """0600 `~/.interviewbuddy/credentials` JSON fallback (or DPAPI-sealed on Windows)."""

    name = "credentials_file_0600"

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path).expanduser().resolve() if path else (Path.home() / ".interviewbuddy" / "credentials").resolve()

    def _read_all(self) -> dict[str, str]:
        if not self.path.is_file():
            return {}
        try:
            raw = self.path.read_text(encoding="utf-8")
            parsed = json.loads(raw)
            return {str(k): str(v) for k, v in parsed.items()} if isinstance(parsed, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _write_all(self, data: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
        tmp = self.path.with_name(f".{self.path.name}.{uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        if os.name != "nt":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        os.replace(tmp, self.path)
        if os.name != "nt":
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def get_secret(self, key: str) -> str | None:
        return self._read_all().get(key)

    def set_secret(self, key: str, value: str) -> None:
        data = self._read_all()
        data[str(key)] = str(value)
        self._write_all(data)

    def delete_secret(self, key: str) -> None:
        data = self._read_all()
        if str(key) in data:
            data.pop(str(key), None)
            self._write_all(data)


def _scoped_service_name(credentials_path: Path | str | None = None) -> str:
    if not credentials_path:
        return SERVICE_NAME
    resolved_dir = Path(credentials_path).expanduser().resolve().parent
    default_dir = (Path.home() / ".interviewbuddy").resolve()
    if resolved_dir == default_dir:
        return SERVICE_NAME
    digest = hashlib.sha256(str(resolved_dir).lower().encode("utf-8")).hexdigest()[:12]
    return f"{SERVICE_NAME}:{digest}"


class _KeyringLibBackend:
    name = "os_keyring"

    def __init__(self, keyring_mod: object, *, service_name: str = SERVICE_NAME) -> None:
        self._kr = keyring_mod
        self._service_name = service_name

    def get_secret(self, key: str) -> str | None:
        return self._kr.get_password(self._service_name, key)  # type: ignore[attr-defined]

    def set_secret(self, key: str, value: str) -> None:
        self._kr.set_password(self._service_name, key, value)  # type: ignore[attr-defined]

    def delete_secret(self, key: str) -> None:
        try:
            self._kr.delete_password(self._service_name, key)  # type: ignore[attr-defined]
        except Exception:
            pass


class _MacKeychainBackend:
    name = "macos_keychain"

    def get_secret(self, key: str) -> str | None:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", SERVICE_NAME, "-a", key, "-w"],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )
        return proc.stdout.rstrip("\r\n") if proc.returncode == 0 else None

    def set_secret(self, key: str, value: str) -> None:
        subprocess.run(
            ["security", "add-generic-password", "-U", "-s", SERVICE_NAME, "-a", key, "-w", value],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
            shell=False,
        )

    def delete_secret(self, key: str) -> None:
        subprocess.run(
            ["security", "delete-generic-password", "-s", SERVICE_NAME, "-a", key],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )


class _SecretToolBackend:
    name = "linux_secret_service"

    def get_secret(self, key: str) -> str | None:
        proc = subprocess.run(
            ["secret-tool", "lookup", "service", SERVICE_NAME, "account", key],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )
        return proc.stdout.rstrip("\r\n") if proc.returncode == 0 and proc.stdout else None

    def set_secret(self, key: str, value: str) -> None:
        subprocess.run(
            ["secret-tool", "store", "--label", f"InterviewBuddy {key}", "service", SERVICE_NAME, "account", key],
            input=value,
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
            shell=False,
        )

    def delete_secret(self, key: str) -> None:
        subprocess.run(
            ["secret-tool", "clear", "service", SERVICE_NAME, "account", key],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )


def _win_dpapi_protect(raw: bytes) -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _DataBlob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(raw, len(raw))
        in_blob = _DataBlob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
        out_blob = _DataBlob()
        if not crypt32.CryptProtectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
            return None
        try:
            encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


def _win_dpapi_unprotect(token: str) -> str | None:
    if sys.platform != "win32" or not token.startswith("dpapi:"):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _DataBlob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

        raw = base64.b64decode(token[6:])
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(raw, len(raw))
        in_blob = _DataBlob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
        out_blob = _DataBlob()
        if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


class _WindowsDpapiCredBackend:
    name = "windows_dpapi"

    def __init__(self, fallback_path: Path | None = None) -> None:
        self._file = CredentialsFileBackend(fallback_path)

    def get_secret(self, key: str) -> str | None:
        stored = self._file.get_secret(key)
        if stored is None:
            return None
        if stored.startswith("dpapi:"):
            return _win_dpapi_unprotect(stored)
        return stored

    def set_secret(self, key: str, value: str) -> None:
        protected = _win_dpapi_protect(value.encode("utf-8"))
        self._file.set_secret(key, protected if protected is not None else value)

    def delete_secret(self, key: str) -> None:
        self._file.delete_secret(key)


def detect_keychain_backend(credentials_path: Path | str | None = None) -> KeychainBackend:
    if (os.environ.get("IB_KEYCHAIN_BACKEND") or "").strip().lower() == "file":
        return CredentialsFileBackend(credentials_path)
    try:
        import keyring  # type: ignore[import-not-found]

        backend = keyring.get_keyring()
        if "fail" not in type(backend).__name__.lower() and "null" not in type(backend).__name__.lower():
            return _KeyringLibBackend(keyring, service_name=_scoped_service_name(credentials_path))
    except Exception:
        pass
    if sys.platform == "darwin" and shutil.which("security"):
        return _MacKeychainBackend()
    if sys.platform == "win32":
        return _WindowsDpapiCredBackend(Path(credentials_path) if credentials_path else None)
    if sys.platform.startswith("linux") and shutil.which("secret-tool") and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return _SecretToolBackend()
    return CredentialsFileBackend(credentials_path)


class KeychainStore:
    """Unified secure secret store with automatic fallback to `0600` credentials file."""

    def __init__(
        self,
        backend: KeychainBackend | None = None,
        *,
        fallback_path: Path | str | None = None,
    ) -> None:
        self.fallback = CredentialsFileBackend(fallback_path)
        self.backend = backend if backend is not None else detect_keychain_backend(fallback_path)

    def get_secret(self, key: str) -> str | None:
        try:
            val = self.backend.get_secret(key)
            if val is not None:
                return val
        except Exception:
            pass
        return self.fallback.get_secret(key) if self.backend is not self.fallback else None

    def set_secret(self, key: str, value: str) -> None:
        try:
            self.backend.set_secret(key, value)
        except Exception:
            self.fallback.set_secret(key, value)

    def delete_secret(self, key: str) -> None:
        try:
            self.backend.delete_secret(key)
        except Exception:
            pass
        if self.backend is not self.fallback:
            self.fallback.delete_secret(key)


__all__ = [
    "CredentialsFileBackend",
    "KeychainBackend",
    "KeychainStore",
    "SERVICE_NAME",
    "detect_keychain_backend",
]
