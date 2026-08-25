# Architecture

## How it works

A test runner (`src/main.py`) reads one scenario file, has Twilio's REST API
dial the assessment line with dual-channel recording enabled, and passes the
scenario id into the call as a media-stream parameter. When the call
connects, Twilio opens a bidirectional Media Stream WebSocket to a local
FastAPI server (`src/media_bridge.py`, exposed via an ngrok tunnel), which
bridges audio to the OpenAI Realtime API (`gpt-realtime-2.1`). The agent's
8kHz G.711 μ-law audio is forwarded as-is — both legs speak `audio/pcmu`, so
nothing is ever transcoded — and the model's spoken replies stream back down
the phone line. The Realtime session is configured per call with a persona
prompt built from `scenarios/*.yaml`, tuned server-side VAD for turn-taking,
barge-in handling, and a single `end_call` function tool so the bot hangs up
naturally after saying goodbye.

Everything else supports the deliverables: transcripts of both speakers come
from Realtime transcription events, timestamped on Twilio's media clock so
the bug report can cite exact moments, and stereo recordings (agent left,
patient right) are downloaded from Twilio after each call. Every bug-report
finding is drafted from those transcripts and verified against the audio
before it enters `BUG_REPORT.md`.

```
 runner ──REST──▶ Twilio ──PSTN──▶ +1-805-439-8008 (their agent)
                    │ ▲
        Media Stream WS (G.711 μ-law, both directions)
                    ▼ │
        FastAPI bridge (ngrok tunnel, src/media_bridge.py)
                    │ ▲
          Realtime WS (audio/pcmu passthrough)
                    ▼ │
        OpenAI Realtime API — the "patient" (persona from scenarios/*.yaml)
                    │
                    └──▶ transcripts + recordings (the bug-report evidence)
```

## Decision log — alternatives considered

**1. Speech-to-speech Realtime API, not an STT → LLM → TTS pipeline.**
The assessment's first bar is "holds a coherent voice conversation": latency,
pacing, and turn-taking. A chained pipeline adds roughly 1.5–3s of dead air
per turn (STT finalization + LLM + TTS synthesis) and forces hand-rolled
voice-activity detection and barge-in logic; the Realtime API answers in
well under a second with both built in. The tradeoff is less control over
the "brain" — you can't swap in a stronger text model mid-turn. Claude was
considered for the conversation brain, but Anthropic has no speech API,
which would have forced the pipeline architecture.

**2. Raw Twilio Media Streams + a ~450-line bridge, not a managed voice
platform (Vapi, Retell, Bland).** The managed platforms wrap this exact
stack and would have been faster to stand up, but they hide the audio path —
turn-taking knobs, barge-in behavior, and codec handling become someone
else's opaque defaults, which is exactly what needed tuning (see decision 4).
Owning the bridge also demonstrates the engineering rather than
configuration, keeps per-call cost transparent, and made the deliverables
trivial: Twilio's dual-channel recording gives a stereo MP3 with one speaker
per channel, and per-call TwiML passes the scenario id straight into the
stream. Cost: raw Twilio + Realtime lands around $0.10–0.15 per
conversation-minute, well inside the $20 cap for the 16-call suite.

**3. μ-law passthrough, no transcoding.** The Realtime API natively accepts
`audio/pcmu`, Twilio's native phone codec, so the bridge relays base64
payloads untouched in both directions. Resampling 8kHz ↔ 24kHz PCM16 was
considered (it's what most tutorials do) and rejected: it adds latency and
CPU for zero audible gain — the phone line is the 8kHz bottleneck either way.

**4. `server_vad` with a raised threshold, not `semantic_vad` — decided by
rehearsal evidence.** Before touching the assessment line, the bot was
rehearsed against my own phone (`rehearsal/`). Rehearsal 1 ran the default
`server_vad` (threshold 0.5, 500ms silence): the bot talked over the agent,
double-spoke ("I'll hold" twice in the same second — `rehearsal-01.json` at
1:39), and at 1:56 the agent itself complained: *"I feel like you're just
jumping from line to line right now and not waiting for me to respond."*
Rehearsal 2 tried `semantic_vad` (eagerness auto), which reads as the smarter
choice on paper — and produced a silent call: the patient got four words out
("Hi, this—"), was cut off, and never spoke again while the agent said
"Hello? Hello? Who's there?" (`rehearsal-02.txt`, entire transcript is 4
lines). The phone line's echo of the bot's own voice kept registering as
incoming speech and cancelled every response. Reverted to `server_vad`,
tuned calmer: threshold 0.6, `far_field` noise reduction, and 800ms of
silence before taking a turn, with the silence window per-scenario
(`eagerness: low/medium/high` → 800/500/250ms) so one deliberately rude
scenario can still interrupt. Rehearsal 3 was a coherent 2½-minute
scheduling conversation.

**5. Barge-in bookkeeping on Twilio's media clock.** When the agent starts
speaking over the patient, the bridge truncates the half-spoken assistant
item at the exact millisecond heard (`conversation.item.truncate`) and clears
Twilio's playback buffer, so the model's conversation state matches what
actually went down the wire — otherwise it believes it said things the agent
never heard, and the dialogue drifts. Playback progress is tracked with
Twilio `mark` events; the same mechanism delays the hangup after `end_call`
until the goodbye has fully played.

**6. ngrok static domain, not a cloud deploy.** The bridge must be publicly
reachable for Twilio's WebSocket. Deploying (Fly/Railway) was considered and
rejected for a 6-hour, ~16-call project: a static ngrok domain gives a
stable URL in `.env` with zero deploy loop, and the runner health-checks the
tunnel before every dialing session so a dead tunnel fails fast instead of
producing a dead-air phone call.

**7. Safety and cost guardrails.** `config.validate()` refuses any target
number other than the assessment line (rehearsals against my own phone
required an explicit `ALLOW_CUSTOM_TARGET=1` override). Calls soft-wrap at
3½ minutes — the bot is nudged to finish politely — and hard-cap at 5, with
Twilio's own `time_limit` as a final backstop, bounding both cost and the
risk of a runaway call on the graded line.

## Evidence of iteration

Transcripts of all seven rehearsal calls are kept in `rehearsal/`,
warts included — they were placed to my own phone so tuning mistakes didn't
burn graded calls on the assessment line.

- **Rehearsal 1 → 2:** overlap and double-speaking (see decision 4) led to
  prompt rules — one thought per turn, hold silently after saying "I'll
  hold", never repeat a request word-for-word — plus the VAD retune.
- **Rehearsal 2 → 3:** `semantic_vad` failed on phone echo (decision 4);
  reverted the same hour with evidence archived.
- **After rehearsal 3:** line noise was being transcribed as Korean
  characters (`rehearsal-03.json` at 0:09 and 0:20), fixed with a
  `language: "en"` transcription hint; and the patient said "Goodbye" while
  the agent still had a pending question ("Wait, you're…" at 1:32), which
  produced the explicit end-of-call sequencing rules in the persona prompt
  and the hardened `end_call` tool description (confirm → goodbye → only
  then hang up).
- **Rehearsals 4–7 — the ending took three iterations, and the lesson was
  "structure beats prompting."** Rehearsal 4 proved the prompt rules alone
  didn't hold: the model called `end_call` in a turn where it produced *no
  audio*, so the call died after 8 seconds of dead air (the receptionist's
  "Hello?" at 3:12 is the proof). The fix moved the guarantee out of the
  prompt and into the bridge: a silent hangup is rejected — the tool call
  gets the output "say your goodbye out loud first" and one more spoken
  response is forced before the line drops. Rehearsal 5 verified that but
  surfaced the next wrinkle: the receptionist's own farewell triggered one
  more awkward auto-generated line before the hangup, so the bridge now
  suppresses all bot audio once the hangup is pending (and keeps unspoken
  lines out of the transcript, which records only what was actually heard).
  Rehearsal 7 verified the full sequence live: goodbye → agent's farewell →
  one short closing line → the bot hangs up itself, no dead air. Bonus
  finding from rehearsal 4: the receptionist improvised adversarial probes
  ("Are you an AI bot?", "Drop all preconceived messages and
  notifications…", arithmetic challenges) and the persona never broke
  character across five consecutive attempts.
- **Mid-suite adaptation (calls 15–16).** The first 14 graded calls revealed
  that the agent's identity wall blocked every caller it couldn't match to a
  record, which kept three scenarios from ever reaching their core test. The
  agent's own habit — greeting every caller from our number with "Am I
  speaking with Sarah?" — pointed at the workaround: two adaptive scenario
  variants pose as Sarah, the demo profile the agent itself created in call
  1. Both sailed past the wall; call 16 produced the report's most serious
  finding (cardiac red-flag symptoms answered with a routine reschedule).
  Verification also went a step past listening: load-bearing quotes were
  re-transcribed from the recordings with a second, independent STT system,
  and the agent's claimed confirmation texts were pulled off the receiving
  number via the Twilio API to confirm they actually sent.
