"""CSV 匯入：網站上傳與收集端 API 共用，把原始檔轉成可入庫的測試紀錄。"""
from __future__ import annotations

import csv
from dataclasses import asdict
from pathlib import Path

import numpy as np

from modules.blueprints.analysis.emg.baseline import (
    EMGPreprocessor, FilterSettings, RMSFeatureExtractor, load_raw_emg_csv)
from modules.blueprints.analysis.emg.sensor_mapping import (
    SensorMapping, loadMappings, matchesCsvColumn, recordingChannelSides)
from modules.blueprints.analysis.emg.session_analysis import add_point, compare_rms, new_session
from modules.blueprints.analysis.pedal.analysis import load_pedal_csv
from modules.services.file_storage import temporary_files

KINDS = ("emg", "pedal", "trainer", "angle")


def selected_uploads(files) -> dict:
    """取出表單中實際有選檔的 CSV 欄位。"""
    return {kind: file for kind in KINDS if (file := files.get(kind)) and file.filename}


def build_recording(uploads: dict, patient: dict, baselines: dict | None = None) -> tuple[dict, dict]:
    """解析上傳的 CSV，回傳測試紀錄與要保存的原始檔內容。"""
    subject = {"patientId": patient["patient_id"], "name": patient["name"], "gender": patient["gender"]}
    baselines = baselines or {}
    with temporary_files() as temp_path:
        paths = {kind: temp_path(f"{kind}.csv") for kind in uploads}
        for kind, file in uploads.items():
            file.save(paths[kind])
        session = (import_emg_csv(paths["emg"], loadMappings(), subject, baselines)
                   if "emg" in paths else new_session(subject, baselines))
        if "pedal" in paths:
            for row in load_pedal_csv(paths["pedal"]):
                add_point(session, "pedal", {"time_s": row["session_seconds"], **row})
        if "trainer" in paths:
            _attach_trainer_csv(session, paths["trainer"])
        return session, {kind: (uploads[kind].filename, path.read_bytes()) for kind, path in paths.items()}


def _attach_trainer_csv(session: dict, path: Path) -> None:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if "time_seconds" not in (reader.fieldnames or []):
            raise ValueError("訓練器 CSV 必須含有 time_seconds 欄位。")
        for row in reader:
            point = {key: (float(value) if value else None) for key, value in row.items()}
            add_point(session, "trainer", {"time_s": point.pop("time_seconds"), **point})


def emg_columns(mappings: list[SensorMapping], columns) -> dict[int, str]:
    """感測器編號對應到 CSV 欄名；找不到欄位的感測器不列入。"""
    matched = {mapping.slot: next((name for name in columns if matchesCsvColumn(mapping, name)), None)
               for mapping in mappings}
    return {slot: header for slot, header in matched.items() if header is not None}


def emg_channel_sides(path: Path, channels: dict) -> dict[str, str]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        headers = next(csv.reader(stream), [])
    return recordingChannelSides(headers, loadMappings(), channels)


def import_emg_csv(path: Path, mappings: list[SensorMapping], subject: dict, baselines: dict) -> dict:
    """因果濾波後每 200 ms 計算一次 RMS，並與量測條件相容的基準值比較、標示警示色。"""
    settings = asdict(FilterSettings())
    times, columns, sample_rate = load_raw_emg_csv(path)
    by_slot = {mapping.slot: mapping for mapping in mappings}
    headers = emg_columns(mappings, columns)
    if not headers:
        raise ValueError("CSV 沒有可辨識的 EMG 通道。")
    names = {slot: f"{by_slot[slot].english_name.strip()}|{by_slot[slot].abbreviation.strip()}" for slot in headers}
    session = new_session(subject, baselines, sample_rate)
    session["filter"] = settings
    session["channels"] = {str(slot): {"mapping_name": names[slot], "label": by_slot[slot].chinese_name,
                                       "sensor_serial": "Imported CSV"} for slot in headers}

    frames = np.column_stack([columns[header] for header in headers.values()])
    preprocessor = EMGPreprocessor(len(headers), sample_rate, FilterSettings())
    extractor = RMSFeatureExtractor(len(headers), sample_rate)
    batch = max(1, round(sample_rate * .2))
    for start in range(0, len(frames), batch):
        end = min(len(frames), start + batch)
        rms_values = extractor.add(preprocessor.process(frames[start:end]))
        for index, slot in enumerate(headers):
            record = baselines.get(str(slot)) or {}
            compatible = bool(record.get("mapping_name") == names[slot]
                              and abs(float(record.get("sample_rate_hz", 0)) - sample_rate) <= 5
                              and record.get("filter") == settings)
            reference = record.get("rms_mv") if compatible else None
            comparison = compare_rms(rms_values[index], reference)
            if record and not compatible:
                comparison["quality"] = "基準不相容"
            percent = comparison["percent"]
            alert = ("unknown" if percent is None
                     else "red" if abs(percent) >= float(record.get("red_dev_pct") or 40)
                     else "yellow" if abs(percent) >= float(record.get("yellow_dev_pct") or 20) else "green")
            add_point(session, "emg", {"time_s": float(times[end - 1]), "slot": slot,
                                       "rms_mv": rms_values[index], **comparison, "base_rms_mv": reference,
                                       "deviation_pct": percent, "alert_status": alert})
    return session
