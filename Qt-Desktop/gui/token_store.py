from __future__ import annotations

import base64
import sys

_PREFIX_DPAPI = "dpapi:"
_PREFIX_PLAIN = "plain:"

_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32

    def _blob_in(data: bytes) -> _DATA_BLOB:
        buffer = ctypes.create_string_buffer(data, len(data))
        return _DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))

    def _blob_bytes(blob: _DATA_BLOB) -> bytes:
        size = int(blob.cbData)
        out = ctypes.create_string_buffer(size)
        ctypes.memmove(out, blob.pbData, size)
        return out.raw

    def _encrypt(data: bytes) -> bytes:
        out = _DATA_BLOB()
        ok = _crypt32.CryptProtectData(ctypes.byref(_blob_in(data)), None, None,
                                       None, None, 0, ctypes.byref(out))
        if not ok:
            raise OSError("CryptProtectData failed")
        try:
            return _blob_bytes(out)
        finally:
            _kernel32.LocalFree(out.pbData)

    def _decrypt(data: bytes) -> bytes:
        out = _DATA_BLOB()
        ok = _crypt32.CryptUnprotectData(ctypes.byref(_blob_in(data)), None, None,
                                         None, None, 0, ctypes.byref(out))
        if not ok:
            raise OSError("CryptUnprotectData failed")
        try:
            return _blob_bytes(out)
        finally:
            _kernel32.LocalFree(out.pbData)


def encode_secret(plain: str) -> str:
    """把 token 明文轉成可安全存檔的字串（Windows 用 DPAPI，其餘退回 base64）。"""
    plain = (plain or "").strip()
    if not plain:
        return ""
    raw = plain.encode("utf-8")
    if _IS_WINDOWS:
        try:
            return _PREFIX_DPAPI + base64.b64encode(_encrypt(raw)).decode("ascii")
        except OSError:
            pass  # DPAPI 不可用時退回下方 base64
    return _PREFIX_PLAIN + base64.b64encode(raw).decode("ascii")


def decode_secret(stored: str) -> str:
    """把存檔字串還原成 token 明文；無法辨識或解密失敗一律回空字串。"""
    stored = (stored or "").strip()
    if not stored:
        return ""
    try:
        if stored.startswith(_PREFIX_DPAPI):
            if not _IS_WINDOWS:
                return ""
            return _decrypt(base64.b64decode(stored[len(_PREFIX_DPAPI):])).decode("utf-8")
        if stored.startswith(_PREFIX_PLAIN):
            return base64.b64decode(stored[len(_PREFIX_PLAIN):]).decode("utf-8")
    except (OSError, ValueError, UnicodeDecodeError):
        return ""
    return ""  # 無前綴（舊格式/被竄改）一律忽略
