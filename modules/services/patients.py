"""受測者資料：查詢、新增、修改，以及連同所有測試與檔案的永久刪除。"""
from __future__ import annotations

import shutil
from contextlib import ExitStack
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from modules.common import rows_as_dicts
from modules.services import pg, video_jobs
from modules.services.normalized_sessions import purge_session, source_root

_COLUMNS = "patient_id, name, sex AS gender, notes, height_cm, weight_kg"
GENDERS = {"男性", "女性", "其他"}


def list_patients() -> list[dict]:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT {_COLUMNS} FROM patient ORDER BY name, patient_id")
        return rows_as_dicts(cur)


def get_patient(patient_id: str) -> dict | None:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT {_COLUMNS} FROM patient WHERE patient_id = %s", (patient_id,))
        return next(iter(rows_as_dicts(cur)), None)


def _measurement(value: str, label: str) -> Decimal:
    if not (value or "").strip():
        raise ValueError(f"{label}為必填欄位。")
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        raise ValueError(f"{label}請輸入有效數值。") from None
    if not number.is_finite() or not 0 < number <= Decimal("999.99") or number.as_tuple().exponent < -2:
        raise ValueError(f"{label}須大於 0，最多 999.99，並以兩位小數為限。")
    return number


def create_patient(patient_id: str, name: str, gender: str, notes: str, height_cm: str, weight_kg: str) -> None:
    patient_id, name = patient_id.strip(), name.strip()
    if not patient_id or not name:
        raise ValueError("受測者編號與姓名不可空白。")
    if gender not in GENDERS:
        raise ValueError("請選擇性別。")
    values = (patient_id, name, gender, notes.strip()[:1000],
              _measurement(height_cm, "身高"), _measurement(weight_kg, "體重"))
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO patient (patient_id, name, sex, notes, height_cm, weight_kg)
                       VALUES (%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (patient_id) DO NOTHING RETURNING patient_id""", values)
        if cur.fetchone() is None:
            raise ValueError("此受測者編號已存在，請使用其他編號，或編輯既有資料。")


def update_patient(patient_id: str, name: str, gender: str, notes: str, height_cm: str, weight_kg: str) -> None:
    name, notes = name.strip(), notes.strip()
    if not name or len(name) > 100:
        raise ValueError("姓名不可空白，且最多 100 字。")
    if gender not in GENDERS:
        raise ValueError("請選擇有效的性別。")
    if len(notes) > 1000:
        raise ValueError("備註最多 1000 字。")
    values = (name, gender, notes, _measurement(height_cm, "身高"), _measurement(weight_kg, "體重"), patient_id)
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("""UPDATE patient SET name=%s, sex=%s, notes=%s, height_cm=%s, weight_kg=%s
                       WHERE patient_id=%s""", values)
        if cur.rowcount == 0:
            raise LookupError("此受測者已不存在，請重新整理清單。")


@dataclass
class PatientDeletion:
    test_ids: list[str]
    warnings: list[str] = field(default_factory=list)


def delete_patient(patient_id: str) -> PatientDeletion | None:
    """檔案先改名到暫存位置，再刪資料庫；資料庫失敗就把檔案改回原名。找不到受測者回傳 None。"""
    sessions_root = source_root().resolve()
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
        with ExitStack() as reservations, pg.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT patient_id FROM patient WHERE patient_id = %s FOR UPDATE", (patient_id,))
            prow = cur.fetchone()
            if not prow:
                return None
            patient_pk = prow[0]

            cur.execute("SELECT session_id, capture_id FROM session WHERE patient_id = %s FOR UPDATE", (patient_pk,))
            sessions = cur.fetchall()
            result.test_ids = [str(capture_id) for _sid, capture_id in sessions]
            for test_id in result.test_ids:
                reservations.enter_context(video_jobs.edit(test_id))

            owned = []
            for _sid, capture_id in sessions:
                folder = sessions_root / str(capture_id)
                if folder.resolve().parent != sessions_root:
                    raise ValueError("測試編號無法對應安全的檔案位置，已取消刪除。")
                owned.append(folder)

            cur.execute(
                """SELECT rel_path FROM source_file
                   WHERE session_id IN (SELECT session_id FROM session WHERE patient_id = %s)""",
                (patient_pk,),
            )
            for (rel_path,) in cur.fetchall():
                path = (sessions_root / rel_path).resolve()
                if not any(path.is_relative_to(folder.resolve()) for folder in owned):
                    result.warnings.append("有來源檔位於網站管理範圍外，需另行刪除。")
                    break

            for (sid, _capture_id), folder in zip(sessions, owned):
                stage_directory(folder, sessions_root)
                purge_session(cur, sid)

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
