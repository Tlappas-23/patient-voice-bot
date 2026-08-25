"""CLI entrypoint — the single command that runs everything.

What one call looks like end to end:
1. Start the media-bridge server (in the background of this process).
2. Check the ngrok tunnel is actually reachable — fail fast if not.
3. Tell Twilio to dial the assessment line, with recording on.
4. While the call runs, the live transcript prints to the terminal.
5. When it ends: download the stereo MP3 and wait for the transcript file.

Usage:
    python -m src.main --list
    python -m src.main --scenario scheduling_basic
    python -m src.main --all
"""

import argparse
import json
import sys
import threading
import time

import requests
import uvicorn

from . import config
from .call_manager import CallManager
from .scenario import list_scenario_ids, load_scenario


def start_server() -> None:
    """Run the FastAPI media bridge in a background thread and wait until
    it answers on /health."""
    server = uvicorn.Server(
        uvicorn.Config(
            "src.media_bridge:app", host="0.0.0.0", port=config.PORT, log_level="warning"
        )
    )
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(40):
        try:
            requests.get(f"http://127.0.0.1:{config.PORT}/health", timeout=1)
            return
        except requests.RequestException:
            time.sleep(0.25)
    raise SystemExit("Local media-bridge server failed to start.")


def check_tunnel() -> None:
    """Confirm the public ngrok URL reaches our local server BEFORE dialing —
    otherwise the call would connect to dead air."""
    try:
        resp = requests.get(
            f"{config.PUBLIC_BASE_URL}/health",
            headers={"ngrok-skip-browser-warning": "1"},
            timeout=8,
        )
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise SystemExit(
            f"PUBLIC_BASE_URL ({config.PUBLIC_BASE_URL}) is not reaching the local "
            f"server — is ngrok running and the URL in .env current? ({exc})"
        ) from exc


# calls/call_log.json remembers every call we've placed (label, scenario,
# Twilio call SID, file paths) — it's how call numbering continues across
# runs and how scripts/fetch_recordings.py can re-download audio later.


def load_call_log() -> list:
    if config.CALL_LOG_PATH.exists():
        return json.loads(config.CALL_LOG_PATH.read_text())
    return []


def save_call_log(entries: list) -> None:
    config.CALL_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.CALL_LOG_PATH.write_text(json.dumps(entries, indent=2))


def wait_for_file(path, timeout: int = 25) -> bool:
    """The bridge writes the transcript right after the call ends — give it
    a moment to appear before moving on."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            return True
        time.sleep(1)
    return False


def run_call(cm: CallManager, scenario_id: str, index: int) -> dict:
    scenario = load_scenario(scenario_id)
    label = f"call-{index:02d}-{scenario_id}"
    print(f"\n=== {label}: {scenario.name} ===")
    print(f"Dialing {config.TARGET_NUMBER} ...")

    call_sid = cm.place_call(scenario_id, label)
    entry = {"label": label, "scenario": scenario_id, "call_sid": call_sid}
    log = load_call_log()
    log.append(entry)
    save_call_log(log)

    status = cm.wait_for_completion(call_sid)
    entry["status"] = status
    print(f"Call ended with status: {status}")

    transcript_path = config.TRANSCRIPTS_DIR / f"{label}.txt"
    if wait_for_file(transcript_path):
        entry["transcript"] = str(transcript_path)
    else:
        print("Warning: no transcript file appeared for this call.")

    print("Fetching recording ...")
    recording = cm.download_recording(call_sid, label)
    entry["recording"] = recording
    print(f"Recording: {recording or 'NOT AVAILABLE'}")

    log = load_call_log()
    log[-1] = entry
    save_call_log(log)
    return entry


def main() -> None:
    parser = argparse.ArgumentParser(description="Patient voice bot test runner")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="List available scenarios")
    group.add_argument("--scenario", help="Run a single scenario by id")
    group.add_argument("--all", action="store_true", help="Run every scenario in sequence")
    args = parser.parse_args()

    if args.list:
        for sid in list_scenario_ids():
            sc = load_scenario(sid)
            print(f"{sid:24s} {sc.name}")
        return

    config.validate()
    scenario_ids = list_scenario_ids() if args.all else [args.scenario]
    for sid in scenario_ids:
        load_scenario(sid)  # fail fast on typos before any call is placed

    start_server()
    check_tunnel()

    cm = CallManager()
    start_index = len(load_call_log()) + 1
    results = []
    for offset, sid in enumerate(scenario_ids):
        # One bad call shouldn't sink the rest of the suite.
        try:
            results.append(run_call(cm, sid, start_index + offset))
        except Exception as exc:
            print(f"!! {sid} failed: {exc}")
            results.append({"label": f"call-{start_index + offset:02d}-{sid}", "status": "error"})
        if offset < len(scenario_ids) - 1:
            time.sleep(8)  # brief gap so calls stay clearly separated

    print("\n=== Run summary ===")
    for r in results:
        ok = "✓" if r.get("recording") and r.get("transcript") else "✗"
        print(f"{ok} {r['label']:40s} status={r.get('status')}")


if __name__ == "__main__":
    sys.exit(main())
