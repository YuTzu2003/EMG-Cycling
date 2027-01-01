"""Find the record (datetime + subject id) each file of a ZIP belongs to.

Order of precedence:
  0. data files that name themselves                     11461129_EMG_20261204.csv
     (id + kind + date). The id and date are taken from the names; the time of day is
     read later from the recording's own clock (pipeline.clock_start). Files without
     such a name in the same ZIP (the videos) join that record. A manifest then only
     adds what the names cannot say (emg_fs, channels, notes).
  1. manifest.json in the ZIP
  2. a folder whose name holds a datetime and an id      20261013_153000_P01/emg.csv
  3. the file name holds a datetime and an id            20261013_1530_P01_emg.csv
  4. the upload form (datetime + subject id), then the ZIP's own name
"""
import json
import re
from datetime import datetime
from pathlib import PurePosixPath
from zoneinfo import ZoneInfo

import config

VIDEO_EXT = {".mp4", ".mov", ".avi", ".mkv", ".m4v", ".webm", ".mts", ".wmv"}
TABLE_EXT = {".csv", ".txt", ".tsv"}
KIND_WORDS = {
    "emg": ["emg", "trigno", "delsys", "semg"],
    "resistance": ["resistance", "resist", "pedal", "crank", "torque", "trainer", "power", "load", "force"],
    "video": ["video", "gopro", "camera", "cam"],
}
_NOISE = {"raw", "data", "file", "rec", "record", "session", "trial", "proxy", "export", "csv"}

_DATE = re.compile(r"(?<!\d)(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")
_TIME = re.compile(r"^[-_T. ]?(\d{2})[-_:.h]?(\d{2})(?:[-_:.m]?(\d{2}))?(?!\d)")


def parse_datetime(text):
    """-> (datetime with zone, span) or (None, None). Accepts 20261013, 2026-10-13,
    20261013_1530, 20261013_153000, 2026-10-13T15-30-00, ISO strings."""
    text = str(text).strip()
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(config.TIMEZONE))
        return dt, (0, len(text))
    except ValueError:
        pass
    for m in _DATE.finditer(text):
        y, mo, d = map(int, m.groups())
        hh = mm = ss = 0
        end = m.end()
        t = _TIME.match(text[end:])
        if t and int(t.group(1)) < 24 and int(t.group(2)) < 60:
            hh, mm = int(t.group(1)), int(t.group(2))
            ss = int(t.group(3)) if t.group(3) and int(t.group(3)) < 60 else 0
            end += t.end() if t.group(3) and int(t.group(3)) < 60 else t.end(2)
        try:
            return datetime(y, mo, d, hh, mm, ss, tzinfo=ZoneInfo(config.TIMEZONE)), (m.start(), end)
        except ValueError:
            continue
    return None, None


def clean_id(text):
    s = re.sub(r"[^A-Za-z0-9]", "", str(text or ""))
    return s.upper()[:32] or None


def parse_key(name):
    """'20261013_1530_P01_emg' -> (datetime, 'P01') ; id may come before or after."""
    dt, span = parse_datetime_in_name(name)
    if not dt:
        return None, None
    rest = name[:span[0]] + " " + name[span[1]:]
    for tok in re.split(r"[^A-Za-z0-9]+", rest):
        low = tok.lower()
        if not tok or low in _NOISE or any(low == w or low.startswith(w) for ws in KIND_WORDS.values() for w in ws):
            continue
        return dt, clean_id(tok)
    return dt, None


def parse_datetime_in_name(name):
    for m in _DATE.finditer(name):
        dt, span = parse_datetime(name[m.start():])
        if dt:
            return dt, (m.start() + span[0], m.start() + span[1])
    return None, None


def make_key(dt, subject):
    return f"{dt.astimezone(ZoneInfo(config.TIMEZONE)):%Y%m%d_%H%M%S}_{subject}"


def view_of(path):
    """Which way a camera looks, from the file name: side | front | rear | None.
    ('font' is accepted as a slip of the pen for 'front'.)"""
    stem = PurePosixPath(path).stem.lower()
    if "side" in stem or "lateral" in stem:
        return "side"
    if "front" in stem or re.search(r"(^|[^a-z])font([^a-z]|$)", stem):
        return "front"
    if "rear" in stem or "back" in stem:
        return "rear"
    return None


def kind_by_name(path):
    p = PurePosixPath(path)
    ext = p.suffix.lower()
    if ext in VIDEO_EXT:
        return "video"
    if ext not in TABLE_EXT:
        return "other"
    stem = p.stem.lower()
    for kind in ("emg", "resistance"):
        if any(w in stem for w in KIND_WORDS[kind]):
            return kind
    return None          # a table: decided later from its header


_MAN_TOKEN = re.compile(r'''"(?:\\.|[^"\\])*"|//[^\n]*|\#[^\n]*|/\*.*?\*/|(?<![\w.+-])[A-Za-z_]+|,(?=\s*[}\]])''', re.S)


def load_manifest(text):
    """manifest.json -> dict. Hand-written manifests often carry things JSON does not
    allow: comments (// # /* */), a note such as 'optional' after a value, a comma
    before the closing bracket. Those are removed; anything else gets a plain message."""
    text = text.lstrip("\ufeff")
    try:
        man = json.loads(text)
    except json.JSONDecodeError:
        def keep(m):
            tok = m.group(0)
            if tok.startswith('"') or tok in ("true", "false", "null"):
                return tok
            if tok in ("Infinity", "NaN"):
                return "null"
            return ""
        try:
            man = json.loads(_MAN_TOKEN.sub(keep, text))
        except json.JSONDecodeError as e:
            raise ValueError(
                f"manifest.json is not valid JSON (line {e.lineno}, column {e.colno}: {e.msg}). "
                "Keys and text values need double quotes, entries are separated by commas, "
                "and nothing else may follow a value.") from None
    if isinstance(man, list):
        man = {"records": man}
    if not isinstance(man, dict):
        raise ValueError("manifest.json must be an object: { \"datetime\": ..., \"subject_id\": ... }.")
    return man


def assign(names, manifest_text=None, form_dt=None, form_subject=None, zip_name=""):
    """names: file paths inside the ZIP.
    -> {record_key: {"datetime", "subject", "source", "notes", "files": {path: kind or None}}}
    Raises ValueError with a message for the user when a file has no record."""
    records = {}
    left = [n for n in names if PurePosixPath(n).name.lower() != "manifest.json"]

    def rec(dt, subject, source, notes=None):
        key = make_key(dt, subject)
        return records.setdefault(key, {"datetime": dt, "subject": subject, "source": source,
                                        "notes": notes, "files": {}})

    # 0. data files that carry id and date in their own names
    named = {n: parse_key(PurePosixPath(n).stem) for n in left}
    named = {n: v for n, v in named.items() if v[0] and v[1]}
    if any(PurePosixPath(n).suffix.lower() in TABLE_EXT for n in named):
        for n, (dt, subject) in named.items():
            r = rec(dt, subject, "filename")
            r["date_only"] = (dt.hour, dt.minute, dt.second) == (0, 0, 0)
            r["files"][n] = kind_by_name(n)
            left.remove(n)
        if len(records) == 1:
            r = next(iter(records.values()))
            for n in list(left):                     # videos and anything else in the ZIP join it,
                other = False                        # unless their folder is named for another day
                for folder in PurePosixPath(n).parts[:-1]:
                    fdt, fsub = parse_key(folder)
                    other |= bool(fdt and fsub and fdt.date() != r["datetime"].date())
                if not other:
                    r["files"][n] = kind_by_name(n)
                    left.remove(n)
            if manifest_text:
                try:
                    man = load_manifest(manifest_text)
                    e = (man.get("records") or [man])[0]
                    for k in ("emg_fs", "channels"):
                        if e.get(k) is not None:
                            r[k] = e[k]
                    r["notes"] = e.get("notes")
                    mdt, _ = parse_datetime(e.get("datetime") or e.get("recorded_at") or "")
                    msub = clean_id(e.get("subject_id") or e.get("id") or e.get("subject"))
                    unused = [w for w, bad in (("datetime", mdt and mdt.date() != r["datetime"].date()),
                                               ("subject_id", msub and msub != r["subject"]),
                                               ("video_offset_s", e.get("video_offset_s") is not None),
                                               ("res_offset_s", e.get("res_offset_s") is not None)) if bad]
                    if unused:
                        r["manifest_unused"] = unused
                except ValueError:
                    r["manifest_unused"] = ["the whole file (it could not be read)"]
                manifest_text = None
            if not left:
                return records
        else:
            manifest_text = None    # several records named by their files: one manifest cannot describe them

    # 1. manifest
    if manifest_text:
        man = load_manifest(manifest_text)
        entries = man.get("records") or [man]
        for e in entries:
            dt, _ = parse_datetime(e.get("datetime") or e.get("recorded_at") or "")
            subject = clean_id(e.get("subject_id") or e.get("id") or e.get("subject"))
            if not dt or not subject:
                raise ValueError("manifest.json: every record needs \"datetime\" and \"subject_id\".")
            r = rec(dt, subject, "manifest", e.get("notes"))
            for k in ("emg_fs", "video_offset_s", "res_offset_s", "channels"):
                if e.get(k) is not None:
                    r[k] = e[k]
            files = e.get("files")
            folder = (e.get("folder") or "").strip("/")
            if isinstance(files, dict):          # {"emg": "a.csv", "video": ["v.mp4"]}
                for kind, vals in files.items():
                    for v in ([vals] if isinstance(vals, str) else vals):
                        hit = [n for n in left if n == v or n.endswith("/" + v)]
                        if not hit:
                            raise ValueError(f"manifest.json names '{v}', which is not in the ZIP.")
                        r["files"][hit[0]] = kind if kind in ("emg", "resistance", "video") else "other"
                        left.remove(hit[0])
            elif folder:
                for n in [n for n in left if n.startswith(folder + "/")]:
                    r["files"][n] = kind_by_name(n)
                    left.remove(n)
            elif len(entries) == 1:              # single record: every file belongs to it
                for n in list(left):
                    r["files"][n] = kind_by_name(n)
                left = []

    # 2. folder names, 3. file names
    for n in list(left):
        parts = PurePosixPath(n).parts
        found = None
        for folder in reversed(parts[:-1]):
            dt, subject = parse_key(folder)
            if dt and subject:
                found = (dt, subject, "folder")
                break
        if not found:
            dt, subject = parse_key(PurePosixPath(n).stem)
            if dt and subject:
                found = (dt, subject, "filename")
        if found:
            rec(*found)["files"][n] = kind_by_name(n)
            left.remove(n)

    # 4. the form, the ZIP name, or - if exactly one record was found - that record
    if left:
        dt = subject = None
        source = "form"
        if form_dt and form_subject:
            dt, _ = parse_datetime(form_dt)
            subject = clean_id(form_subject)
        if not (dt and subject):
            zdt, zsub = parse_key(PurePosixPath(zip_name).stem)
            # the form may supply the half the ZIP name lacks
            dt = dt or (parse_datetime(form_dt)[0] if form_dt else None) or zdt
            subject = subject or clean_id(form_subject) or zsub
            source = "zipname" if (zdt and zsub) else "form"
        if dt and subject:
            r = rec(dt, subject, source)
        elif len(records) == 1:
            r = next(iter(records.values()))
        else:
            raise ValueError(
                "Cannot tell which record these files belong to: " + ", ".join(left[:5])
                + (" ..." if len(left) > 5 else "")
                + ". Give a datetime and subject id on the upload form, add a manifest.json, "
                  "or put them in the folder or file names (e.g. 20261013_1530_P01_emg.csv).")
        for n in left:
            r["files"][n] = kind_by_name(n)
    return records
