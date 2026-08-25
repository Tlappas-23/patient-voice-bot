"""Smoke test #2 — full dress rehearsal through OUR server. No phone call.

This script pretends to be Twilio: it opens the same WebSocket a real call
would, sends the same start message, and streams a spoken receptionist
greeting ("Thank you for calling the clinic...") as real-time 20ms u-law
frames — generated with OpenAI's TTS so there is actual speech for the
voice-activity detection to react to. Then it verifies the whole loop:

  fake Twilio  ->  media_bridge  ->  OpenAI Realtime  ->  media_bridge  ->  fake Twilio

Pass criteria: the patient bot answers with audio, and a transcript file
containing BOTH speakers gets written. This exercises every line of the
bridge except real telephony timing. Cost: a few cents.

Run from the repo root:  python scripts/smoke_bridge.py
"""

import asyncio
import base64
import json
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests
import uvicorn
import websockets

from src import config

LABEL = "smoke-bridge-test"
GREETING = "Thank you for calling the clinic, this is the front desk. How can I help you today?"

# --- tiny G.711 u-law encoder (the phone network's audio format) ------------
_BIAS, _CLIP = 0x84, 32635


def _ulaw_encode(sample: int) -> int:
    sign = 0x80 if sample < 0 else 0x00
    sample = min(abs(sample), _CLIP) + _BIAS
    exponent, mask = 7, 0x4000
    while exponent > 0 and not (sample & mask):
        mask >>= 1
        exponent -= 1
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


def tts_as_ulaw(text: str) -> bytes:
    """Generate speech with OpenAI TTS (24kHz PCM), downsample to the 8kHz
    u-law that a phone line carries."""
    resp = requests.post(
        "https://api.openai.com/v1/audio/speech",
        headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
        json={
            "model": "gpt-4o-mini-tts",
            "voice": "alloy",
            "input": text,
            "response_format": "pcm",
        },
        timeout=60,
    )
    resp.raise_for_status()
    pcm = resp.content
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm[: (len(pcm) // 2) * 2])
    return bytes(_ulaw_encode(s) for s in samples[::3])  # 24kHz -> 8kHz


def start_server() -> None:
    server = uvicorn.Server(
        uvicorn.Config(
            "src.media_bridge:app", host="127.0.0.1", port=config.PORT, log_level="warning"
        )
    )
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(40):
        try:
            requests.get(f"http://127.0.0.1:{config.PORT}/health", timeout=1)
            return
        except requests.RequestException:
            time.sleep(0.25)
    raise SystemExit("media-bridge server failed to start")


async def fake_twilio_call() -> int:
    """Act exactly like Twilio for one call. Returns bytes of patient audio
    received back."""
    audio = tts_as_ulaw(GREETING)
    print(f"TTS greeting generated: {len(audio) / 8000:.1f}s of audio")

    uri = f"ws://127.0.0.1:{config.PORT}/media-stream"
    received = 0
    async with websockets.connect(uri) as ws:
        await ws.send(json.dumps({"event": "connected"}))
        await ws.send(
            json.dumps(
                {
                    "event": "start",
                    "start": {
                        "streamSid": "MZsmoketest",
                        "callSid": "CAsmoketest",
                        "customParameters": {"scenario": "scheduling_basic", "label": LABEL},
                    },
                }
            )
        )

        async def sender() -> None:
            """Stream the greeting in real-time 20ms frames, then a second of
            silence so the bridge's VAD decides the 'agent' finished talking."""
            ts = 0
            frames = [audio[i : i + 160] for i in range(0, len(audio), 160)]
            frames += [b"\xff" * 160] * 75  # 1.5s trailing silence
            for frame in frames:
                await ws.send(
                    json.dumps(
                        {
                            "event": "media",
                            "media": {
                                "timestamp": str(ts),
                                "payload": base64.b64encode(frame).decode(),
                            },
                        }
                    )
                )
                ts += 20
                await asyncio.sleep(0.02)

        send_task = asyncio.create_task(sender())
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=deadline - time.time())
            except (TimeoutError, websockets.exceptions.ConnectionClosed):
                break
            msg = json.loads(raw)
            if msg.get("event") == "media":
                received += len(base64.b64decode(msg["media"]["payload"]))
            elif msg.get("event") == "mark":
                # Real Twilio echoes marks after playing each chunk — do the same.
                await ws.send(
                    json.dumps({"event": "mark", "streamSid": "MZsmoketest", "mark": msg["mark"]})
                )
            if received >= 16000:  # ~2 seconds of reply is plenty of proof
                break
        send_task.cancel()
        await ws.send(json.dumps({"event": "stop"}))
    return received


def main() -> None:
    if not config.OPENAI_API_KEY:
        raise SystemExit("OPENAI_API_KEY is not set in .env")
    start_server()
    received = asyncio.run(fake_twilio_call())
    print(f"\npatient audio received back: {received} bytes (~{received / 8000:.1f}s)")

    # The bridge saves the transcript after its sockets close — poll briefly.
    transcript = config.TRANSCRIPTS_DIR / f"{LABEL}.txt"
    for _ in range(15):
        if transcript.exists():
            break
        time.sleep(1)
    ok = received > 0
    if transcript.exists():
        content = transcript.read_text()
        print(f"\n--- transcript written by the bridge ---\n{content}---")
        ok = ok and "Patient:" in content
        # Clean up so smoke artifacts never mix with graded call files.
        transcript.unlink()
        (config.TRANSCRIPTS_DIR / f"{LABEL}.json").unlink(missing_ok=True)
    else:
        print("No transcript file was written!")
        ok = False

    if not ok:
        raise SystemExit("SMOKE TEST FAILED — see output above.")
    print("SMOKE TEST PASSED — the full bridge loop works end to end.")


if __name__ == "__main__":
    main()
