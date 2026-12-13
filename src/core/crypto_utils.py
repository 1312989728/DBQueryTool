"""Password protection backed by Windows DPAPI with legacy migration support."""

from __future__ import annotations

import base64
import ctypes
import os
import sys
from ctypes import wintypes

from cryptography.fernet import Fernet, InvalidToken

from config.app_settings import KEY_FILE


_DPAPI_PREFIX = "dpapi:v1:"
_FERNET_PREFIX = "fernet:v1:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class PasswordProtectionError(RuntimeError):
    """Raised when a password cannot be protected or restored safely."""


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _is_windows() -> bool:
    return sys.platform == "win32"


def _input_blob(data: bytes) -> tuple[_DataBlob, object]:
    buffer = ctypes.create_string_buffer(data)
    blob = _DataBlob(
        len(data),
        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    return blob, buffer


def _dpapi_protect(data: bytes) -> bytes:
    input_blob, input_buffer = _input_blob(data)
    output_blob = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    success = crypt32.CryptProtectData(
        ctypes.byref(input_blob),
        "DB Query Tool password",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(output_blob),
    )
    del input_buffer
    if not success:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree(output_blob.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    input_blob, input_buffer = _input_blob(data)
    output_blob = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    success = crypt32.CryptUnprotectData(
        ctypes.byref(input_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(output_blob),
    )
    del input_buffer
    if not success:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree(output_blob.pbData)


def _read_legacy_key() -> bytes | None:
    try:
        with open(KEY_FILE, "rb") as source:
            key = source.read().strip()
        return key or None
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PasswordProtectionError(f"无法读取旧密码密钥: {exc}") from exc


def _get_or_create_non_windows_key() -> bytes:
    """Retain a secure-enough development fallback outside Windows."""
    key = _read_legacy_key()
    if key:
        return key
    os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
    key = Fernet.generate_key()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        descriptor = os.open(KEY_FILE, flags, 0o600)
    except FileExistsError:
        key = _read_legacy_key()
        if key:
            return key
        raise PasswordProtectionError("密码密钥文件为空")
    with os.fdopen(descriptor, "wb") as target:
        target.write(key)
    return key


def is_legacy_ciphertext(cipher_text: str) -> bool:
    """Return whether a stored value still depends on the legacy Fernet key."""
    return bool(cipher_text) and not cipher_text.startswith(_DPAPI_PREFIX)


def encrypt_password(plain_text: str) -> str:
    """Protect a password for the current Windows user."""
    if not plain_text:
        return ""
    raw = plain_text.encode("utf-8")
    try:
        if _is_windows():
            payload = _dpapi_protect(raw)
            return _DPAPI_PREFIX + base64.urlsafe_b64encode(payload).decode("ascii")
        key = _get_or_create_non_windows_key()
        return _FERNET_PREFIX + Fernet(key).encrypt(raw).decode("ascii")
    except PasswordProtectionError:
        raise
    except Exception as exc:
        raise PasswordProtectionError(f"密码加密失败: {exc}") from exc


def decrypt_password(cipher_text: str) -> str:
    """Restore DPAPI or legacy Fernet ciphertext; return empty on failure."""
    if not cipher_text:
        return ""
    try:
        if cipher_text.startswith(_DPAPI_PREFIX):
            if not _is_windows():
                return ""
            payload = base64.urlsafe_b64decode(
                cipher_text[len(_DPAPI_PREFIX):].encode("ascii")
            )
            return _dpapi_unprotect(payload).decode("utf-8")

        payload = (
            cipher_text[len(_FERNET_PREFIX):]
            if cipher_text.startswith(_FERNET_PREFIX)
            else cipher_text
        )
        key = _read_legacy_key()
        if not key:
            return ""
        return Fernet(key).decrypt(payload.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError, OSError):
        return ""
    except Exception:
        return ""


def migrate_encrypted_password(cipher_text: str) -> tuple[str, bool]:
    """Migrate one legacy value to DPAPI without losing unreadable values."""
    if not cipher_text or not _is_windows() or not is_legacy_ciphertext(cipher_text):
        return cipher_text, False
    plain_text = decrypt_password(cipher_text)
    if not plain_text:
        return cipher_text, False
    return encrypt_password(plain_text), True


def remove_legacy_key() -> bool:
    """Remove the portable legacy key after every stored password is migrated."""
    try:
        os.remove(KEY_FILE)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False
