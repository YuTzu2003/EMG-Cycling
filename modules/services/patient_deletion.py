"""刪除病人與其所有測試（含網站管理的本地原始檔與分析快取）。PostgreSQL 版。"""
from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from modules.services import pg
from modules.services.normalized_sessions import _purge_session, _source_root


@dataclass
class PatientDeletion:
    test_ids: list[str]
    warnings: list[str] = field(default_factory=list)


def delete_patient(patient_id: str) -> PatientDeletion | None:
    """先把本站管理的目錄搬到暫存區，再刪資料庫；失敗則還原目錄。

    每個測試的原始檔、影片與分析快取都在同一個 data/sessions/<capture_id>/
    資料夾裡，只刪這個資料夾；SourceFiles 指到的其他路徑一律不碰。
    """
    source_root = _source_root().resolve()
    staged: list[tuple[Path, Path]] = []
    result = PatientDeletion([])

    def stage_directory(path: Path, root: Path) -> None:
        if not path.exists():
            return
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()) or path.resolve().parent != root:
            raise ValueError("偵測到不安全的測試檔案位置，已取消刪除。")
        staging = root / f".patient-delete-{uuid4()}"
        path.rename(staging)
        staged.append((path, staging))

    try:
        with pg.transaction() as conn, conn.cursor() as cur:
            cur.execute("SELECT patient_id FROM patient WHERE patient_id = %s FOR UPDATE", (patient_id,))
            prow = cur.fetchone()
            if not prow:
                return None
            patient_pk = prow[0]

            cur.execute("SELECT session_id, capture_id FROM session WHERE patient_id = %s FOR UPDATE", (patient_pk,))
            sessions = cur.fetchall()
            result.test_ids = [str(capture_id) for _sid, capture_id in sessions]

            owned = []
            for _sid, capture_id in sessions:
                folder = source_root / str(capture_id)
                if folder.resolve().parent != source_root:
                    raise ValueError("測試編號無法對應安全的檔案位置，已取消刪除。")
                owned.append(folder)

            # 來源檔是否都在管理範圍內
            cur.execute(
                """SELECT rel_path FROM source_file
                   WHERE session_id IN (SELECT session_id FROM session WHERE patient_id = %s)""",
                (patient_pk,),
            )
            for (rel_path,) in cur.fetchall():
                path = (source_root / rel_path).resolve()
                if not any(path.is_relative_to(folder.resolve()) for folder in owned):
                    result.warnings.append("有來源檔位於網站管理範圍外，需另行刪除。")
                    break

            for (sid, _capture_id), folder in zip(sessions, owned):
                stage_directory(folder, source_root)  # 含原始檔、影片與分析快取
                _purge_session(cur, sid)  # 刪 hypertable 資料 + session（含 FK cascade）

            cur.execute("DELETE FROM patient WHERE patient_id = %s", (patient_pk,))
    except Exception:
        for original, staging in reversed(staged):
            staging.rename(original)
        raise

    for _original, staging in staged:
        try:
            shutil.rmtree(staging)
        except OSError:
            result.warnings.append(f"部分本地檔案未能清除：{staging}")
    return result
