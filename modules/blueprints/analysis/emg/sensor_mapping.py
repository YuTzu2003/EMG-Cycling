from __future__ import annotations
import json
import re
from dataclasses import dataclass
from pathlib import Path

CHANNEL_COUNT = 16

@dataclass(frozen=True)
class SensorMapping:
    slot: int
    chinese_name: str
    english_name: str
    abbreviation: str
    def displayName(self) -> str:
        suffix = f" ({self.abbreviation})" if self.abbreviation else ""
        return f"{self.chinese_name} · {self.english_name}{suffix}"

def defaultMappings() -> list[SensorMapping]:
    # Physical sensor order supplied for the 16-channel lower-limb setup.
    # This is also the fallback if sensor_mapping.json is missing or invalid.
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

def loadMappings(path: Path) -> list[SensorMapping]:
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




def projectMappingPath() -> Path:
    return Path(__file__).resolve().parents[2] / "sensor_mapping.json"


def _analysisOutputPath(emgPath: Path) -> Path:
    """Return the analysis JSON paired with an uploaded EMG recording."""
    marker = "_EMG_"
    if marker in emgPath.stem:
        filename = emgPath.stem.replace(marker, "_Analysis_", 1)
        return emgPath.with_name(filename + ".json")
    return emgPath.with_name(f"{emgPath.stem}_Analysis.json")





def csvColumnNames(mappings: list[SensorMapping]) -> list[str]:
    columns = []
    for mapping in mappings:
        name = mapping.english_name.strip() or mapping.chinese_name.strip() or "Unassigned"
        suffix = mapping.abbreviation.upper().rsplit("-", 1)[-1]
        side = f"_{suffix}" if suffix in {"L", "R"} else ""
        columns.append(f"{'_'.join(name.split())}{side}")
    return columns

def matchesCsvColumn(mapping: SensorMapping, column: str) -> bool:
    english = mapping.english_name.strip()
    suffix = mapping.abbreviation.upper().rsplit("-", 1)[-1]
    side = f"_{suffix}" if suffix in {"L", "R"} else ""
    # The canonical name is muscle plus side, so CSV imports are independent
    # of which Delsys sensor slot recorded that muscle.  The remaining forms
    # keep historical exports importable.
    candidates = {
        csvColumnNames([mapping])[0],
        f"S{mapping.slot:02d}_{english}{side}",
        f"S{mapping.slot:02d}_{english}",
        english,
        mapping.abbreviation.strip(),
    }
    return column.strip().casefold() in {candidate.casefold() for candidate in candidates if candidate}


def chineseChannelName(column: str, mappings: list[SensorMapping],
                       saved: dict | None = None, fallback: str = "未設定肌肉名稱") -> str:
    """Use the recorded mapping first, then resolve known CSV names to Chinese."""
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


def recordingChannelSides(emg_path: Path, columns: list[str], mappings: list[SensorMapping],
                          saved_channels: dict | None = None) -> tuple[dict[str, str], str]:
    saved: dict = saved_channels if saved_channels is not None else {}
    if saved_channels is None:
        for companion in (_analysisOutputPath(emg_path), emg_path.with_suffix(".analysis.json")):
            try:
                document = json.loads(companion.read_text(encoding="utf-8"))
                if document.get("raw_files", {}).get("emg") == emg_path.name:
                    saved = document.get("channels", {})
                    break
            except (OSError, ValueError, TypeError):
                continue
    sides: dict[str, str] = {}
    sources = set()
    for column in columns:
        match = re.match(r"^S(\d+)_", column, flags=re.IGNORECASE)
        slot = str(int(match.group(1))) if match else None
        record = saved.get(slot, {}) if slot else {}
        abbreviation = str(record.get("mapping_name", "")).rsplit("|", 1)[-1].upper()
        recorded_side = abbreviation.rsplit("-", 1)[-1] if "-" in abbreviation else ""
        header_match = re.search(r"_([RL])$", column, flags=re.IGNORECASE)
        header_side = header_match.group(1).upper() if header_match else ""
        if recorded_side in {"L", "R"} and header_side in {"L", "R"} and recorded_side != header_side:
            raise ValueError(f"{column} 的 CSV 側別與錄製時對應不一致。")
        mapping = next((item for item in mappings if matchesCsvColumn(item, column)), None)
        mapped = mapping.abbreviation.upper().rsplit("-", 1)[-1] if mapping and "-" in mapping.abbreviation else ""
        for value, source in ((recorded_side, "錄製時對應"), (header_side, "CSV 欄名"), (mapped, "目前設定")):
            if value in {"L", "R"}:
                sides[column] = value
                sources.add(source)
                break
    return sides, "、".join(sorted(sources)) if sources else "無側別資料"
