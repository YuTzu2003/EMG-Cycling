"""Settings. Every value can be overridden with an environment variable."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

PG_DSN = os.environ.get("EMGDS_PG_DSN", "postgresql://emg:emg_password@localhost:5432/emg_datastore")
PG_RO_DSN = os.environ.get("EMGDS_PG_RO_DSN", "postgresql://emg_ro:emg_ro_password@localhost:5432/emg_datastore")
REDIS_URL = os.environ.get("EMGDS_REDIS_URL", "redis://localhost:6379/0")
STORAGE_DIR = Path(os.environ.get("EMGDS_STORAGE", BASE_DIR / "storage"))
HOST = os.environ.get("EMGDS_HOST", "0.0.0.0")       # 0.0.0.0 to serve the LAN
PORT = int(os.environ.get("EMGDS_PORT", "51006"))
TIMEZONE = os.environ.get("EMGDS_TZ", "Asia/Taipei")    # zone of datetimes in names
DEFAULT_EMG_FS = float(os.environ.get("EMGDS_EMG_FS", "2000"))  # used if the file has no time column
MAINS_HZ = float(os.environ.get("EMGDS_MAINS_HZ", "60"))        # Taiwan: 60 Hz

# Crank position [deg, 0 = right pedal at the top] at which the pedal power meter marks a turn.
# It is a property of the meter and how it is mounted. The platform learns it from recordings
# in which the video could be placed on the pedal data beyond doubt, and uses it for recordings
# where that is not possible (few turns at a steady cadence). This value is only the fallback
# before any such recording is in the database: 253 was measured on the lab bike on 2026-12-04.
# Set EMGDS_METER_MARK_DEG=none to switch the fallback off.
_mark = os.environ.get("EMGDS_METER_MARK_DEG", "253")
METER_MARK_DEG = None if _mark.strip().lower() in ("", "none") else float(_mark)

# How long after the recording program's time zero the main (side) camera starts recording, when
# the program starts the cameras itself. Learned from recordings placed beyond doubt; this value
# is the fallback before any such recording is in the database (0.770 and 0.740 s were measured
# on 2026-12-04). It is used when the crank turns alone cannot place the video, and is more
# exact than the power meter's mark, whose turn times are coarse at low cadence.
# Set EMGDS_CAMERA_START_S=none if the cameras are started by hand.
_cam = os.environ.get("EMGDS_CAMERA_START_S", "0.755")
CAMERA_START_S = None if _cam.strip().lower() in ("", "none") else float(_cam)

# EMG feature windows
FEATURE_WINDOW_S = 0.250
FEATURE_STEP_S = 0.050

# A browser-friendly H.264 copy is made (needs ffmpeg) when the video is not
# H.264/MP4, is taller than this, or is bigger than this.
PROXY_MAX_HEIGHT = 720
PROXY_MAX_MB = 200
PROXY_HEIGHT = 540

COMPRESS_EMG = os.environ.get("EMGDS_COMPRESS", "1") == "1"   # compress raw EMG after loading

# Sign-in. The key that signs the sign-in cookie is made on the first start and kept in secret.key
# (or give one in EMGDS_SECRET). Deleting the file signs everybody out; it does not touch the accounts.
SECRET = os.environ.get("EMGDS_SECRET", "")
SECRET_FILE = BASE_DIR / "secret.key"
SESSION_HOURS = float(os.environ.get("EMGDS_SESSION_HOURS", "12"))   # signed out after this long without a request

REDIS_PREFIX = "emgds:"
CACHE_TTL_S = 3600
SQL_TIMEOUT_MS = 15000
SQL_MAX_ROWS = 2000
