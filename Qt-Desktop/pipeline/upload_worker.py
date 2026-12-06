"""背景執行緒:把本機原始 CSV 上傳到網站伺服器。

介面刻意**沿用原本 DatabaseWriter 的訊號與 enqueue 用法**，所以 GUI 的接線
（按鈕、狀態列、log）幾乎不用改：

    connected(str)        連上伺服器（顯示裝置名稱）
    failed(str)           失敗訊息（給使用者看的中文）
    completed(str)        完成訊息
    patients_loaded(list) 病人清單（鍵名與舊版相同:patient_id / name / sex）

支援指令:``ping``、``patients``、``upload``、``stop``。
"""
from __future__ import annotations

from pathlib import Path
from queue import Queue

from PySide6.QtCore import QThread, Signal

from pipeline.uploader import UploadConfig, UploadError, fetch_patients, ping, upload_session


class UploadWriter(QThread):
    connected = Signal(str)
    failed = Signal(str)
    completed = Signal(str)
    patients_loaded = Signal(list)

    def __init__(self, config: UploadConfig) -> None:
        super().__init__()
        self.config = config
        self._queue: "Queue[tuple[str, object]]" = Queue()

    def enqueue(self, command: str, payload: object = None) -> None:
        self._queue.put((command, payload))

    # ------------------------------------------------------------------ #
    def run(self) -> None:  # noqa: C901 - 單純的指令分派
        while True:
            command, payload = self._queue.get()
            if command == "stop":
                return
            try:
                if command == "ping":
                    info = ping(self.config)
                    self.connected.emit(str(info.get("device") or "伺服器"))
                elif command == "patients":
                    self.patients_loaded.emit(self._patients())
                elif command == "upload":
                    self.completed.emit(self._upload(payload or {}))
                else:
                    self.failed.emit(f"未知的指令：{command}")
            except UploadError as exc:
                self.failed.emit(str(exc))
            except Exception as exc:  # 不讓背景執行緒把整個程式帶走
                self.failed.emit(f"上傳時發生未預期錯誤：{exc}")

    # ------------------------------------------------------------------ #
    def _patients(self) -> list[dict]:
        """轉成舊版 GUI 既有的鍵名，避免動到下游程式。"""
        rows = fetch_patients(self.config)
        return [{"patient_id": row.get("patient_code"), "name": row.get("name"),
                 "sex": row.get("gender") or "未指定", "notes": row.get("notes") or ""}
                for row in rows]

    def _upload(self, payload: dict) -> str:
        patient_code = str(payload.get("patient_code") or "").strip()
        capture_id = payload.get("capture_id") or None
        files: dict[str, Path] = {}
        for kind, path in (payload.get("files") or {}).items():
            if path:
                files[kind] = Path(path)
        self.connected.emit("伺服器")
        result = upload_session(self.config, patient_code=patient_code,
                                files=files, capture_id=capture_id,
                                baselines=payload.get("baselines") or None,
                                action_type=payload.get("action_type") or None)
        kinds = "、".join(result.get("kinds") or files.keys())
        if result.get("status") == "exists":
            return f"伺服器已有這次測試（{result.get('capture_id')}），未重複上傳。"
        return f"已上傳伺服器並入庫：{result.get('capture_id')}（{kinds}）"
