"""把本機錄好的原始 CSV 上傳到網站伺服器（Model B）。

收集端**不連資料庫**：只把原始檔 POST 到網站的裝置 API，由伺服器入庫。
驗證用裝置 token（在伺服器以 `python scripts/manage_auth.py create-token` 產生）。

設計重點：
- **先存本地再上傳**。本模組只負責上傳；原始 CSV 已由 StreamWorker 寫在磁碟，
  所以上傳失敗不會丟資料，可以稍後重傳。
- **冪等**：帶上 ``capture_id``，同一次測試重傳只會回報 ``exists``，不會重複入庫。
- 只用標準函式庫，不增加收集端的相依套件。

用法：
    result = upload_session(
        "https://clinic.example.com", token,
        patient_code="P-001",
        files={"emg": Path(...), "pedal": Path(...)},
        capture_id="QT-20261129-1530-abc123",
    )
"""
from __future__ import annotations

import json
import mimetypes
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

UPLOAD_PATH = "/api/v1/uploads"
PING_PATH = "/api/v1/ping"
PATIENTS_PATH = "/api/v1/patients"
BASELINES_PATH = "/api/v1/baselines"
VALID_KINDS = ("emg", "pedal", "trainer", "angle")


class UploadError(RuntimeError):
    """上傳失敗（網路、驗證或伺服器拒絕）。"""


@dataclass(frozen=True)
class UploadConfig:
    """伺服器位址與裝置 token。"""
    server_url: str
    token: str
    timeout_s: float = 300.0
    verify_tls: bool = True

    @property
    def is_complete(self) -> bool:
        return bool(self.server_url.strip() and self.token.strip())

    def endpoint(self, path: str) -> str:
        return self.server_url.strip().rstrip("/") + path


def new_capture_id(prefix: str = "QT") -> str:
    """產生一個可讀又唯一的 capture_id，供冪等重傳使用。"""
    return f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"


def _encode_multipart(fields: dict[str, str],
                      files: dict[str, Path]) -> tuple[bytes, str]:
    """組 multipart/form-data（只用標準庫，避免收集端多裝套件）。"""
    boundary = "----QtUpload" + uuid.uuid4().hex
    line_end = b"\r\n"
    body = bytearray()
    for name, value in fields.items():
        if value is None:
            continue
        body += b"--" + boundary.encode() + line_end
        body += f'Content-Disposition: form-data; name="{name}"'.encode() + line_end + line_end
        body += str(value).encode("utf-8") + line_end
    for kind, path in files.items():
        path = Path(path)
        content_type = mimetypes.guess_type(path.name)[0] or "text/csv"
        body += b"--" + boundary.encode() + line_end
        body += (f'Content-Disposition: form-data; name="{kind}"; '
                 f'filename="{path.name}"').encode("utf-8") + line_end
        body += f"Content-Type: {content_type}".encode() + line_end + line_end
        body += path.read_bytes() + line_end
    body += b"--" + boundary.encode() + b"--" + line_end
    return bytes(body), f"multipart/form-data; boundary={boundary}"


def _request(config: UploadConfig, path: str, *, data: bytes | None = None,
             content_type: str | None = None, params: dict | None = None,
             timeout_s: float | None = None) -> dict:
    url = config.endpoint(path)
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    request = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    request.add_header("Authorization", f"Bearer {config.token.strip()}")
    request.add_header("Accept", "application/json")
    if content_type:
        request.add_header("Content-Type", content_type)
    context = None
    if url.lower().startswith("https") and not config.verify_tls:
        context = ssl._create_unverified_context()  # 僅限自簽測試環境
    try:
        with urllib.request.urlopen(request, timeout=timeout_s or config.timeout_s,
                                    context=context) as response:
            payload = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        try:
            message = json.loads(detail).get("error") or detail
        except json.JSONDecodeError:
            message = detail.strip() or exc.reason
        if exc.code == 401:
            raise UploadError("裝置 token 無效或已被停用，請向伺服器管理者重新取得。") from exc
        if exc.code == 404:
            raise UploadError(f"伺服器找不到資料：{message}") from exc
        raise UploadError(f"伺服器拒絕（HTTP {exc.code}）：{message}") from exc
    except urllib.error.URLError as exc:
        raise UploadError(f"無法連線到伺服器：{exc.reason}") from exc
    try:
        return json.loads(payload)
    except json.JSONDecodeError as exc:
        raise UploadError("伺服器回應不是合法的 JSON。") from exc


def ping(config: UploadConfig) -> dict:
    """測試連線與 token 是否有效。"""
    if not config.is_complete:
        raise UploadError("尚未設定伺服器網址或裝置 token。")
    return _request(config, PING_PATH)


def fetch_patients(config: UploadConfig) -> list[dict]:
    """向伺服器取得病人清單（收集端不再直連資料庫）。"""
    if not config.is_complete:
        raise UploadError("尚未設定伺服器網址或裝置 token。")
    result = _request(config, PATIENTS_PATH)
    if not result.get("ok"):
        raise UploadError(str(result.get("error") or "伺服器未回傳病人清單。"))
    return list(result.get("patients") or [])


def fetch_baseline_sessions(config: UploadConfig, patient_code: str,
                            *, limit: int = 20) -> list[dict]:
    """某病人歷次「有基準值」的測試清單。

    每筆為 ``{test_id, created_at, action_type, muscle_count, metadata}``；
    ``metadata`` 為 ``{sample_rate_hz, filter, sids}``，若伺服器缺量測設定則為 None
    （收集端此時走「人工確認」路徑，不做偏離比較）。
    """
    if not config.is_complete:
        raise UploadError("尚未設定伺服器網址或裝置 token。")
    patient_code = (patient_code or "").strip()
    if not patient_code:
        raise UploadError("缺少病人代碼。")
    result = _request(config, BASELINES_PATH, params={"patient_code": patient_code,
                                                      "limit": int(limit)},
                      timeout_s=min(config.timeout_s, 30.0))
    if not result.get("ok"):
        raise UploadError(str(result.get("error") or "伺服器未回傳基準清單。"))
    return list(result.get("baselines") or [])


def fetch_baseline_rows(config: UploadConfig, capture_id: str) -> dict:
    """某次測試的逐肌肉基準值。

    回傳 ``{rows: [{slot, muscle_name, rms_mv, quality, protocol, sensor_serial}],
    metadata: ...}``。``muscle_name`` 為跨端慣例 ``"english|abbrev"``。
    """
    if not config.is_complete:
        raise UploadError("尚未設定伺服器網址或裝置 token。")
    capture_id = (capture_id or "").strip()
    if not capture_id:
        raise UploadError("缺少測試編號。")
    result = _request(config, f"{BASELINES_PATH}/{urllib.parse.quote(capture_id)}",
                      timeout_s=min(config.timeout_s, 30.0))
    if not result.get("ok"):
        raise UploadError(str(result.get("error") or "伺服器未回傳基準值。"))
    return result


def upload_session(config: UploadConfig, *, patient_code: str,
                   files: dict[str, Path], capture_id: str | None = None,
                   baselines: dict | None = None,
                   action_type: str | None = None) -> dict:
    """上傳一次測試的原始 CSV。

    ``baselines`` 是本次套用的基準值（``{slot: BaselineRecord}``）。帶上去伺服器
    才能算偏離百分比與警示色，也才會存進 ``session_baseline`` 供下次取用。
    ``action_type`` 是臨床動作類型（如「EMG 20 秒基準」）。

    回傳伺服器的 JSON，``status`` 為 ``stored``（已入庫）或 ``exists``（之前已傳過）。
    失敗一律丟 ``UploadError``；本地檔案不會被動到。
    """
    if not config.is_complete:
        raise UploadError("尚未設定伺服器網址或裝置 token。")
    patient_code = (patient_code or "").strip()
    if not patient_code:
        raise UploadError("缺少病人代碼。")

    present: dict[str, Path] = {}
    for kind, path in (files or {}).items():
        if kind not in VALID_KINDS or path is None:
            continue
        path = Path(path)
        if path.is_file() and path.stat().st_size > 0:
            present[kind] = path
    if not present:
        raise UploadError("找不到可上傳的原始 CSV（請確認本次測試已存檔）。")

    fields = {"patient_code": patient_code, "capture_id": capture_id or new_capture_id()}
    if action_type:
        fields["action_type"] = str(action_type)
    if baselines:
        try:
            fields["baselines"] = json.dumps(baselines, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise UploadError(f"基準值無法序列化：{exc}") from exc
    body, content_type = _encode_multipart(fields, present)
    result = _request(config, UPLOAD_PATH, data=body, content_type=content_type)
    if not result.get("ok"):
        raise UploadError(str(result.get("error") or "伺服器未接受這次上傳。"))
    return result
