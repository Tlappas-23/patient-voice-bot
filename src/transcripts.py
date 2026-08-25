"""Transcript capture for a single call.

Entries arrive from Realtime API events (the agent's speech via input audio
transcription, the patient bot's speech via output transcript events) tagged
with the Twilio media-stream timestamp so bug reports can cite exact moments.
"""

import json
from datetime import UTC, datetime

from . import config


def fmt_ms(ms: int) -> str:
    seconds = max(0, ms) // 1000
    return f"{seconds // 60}:{seconds % 60:02d}"


class TranscriptLogger:
    def __init__(self, label: str, scenario_id: str):
        self.label = label
        self.scenario_id = scenario_id
        self.started_at = datetime.now(UTC)
        self.entries = []

    def add(self, speaker: str, text: str, ms: int) -> None:
        text = (text or "").strip()
        if not text:
            return
        self.entries.append({"ms": ms, "speaker": speaker, "text": text})
        print(f"  [{fmt_ms(ms)}] {speaker}: {text}", flush=True)

    def save(self) -> str:
        """Write .txt (human-readable) and .json (structured) transcripts."""
        config.TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        entries = sorted(self.entries, key=lambda e: e["ms"])
        duration = fmt_ms(entries[-1]["ms"]) if entries else "0:00"

        txt_path = config.TRANSCRIPTS_DIR / f"{self.label}.txt"
        with open(txt_path, "w") as f:
            f.write(f"Call: {self.label}\n")
            f.write(f"Scenario: {self.scenario_id}\n")
            f.write(f"Date: {self.started_at.strftime('%Y-%m-%d %H:%M UTC')}\n")
            f.write(f"Approx duration: {duration}\n")
            f.write("Patient = our test bot (caller) | Agent = Pretty Good AI's system\n\n")
            for e in entries:
                f.write(f"[{fmt_ms(e['ms'])}] {e['speaker']}: {e['text']}\n")

        json_path = config.TRANSCRIPTS_DIR / f"{self.label}.json"
        with open(json_path, "w") as f:
            json.dump(
                {
                    "label": self.label,
                    "scenario": self.scenario_id,
                    "started_at": self.started_at.isoformat(),
                    "entries": entries,
                },
                f,
                indent=2,
            )
        return str(txt_path)
