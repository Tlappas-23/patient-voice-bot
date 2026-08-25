"""Environment-driven configuration shared by every module."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent

# --- Twilio -----------------------------------------------------------------
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_FROM_NUMBER = os.getenv("TWILIO_FROM_NUMBER", "")

# The assessment test line. All calls must go here and nowhere else.
ASSESSMENT_NUMBER = "+18054398008"
TARGET_NUMBER = os.getenv("TARGET_NUMBER", ASSESSMENT_NUMBER)

# --- OpenAI Realtime (the patient's voice + brain) --------------------------
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
REALTIME_MODEL = os.getenv("REALTIME_MODEL", "gpt-realtime-2.1")

# --- Server / tunnel --------------------------------------------------------
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
PORT = int(os.getenv("PORT", "5050"))

# --- Call pacing / cost guardrails ------------------------------------------
# At SOFT_WRAP_SECONDS the bot is nudged to wrap up politely; at
# MAX_CALL_SECONDS we hang up regardless. Twilio's own time_limit is set a
# little above MAX_CALL_SECONDS as a final backstop.
SOFT_WRAP_SECONDS = int(os.getenv("SOFT_WRAP_SECONDS", "210"))
MAX_CALL_SECONDS = int(os.getenv("MAX_CALL_SECONDS", "300"))

# --- Paths ------------------------------------------------------------------
SCENARIOS_DIR = ROOT / "scenarios"
RECORDINGS_DIR = ROOT / "calls" / "recordings"
TRANSCRIPTS_DIR = ROOT / "calls" / "transcripts"
CALL_LOG_PATH = ROOT / "calls" / "call_log.json"


def validate() -> None:
    """Fail fast with a readable message if required settings are missing."""
    missing = [
        name
        for name, value in [
            ("TWILIO_ACCOUNT_SID", TWILIO_ACCOUNT_SID),
            ("TWILIO_AUTH_TOKEN", TWILIO_AUTH_TOKEN),
            ("TWILIO_FROM_NUMBER", TWILIO_FROM_NUMBER),
            ("OPENAI_API_KEY", OPENAI_API_KEY),
            ("PUBLIC_BASE_URL", PUBLIC_BASE_URL),
        ]
        if not value or value.startswith("PASTE_ME")
    ]
    if missing:
        raise SystemExit(
            "Missing required environment variables (see .env.example): " + ", ".join(missing)
        )

    # Hard guard: this project may only ever dial the assessment test line.
    if TARGET_NUMBER != ASSESSMENT_NUMBER and os.getenv("ALLOW_CUSTOM_TARGET") != "1":
        raise SystemExit(
            f"TARGET_NUMBER is {TARGET_NUMBER}, but the assessment only permits "
            f"{ASSESSMENT_NUMBER}. Refusing to place calls."
        )
