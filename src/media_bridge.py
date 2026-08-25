"""The audio bridge — the heart of the voice bot.

What happens here, in plain terms:

1. Twilio dials the test line. Once the call connects, Twilio opens a
   WebSocket to this server and starts sending us the agent's voice as
   small audio chunks (8kHz G.711 u-law, ~50 chunks/second).
2. We open a second WebSocket to the OpenAI Realtime API and configure it
   with the patient persona for this call's scenario.
3. From then on we're a relay: agent audio goes to OpenAI untouched, and
   the patient's spoken replies stream back to Twilio. Both sides use the
   same audio format (audio/pcmu), so no conversion is ever needed —
   that keeps latency low, which is what makes the conversation feel real.
4. Along the way we collect transcripts of both speakers, handle the agent
   interrupting the patient mid-sentence (barge-in), and hang up gracefully
   when the patient bot decides the conversation is done.
"""

import asyncio
import json
import logging
import traceback

import websockets
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from twilio.rest import Client as TwilioClient

from . import config
from .scenario import Scenario, build_instructions, load_scenario
from .transcripts import TranscriptLogger, fmt_ms

logging.basicConfig(level=logging.INFO, format="%(message)s")
# The Twilio SDK logs every HTTP request at INFO — keep the console readable.
logging.getLogger("twilio").setLevel(logging.WARNING)
log = logging.getLogger("bridge")

app = FastAPI()

OPENAI_WS_URL = "wss://api.openai.com/v1/realtime?model={model}"

# A "tool" the patient bot can call to hang up the phone itself. Without
# this, calls would only ever end by timeout, which sounds unnatural.
END_CALL_TOOL = {
    "type": "function",
    "name": "end_call",
    "description": (
        "Hang up the phone. Call this ONLY when the conversation is truly "
        "over: you have confirmed any final details, said your goodbye out "
        "loud, and have nothing pending. NEVER call this in a turn where you "
        "are still asking a question or waiting for the agent to confirm "
        "something — finish that exchange first, say goodbye, then call this."
    ),
    "parameters": {
        "type": "object",
        "properties": {"reason": {"type": "string", "description": "Why the call is ending."}},
        "required": [],
    },
}

# Injected if a call runs long, so it ends politely instead of mid-sentence.
WRAP_UP_NUDGE = (
    "The call has gone on long enough. Politely finish the current topic in "
    "one or two short turns, thank the agent, say goodbye, and then call the "
    "end_call function."
)


def build_session_update(scenario: Scenario) -> dict:
    """Build the one big config message that tells the Realtime API how to
    behave for this call: the persona script, phone-quality audio in and out,
    when to take its turn (voice activity detection), and the hang-up tool.

    Kept as a standalone function so scripts/smoke_realtime.py can verify the
    exact same config against the live API without placing a phone call.
    """
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "output_modalities": ["audio"],
            "instructions": build_instructions(scenario),
            "audio": {
                "input": {
                    # Twilio's native phone format — no transcoding needed.
                    "format": {"type": "audio/pcmu"},
                    # Transcribes what the AGENT says (our patient's replies
                    # come back as transcript events automatically). The
                    # language hint stops noise being transcribed as random
                    # non-English characters.
                    "transcription": {"model": "gpt-4o-mini-transcribe", "language": "en"},
                    # Phone lines are noisy — this keeps echo/static from
                    # being mistaken for the agent starting to talk.
                    "noise_reduction": {"type": "far_field"},
                    # Turn-taking: threshold-based detection (rehearsal 2
                    # showed semantic VAD self-cancelling on line echo), but
                    # tuned calmer than rehearsal 1: higher speech threshold
                    # and a longer pause before the bot takes its turn.
                    # eagerness is per-scenario: low = patient caller,
                    # high = the deliberately interrupt-y caller.
                    "turn_detection": {
                        "type": "server_vad",
                        "threshold": 0.6,
                        "silence_duration_ms": {"low": 800, "medium": 500, "high": 250}[
                            scenario.eagerness
                        ],
                        "create_response": True,
                        "interrupt_response": True,
                    },
                },
                "output": {
                    "format": {"type": "audio/pcmu"},
                    "voice": scenario.voice,
                },
            },
            "tools": [END_CALL_TOOL],
            "tool_choice": "auto",
        },
    }


@app.get("/health")
async def health():
    # Used by the runner to confirm the server and the ngrok tunnel are up.
    return {"status": "ok"}


@app.websocket("/media-stream")
async def media_stream(ws: WebSocket):
    # Twilio connects here once per call (the TwiML <Stream> points at this).
    await ws.accept()
    session = BridgeSession(ws)
    try:
        await session.run()
    except (WebSocketDisconnect, websockets.exceptions.ConnectionClosed):
        log.info("Connection closed.")
    except Exception:
        log.error("Bridge session crashed:\n%s", traceback.format_exc())
    finally:
        session.finish()  # always save whatever transcript we collected


class BridgeSession:
    """Everything about one phone call lives in this object."""

    def __init__(self, twilio_ws: WebSocket):
        self.twilio_ws = twilio_ws
        self.oai = None  # websocket to the OpenAI Realtime API
        self.stream_sid = None  # Twilio's id for this audio stream
        self.call_sid = None  # Twilio's id for the phone call itself
        self.transcript = None
        self.scenario = None

        # Bookkeeping for interruptions. Timestamps use Twilio's media clock
        # (milliseconds since the call audio started) so we know how much of
        # the patient's sentence was actually heard before a cut-off.
        self.latest_media_ts = 0
        self.response_start_ts = None
        self.last_assistant_item = None
        self.marks = []  # one entry per audio chunk Twilio hasn't played yet

        # Patient speech accumulates from transcript deltas so a reply cut
        # off by barge-in still lands in the transcript as a partial.
        self.patient_partial = ""
        self.patient_interrupted = False

        self.pending_hangup = False
        self.hung_up = False

        # Goodbye enforcement (rehearsal 4): the model sometimes calls
        # end_call in a turn where it produced NO audio, which would hang up
        # after 8s of dead air. Track whether the current response actually
        # spoke, and whether we've already demanded a spoken goodbye.
        self.response_had_audio = False
        self.goodbye_requested = False

    # ------------------------------------------------------------------ setup

    async def run(self):
        # Twilio's first messages tell us which call this is and which
        # scenario to run (we passed the scenario name in the TwiML).
        start = await self._await_start()
        self.stream_sid = start["streamSid"]
        self.call_sid = start["callSid"]
        params = start.get("customParameters", {})
        label = params.get("label", self.call_sid)
        self.scenario = load_scenario(params["scenario"])
        self.transcript = TranscriptLogger(label, self.scenario.id)
        log.info("Stream started: %s (scenario: %s)", label, self.scenario.id)

        url = OPENAI_WS_URL.format(model=config.REALTIME_MODEL)
        headers = {"Authorization": f"Bearer {config.OPENAI_API_KEY}"}
        # close_timeout keeps post-call teardown snappy so transcripts save fast.
        async with websockets.connect(url, additional_headers=headers, close_timeout=3) as oai:
            self.oai = oai
            await oai.send(json.dumps(build_session_update(self.scenario)))

            # Three jobs run at once: audio in, audio out, and a timer.
            tasks = [
                asyncio.create_task(self._twilio_to_openai()),
                asyncio.create_task(self._openai_to_twilio()),
                asyncio.create_task(self._watchdog()),
            ]
            # Whichever finishes first (normally the Twilio leg, when the
            # call hangs up) shuts the whole session down.
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for t in done:
                exc = t.exception()
                if exc and not isinstance(
                    exc, (WebSocketDisconnect, websockets.exceptions.ConnectionClosed)
                ):
                    raise exc

    async def _await_start(self) -> dict:
        while True:
            data = json.loads(await self.twilio_ws.receive_text())
            if data.get("event") == "start":
                return data["start"]

    # ------------------------------------------------------------- relay legs

    async def _twilio_to_openai(self):
        """Forward the agent's voice to OpenAI, chunk by chunk."""
        try:
            while True:
                data = json.loads(await self.twilio_ws.receive_text())
                event = data.get("event")
                if event == "media":
                    self.latest_media_ts = int(data["media"]["timestamp"])
                    await self.oai.send(
                        json.dumps(
                            {
                                "type": "input_audio_buffer.append",
                                "audio": data["media"]["payload"],
                            }
                        )
                    )
                elif event == "mark":
                    # Twilio echoes a mark back each time one of our audio
                    # chunks finishes playing — it's our playback progress bar.
                    if self.marks:
                        self.marks.pop(0)
                    # If the bot said goodbye and everything has now been
                    # heard, this is the moment to actually hang up.
                    if self.pending_hangup and not self.marks:
                        await self._hangup()
                        return
                elif event == "stop":
                    log.info("Twilio stream stopped (call ended).")
                    return
        except WebSocketDisconnect:
            log.info("Twilio websocket disconnected.")

    async def _openai_to_twilio(self):
        """React to everything OpenAI sends back: patient audio, transcripts
        of both speakers, interruption signals, and the hang-up request."""
        try:
            async for raw in self.oai:
                await self._handle_openai_event(json.loads(raw))
        except websockets.exceptions.ConnectionClosed:
            log.info("Realtime API connection closed.")
        except (WebSocketDisconnect, RuntimeError):
            log.info("Twilio side closed while sending audio.")

    async def _handle_openai_event(self, ev: dict):
        etype = ev.get("type")

        if etype == "response.output_audio.delta":
            # Once the goodbye is spoken and the hangup is pending, any new
            # audio is post-goodbye chatter (rehearsal 5: the model answered
            # the agent's own farewell with an awkward extra line) — drop it
            # so the call ends goodbye → goodbye → hangup.
            if self.pending_hangup:
                return
            # A chunk of the patient's voice — send it down the phone line,
            # followed by a mark so Twilio tells us when it has been played.
            await self.twilio_ws.send_text(
                json.dumps(
                    {
                        "event": "media",
                        "streamSid": self.stream_sid,
                        "media": {"payload": ev["delta"]},
                    }
                )
            )
            await self.twilio_ws.send_text(
                json.dumps(
                    {
                        "event": "mark",
                        "streamSid": self.stream_sid,
                        "mark": {"name": "chunk"},
                    }
                )
            )
            self.marks.append("chunk")
            self.response_had_audio = True
            if self.response_start_ts is None:
                self.response_start_ts = self.latest_media_ts
            self.last_assistant_item = ev.get("item_id")

        elif etype == "response.output_audio_transcript.delta":
            # Text of what the patient is currently saying, word by word.
            # (Skipped once the hangup is pending — that audio is never
            # forwarded, and the transcript must only contain what was heard.)
            if not self.pending_hangup:
                self.patient_partial += ev.get("delta", "")

        elif etype == "response.output_audio_transcript.done":
            # The patient finished a full sentence/turn — log it.
            if not self.pending_hangup:
                self.transcript.add("Patient", ev.get("transcript", ""), self.latest_media_ts)
            self.patient_partial = ""

        elif etype == "conversation.item.input_audio_transcription.completed":
            # Transcription of what the AGENT just said.
            self.transcript.add("Agent", ev.get("transcript", ""), self.latest_media_ts)

        elif etype == "input_audio_buffer.speech_started":
            # The agent started talking — possibly over the patient.
            await self._handle_barge_in()

        elif etype == "response.done":
            # If the patient was cut off, its transcript.done never fires —
            # flush the partial so interrupted speech isn't lost.
            if self.patient_partial:
                suffix = "— [interrupted]" if self.patient_interrupted else ""
                self.transcript.add(
                    "Patient", f"{self.patient_partial} {suffix}".strip(), self.latest_media_ts
                )
                self.patient_partial = ""
            self.patient_interrupted = False
            self.response_start_ts = None
            # Did the bot decide to hang up this turn?
            end_call = next(
                (
                    item
                    for item in ev.get("response", {}).get("output", [])
                    if item.get("type") == "function_call" and item.get("name") == "end_call"
                ),
                None,
            )
            if end_call and not self.response_had_audio and not self.goodbye_requested:
                # Rehearsal 4: end_call arrived in a SILENT turn — hanging up
                # now means the agent hears dead air instead of a goodbye.
                # Answer the tool call with "say goodbye first" and force one
                # more spoken response; the next response.done hangs up.
                log.info("end_call in a silent turn — demanding a spoken goodbye first.")
                self.goodbye_requested = True
                await self.oai.send(
                    json.dumps(
                        {
                            "type": "conversation.item.create",
                            "item": {
                                "type": "function_call_output",
                                "call_id": end_call.get("call_id"),
                                "output": "Not yet — say your goodbye out loud first; "
                                "the call will then end automatically.",
                            },
                        }
                    )
                )
                await self.oai.send(
                    json.dumps(
                        {
                            "type": "response.create",
                            "response": {
                                "instructions": (
                                    "Say your goodbye out loud now — one short, warm "
                                    "sentence thanking the agent. The call ends "
                                    "automatically after you finish speaking."
                                )
                            },
                        }
                    )
                )
                # Insurance in case the forced response never materializes.
                asyncio.get_running_loop().call_later(
                    12, lambda: asyncio.ensure_future(self._hangup())
                )
            elif end_call or self.goodbye_requested:
                log.info("Patient bot requested hangup at %s.", fmt_ms(self.latest_media_ts))
                self.pending_hangup = True
                # Backstop in case Twilio's mark events stall.
                asyncio.get_running_loop().call_later(
                    8, lambda: asyncio.ensure_future(self._hangup())
                )
            self.response_had_audio = False

        elif etype == "session.updated":
            log.info("Realtime session configured (%s).", config.REALTIME_MODEL)

        elif etype == "error":
            log.error("Realtime API error: %s", ev.get("error"))

    async def _handle_barge_in(self):
        """The agent interrupted the patient. Two cleanups so the call sounds
        natural: tell OpenAI where the patient's sentence was cut (so its
        memory matches what was actually heard), and flush Twilio's audio
        buffer (so the patient's voice stops immediately instead of talking
        over the agent)."""
        # After the goodbye, the agent's farewell must NOT cut it off —
        # clearing the marks here would strand the mark-drain hangup and the
        # goodbye would vanish mid-word. Let it finish; the hangup follows.
        if self.pending_hangup:
            return
        if self.last_assistant_item and self.response_start_ts is not None:
            self.patient_interrupted = True
            elapsed = max(0, self.latest_media_ts - self.response_start_ts)
            log.info(
                "  (barge-in at %s — patient audio cut after %dms)",
                fmt_ms(self.latest_media_ts),
                elapsed,
            )
            await self.oai.send(
                json.dumps(
                    {
                        "type": "conversation.item.truncate",
                        "item_id": self.last_assistant_item,
                        "content_index": 0,
                        "audio_end_ms": elapsed,
                    }
                )
            )
        await self.twilio_ws.send_text(json.dumps({"event": "clear", "streamSid": self.stream_sid}))
        self.marks.clear()
        self.last_assistant_item = None
        self.response_start_ts = None

    # ------------------------------------------------------------- lifecycle

    async def _watchdog(self):
        """Cost/length guardrail: nudge a polite goodbye at the soft limit,
        force the hangup at the hard limit."""
        await asyncio.sleep(config.SOFT_WRAP_SECONDS)
        log.info("Soft time limit reached — nudging the bot to wrap up.")
        await self.oai.send(
            json.dumps({"type": "response.create", "response": {"instructions": WRAP_UP_NUDGE}})
        )
        await asyncio.sleep(config.MAX_CALL_SECONDS - config.SOFT_WRAP_SECONDS)
        log.info("Hard time limit reached — hanging up.")
        await self._hangup()

    async def _hangup(self):
        """End the phone call via Twilio's REST API."""
        if self.hung_up:
            return
        self.hung_up = True
        try:
            client = TwilioClient(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)
            await asyncio.to_thread(lambda: client.calls(self.call_sid).update(status="completed"))
        except Exception as exc:  # the call may already be over — that's fine
            log.info("Hangup request skipped (%s).", exc)

    def finish(self):
        if self.transcript:
            # If the call ended while the patient was mid-sentence, the
            # partial never got a "done" event — save it rather than lose it.
            if self.patient_partial:
                self.transcript.add(
                    "Patient", f"{self.patient_partial} — [call ended]", self.latest_media_ts
                )
                self.patient_partial = ""
            path = self.transcript.save()
            log.info("Transcript saved: %s", path)
