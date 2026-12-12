"""感測器與肌肉、左右側的對應，並把通道代號轉成中文名稱。"""
from __future__ import annotations
import json
import re
from dataclasses import dataclass
from pathlib import Path

from modules.common import ROOT

CHANNEL_COUNT = 16
MAPPING_FILE = ROOT / "sensor_mapping.json"

@dataclass(frozen=True)
class SensorMapping:
    slot: int
    chinese_name: str
    english_name: str
    abbreviation: str

def defaultMappings() -> list[SensorMapping]:
    names = (
        ("右股內側肌", "Vastus medialis", "VM-R"),
        ("右股直肌", "Rectus femoris", "RF-R"),
        ("右股外側肌", "Vastus lateralis", "VL-R"),
        ("左股內側肌", "Vastus medialis", "VM-L"),
        ("左股直肌", "Rectus femoris", "RF-L"),
        ("左股外側肌", "Vastus lateralis", "VL-L"),
        ("右脛前肌", "Tibialis anterior", "TA-R"),
        ("左脛前肌", "Tibialis anterior", "TA-L"),
        ("", "", ""),
        ("右股二頭肌", "Biceps femoris", "BF-R"),
        ("左股二頭肌", "Biceps femoris", "BF-L"),
        ("右比目魚肌", "Soleus", "SOL-R"),
        ("右腓腸肌", "Gastrocnemius", "GAS-R"),
        ("左比目魚肌", "Soleus", "SOL-L"),
        ("", "", ""),
        ("左腓腸肌", "Gastrocnemius", "GAS-L"),
    )
    return [SensorMapping(slot, *names[slot - 1]) for slot in range(1, CHANNEL_COUNT + 1)]

def loadMappings(path: Path = MAPPING_FILE) -> list[SensorMapping]:
    """讀取 sensor_mapping.json；檔案不存在或內容錯誤時使用預設對應。"""
    if not path.is_file():
        return defaultMappings()
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
        mappings = [
            SensorMapping(
                slot=int(record["slot"]),
                chinese_name=str(record["chinese_name"]),
                english_name=str(record["english_name"]),
                abbreviation=str(record.get("abbreviation", "")),
            )
            for record in records
        ]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return defaultMappings()
    by_slot = {mapping.slot: mapping for mapping in mappings}
    if set(by_slot) != set(range(1, CHANNEL_COUNT + 1)):
        return defaultMappings()
    return [by_slot[slot] for slot in range(1, CHANNEL_COUNT + 1)]


def _csvColumnName(mapping: SensorMapping) -> str:
    """網站匯出與收集端共用的欄名格式：肌肉英文名加左右側。"""
    name = mapping.english_name.strip() or mapping.chinese_name.strip() or "Unassigned"
    return "_".join(name.split()) + _sideSuffix(mapping)

def _sideSuffix(mapping: SensorMapping) -> str:
    side = mapping.abbreviation.upper().rsplit("-", 1)[-1]
    return f"_{side}" if side in {"L", "R"} else ""


def matchesCsvColumn(mapping: SensorMapping, column: str) -> bool:
    """欄名以「肌肉＋側別」比對，不綁感測器編號；同時相容舊版匯出的欄名。"""
    english, side = mapping.english_name.strip(), _sideSuffix(mapping)
    candidates = {_csvColumnName(mapping), f"S{mapping.slot:02d}_{english}{side}",
                  f"S{mapping.slot:02d}_{english}", english, mapping.abbreviation.strip()}
    return column.strip().casefold() in {candidate.casefold() for candidate in candidates if candidate}


def chineseChannelName(column: str, mappings: list[SensorMapping],
                       saved: dict | None = None, fallback: str = "未設定肌肉名稱") -> str:
    """依錄製時的對應、已儲存名稱、欄位名稱的順序決定中文名稱。"""
    saved = saved or {}
    identity = str(saved.get("mapping_name") or "").strip()
    label = str(saved.get("label") or "").strip()
    code = identity.rsplit("|", 1)[-1].strip().casefold()
    for mapping in mappings:
        if mapping.chinese_name and mapping.abbreviation.strip().casefold() == code:
            return mapping.chinese_name
    for mapping in mappings:
        if mapping.chinese_name and mapping.chinese_name in label:
            return mapping.chinese_name
    if re.search(r"[\u4e00-\u9fff]", label):
        return label
    exact = [mapping for mapping in mappings
             if mapping.chinese_name and matchesCsvColumn(mapping, column)]
    if len(exact) == 1:
        return exact[0].chinese_name
    if len(exact) > 1:
        return exact[0].chinese_name.lstrip("左右")

    for source in (column, label, identity):
        normalized = re.sub(r"[_-]+", " ", source).casefold()
        tokens = normalized.split()
        side = "R" if "r" in tokens or "right" in tokens else "L" if "l" in tokens or "left" in tokens else None
        for mapping in mappings:
            english = re.sub(r"[_-]+", " ", mapping.english_name).strip().casefold()
            if not mapping.chinese_name or not english or f" {english} " not in f" {normalized} ":
                continue
            mapped_side = mapping.abbreviation.upper().rsplit("-", 1)[-1]
            if side and mapped_side == side:
                return mapping.chinese_name
            if not side:
                return mapping.chinese_name.lstrip("左右")
    if re.search(r"[\u4e00-\u9fff]", column):
        return column
    return fallback


def recordingChannelSides(columns: list[str], mappings: list[SensorMapping], saved: dict) -> dict[str, str]:
    """判斷每個 CSV 欄位的左右側：錄製時對應優先，其次欄名，最後目前設定。"""
    def side_of(abbreviation: str) -> str:
        return abbreviation.upper().rsplit("-", 1)[-1] if "-" in abbreviation else ""

    sides: dict[str, str] = {}
    for column in columns:
        slot = re.match(r"^S(\d+)_", column, flags=re.IGNORECASE)
        record = saved.get(str(int(slot.group(1))), {}) if slot else {}
        recorded = side_of(str(record.get("mapping_name", "")).rsplit("|", 1)[-1])
        suffix = re.search(r"_([RL])$", column, flags=re.IGNORECASE)
        header = suffix.group(1).upper() if suffix else ""
        if recorded in {"L", "R"} and header and recorded != header:
            raise ValueError(f"{column} 的 CSV 側別與錄製時對應不一致。")
        mapping = next((item for item in mappings if matchesCsvColumn(item, column)), None)
        for side in (recorded, header, side_of(mapping.abbreviation) if mapping else ""):
            if side in {"L", "R"}:
                sides[column] = side
                break
    return sides
