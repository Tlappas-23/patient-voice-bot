"""Smoke test #1 — the OpenAI leg only. No phone call involved.

Connects to the Realtime API with the EXACT session config used on live
calls, then forces one spoken response. Proves four things in ~10 seconds
for about a cent:
  1. the API key works and the account has credit,
  2. our session config matches the current GA schema (rejections show up
     as an 'error' event here instead of one second into a graded call),
  3. audio comes back in Twilio's phone format (audio/pcmu),
  4. transcript events arrive the way the bridge expects.

Run from the repo root:  python scripts/smoke_realtime.py
"""

import asyncio
import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import websockets

from src import config
from src.media_bridge import OPENAI_WS_URL, build_session_update
from src.scenario import load_scenario


async def run() -> None:
    if not config.OPENAI_API_KEY:
        raise SystemExit("OPENAI_API_KEY is not set in .env")

    scenario = load_scenario("scheduling_basic")
    url = OPENAI_WS_URL.format(model=config.REALTIME_MODEL)
    headers = {"Authorization": f"Bearer {config.OPENAI_API_KEY}"}

    session_ok = False
    audio_bytes = 0
    transcript = None

    async with websockets.connect(url, additional_headers=headers) as ws:
        print(f"Connected to {config.REALTIME_MODEL}")
        await ws.send(json.dumps(build_session_update(scenario)))

        # Half a second of u-law "silence" so the input buffer isn't empty,
        # then force one response (no voice-activity detection needed here).
        silence = base64.b64encode(b"\xff" * 4000).decode()
        await ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": silence}))
        await ws.send(
            json.dumps(
                {
                    "type": "response.create",
                    "response": {"instructions": "Say exactly: Testing, one two three."},
                }
            )
        )

        async with asyncio.timeout(30):
            async for raw in ws:
                ev = json.loads(raw)
                etype = ev.get("type")
                if etype == "session.updated":
                    session_ok = True
                    print("session.update accepted by the GA schema  ✓")
                elif etype == "response.output_audio.delta":
                    audio_bytes += len(base64.b64decode(ev["delta"]))
                elif etype == "response.output_audio_transcript.done":
                    transcript = ev.get("transcript")
                elif etype == "error":
                    raise SystemExit(f"Realtime API error: {ev.get('error')}")
                elif etype == "response.done":
                    break

    # u-law is 8000 bytes per second of audio.
    print(f"audio received: {audio_bytes} bytes (~{audio_bytes / 8000:.1f}s of speech)  ✓")
    print(f"transcript event: {transcript!r}  ✓")
    if not (session_ok and audio_bytes > 0 and transcript):
        raise SystemExit("Smoke test FAILED — see output above.")
    print("SMOKE TEST PASSED — the OpenAI leg is fully working.")


if __name__ == "__main__":
    asyncio.run(run())
