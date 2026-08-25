"""Re-download any recordings missing from calls/recordings/.

Useful if a download failed mid-run — reads calls/call_log.json for the
label ↔ call SID mapping and fetches whatever isn't on disk yet.

Run from the repo root:  python scripts/fetch_recordings.py
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config
from src.call_manager import CallManager


def main() -> None:
    if not config.CALL_LOG_PATH.exists():
        raise SystemExit("No calls/call_log.json yet — run some calls first.")
    entries = json.loads(config.CALL_LOG_PATH.read_text())
    cm = CallManager()
    for entry in entries:
        label = entry["label"]
        path = config.RECORDINGS_DIR / f"{label}.mp3"
        if path.exists():
            continue
        print(f"Fetching {label} ({entry['call_sid']}) ...")
        result = cm.download_recording(entry["call_sid"], label, timeout=30)
        print(f"  -> {result or 'still not available'}")


if __name__ == "__main__":
    main()
