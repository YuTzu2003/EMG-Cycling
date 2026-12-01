"""裝置 token 的本機安全保存。

設計目標：讓診間電腦**設定一次就記住**裝置 token，醫師日後開程式不用再輸入，
同時**不要把 token 以明文落地**。

做法：用 Windows DPAPI（``CryptProtectData`` / ``CryptUnprotectData``）加密，
再把密文（base64）存進 QSettings。重點：

- **不新增第三方相依**（只用標準庫 ctypes），所以打包成 standalone exe 不會漏後端。
- DPAPI 以「目前登入的 Windows 使用者」為金鑰：換使用者帳號或換電腦就解不開，
  正是我們要的安全性（別台電腦即使複製了設定檔也拿不到 token）。
- 非 Windows 平台（開發機）退回 base64（僅混淆、非加密），並標上前綴以便辨識。

公開 API：``encode_secret(plain) -> stored``、``decode_secret(stored) -> plain``。
``stored`` 字串帶前綴（``dpapi:`` / ``plain:``）；無法辨識或解密失敗一律回空字串，
呼叫端據此要求使用者重新輸入，而不是當掉。
"""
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
