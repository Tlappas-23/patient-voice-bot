# Patient Voice Bot

An automated voice bot that calls Pretty Good AI's test line (+1-805-439-8008),
role-plays realistic patient scenarios against their AI phone agent, records
and transcribes both sides of every call, and documents the bugs it finds.

## How it works (short version)

Twilio places an outbound call to the test line and opens a bidirectional
Media Stream (WebSocket) into a local FastAPI server. The server bridges raw
G.711 μ-law audio between Twilio and the OpenAI Realtime API
(`gpt-realtime-2.1`), which plays the "patient" using a per-scenario persona
prompt loaded from `scenarios/*.yaml`. Twilio dual-channel recording captures
both sides as stereo MP3; transcripts come from Realtime API transcription
events, timestamped so the bug report can cite exact moments. Full reasoning
in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Setup

1. **Python 3.11+**
   ```bash
   python -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. **Twilio**: create an account, add ~$5 credit (trial accounts can't call
   unverified numbers), and buy one phone number. That number is the single
   caller ID for every test call — it's what gets submitted with the form.
3. **API keys**: copy `.env.example` to `.env` and fill in Twilio credentials,
   your Twilio number, and `OPENAI_API_KEY`.
4. **Tunnel**: Twilio must reach the local server, so start ngrok and put the
   URL it prints into `.env` as `PUBLIC_BASE_URL`:
   ```bash
   ngrok http 5050
   ```

## Run

```bash
python -m src.main --list                        # see available scenarios
python -m src.main --scenario scheduling_basic   # one call
python -m src.main --all                         # the full 16-scenario suite
```

The runner starts the media-bridge server itself, verifies the ngrok tunnel,
then places calls one at a time, printing the live transcript as each side
speaks. Per call it saves:

- `calls/recordings/call-NN-<scenario>.mp3` — stereo (agent left, patient right)
- `calls/transcripts/call-NN-<scenario>.txt` (+ `.json`) — timestamped, both sides
- `calls/call_log.json` — label ↔ Twilio call SID index

`scripts/fetch_recordings.py` re-downloads any recording that failed to fetch.

## Smoke tests (no phone call, ~a cent each)

Run these before dialing to verify everything short of real telephony:

```bash
python scripts/smoke_realtime.py   # OpenAI leg: auth, billing, GA schema, pcmu audio
python scripts/smoke_bridge.py     # full loop: fake Twilio -> bridge -> OpenAI -> back
```

The second one streams a TTS-spoken receptionist greeting into the bridge
exactly like a live call and checks that the patient bot answers in
character and that a two-speaker transcript gets written.

## Safety rails

- The code refuses to dial anything except the assessment test line
  (+1-805-439-8008).
- Calls are nudged to wrap up at 3½ minutes and hard-capped at 5, both
  locally and via Twilio's own `time_limit`.

## Cost

Roughly $0.10–0.15 per conversation-minute across Twilio (~$0.014/min) and
`gpt-realtime-2.1` audio tokens (~$0.02/min heard, ~$0.08/min spoken). The
16-call suite in `calls/` (≈42 minutes of conversation) landed around $4–6,
well under the $20 cap.

## Deliverables map

- Working code: `src/`, scenarios in `scenarios/`
- Architecture doc: `docs/ARCHITECTURE.md`
- Bug report: `docs/BUG_REPORT.md`
- Recordings + transcripts: `calls/`
- Video walkthroughs: `videos/` — [the test suite running real calls](<videos/Automated Voice Bot Testing Real Calls.mp4>)
  and [debugging a silent call with AI](<videos/How AI Debugged a Phone Call Turn.mp4>)
