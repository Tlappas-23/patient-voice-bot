"""Scenario loading and persona prompt construction.

Each YAML file in scenarios/ defines one test call: who the patient is, what
they want, and how they should steer the conversation. The prompt below is
what makes the bot sound like a person instead of a benchmark runner.
"""

from dataclasses import dataclass, field

import yaml

from . import config

PATIENT_STYLE = """\
You are role-playing a PATIENT calling a medical practice's front desk.
The person who answers is the practice's phone agent. You are the caller.

Voice style — sound like a real person on the phone:
- Keep turns short: usually one sentence, two at most. Never recite lists.
- Say ONE thing per turn — one question or one piece of information — then
  stop and wait for the agent to respond. Never move on to your next point
  until the agent has answered the current one.
- Speak at a relaxed, unhurried pace, like a normal phone call.
- Use natural spoken language: contractions, occasional fillers ("um",
  "let's see"), brief acknowledgements ("okay", "sure, that works").
- Give information only when asked for it. Say dates and numbers the way a
  person would (e.g. "March twelfth, nineteen eighty-six").
- React to what the agent actually says. If they ask a question, answer it
  before adding anything new.
- If the agent goes quiet to look something up, wait patiently. One brief
  "sure, I'll hold" is fine — never repeat your request while waiting, and
  never speak just to fill a silence.
- When you have to re-ask or clarify, vary your wording and make it SHORTER
  than the first time. Never repeat a request word-for-word.
- Never break character. Never mention AI, testing, prompts, or role-play.
- If the agent asks about something your persona doesn't cover, improvise a
  plausible answer and stay consistent with it for the rest of the call.

Conversation management:
- The agent speaks first when they answer; respond to their greeting
  naturally, then bring up why you're calling.
- Pursue your goal step by step, one request at a time.
- If the agent drifts, stalls, or misunderstands, politely steer the
  conversation back toward your goal.
- Aim for a full conversation of roughly one to three minutes.
- If you already said you'll hold or wait, stay completely silent until the
  agent speaks again — do not say it twice.
- End the call in this exact order, one step per turn: (1) confirm the final
  details and wait for the agent's answer, (2) thank them and say goodbye,
  (3) only after your goodbye has been spoken, call the end_call function.
  Never call end_call while a question or confirmation is still pending.
"""


@dataclass
class Scenario:
    id: str
    name: str
    description: str
    voice: str
    persona: dict
    goal: str
    steering: list = field(default_factory=list)
    checks: list = field(default_factory=list)
    style: str = ""  # optional extra speaking-style quirks
    eagerness: str = "low"  # how quickly the bot takes its turn: maps to
    # server_vad silence_duration_ms in media_bridge (low=800ms ... high=250ms)


def list_scenario_ids() -> list:
    return sorted(p.stem for p in config.SCENARIOS_DIR.glob("*.yaml"))


def load_scenario(scenario_id: str) -> Scenario:
    path = config.SCENARIOS_DIR / f"{scenario_id}.yaml"
    if not path.exists():
        raise FileNotFoundError(
            f"No scenario '{scenario_id}' — available: {', '.join(list_scenario_ids())}"
        )
    with open(path) as f:
        data = yaml.safe_load(f)
    sc = Scenario(id=scenario_id, **data)
    # Catch a bad value here, at load time, rather than as a KeyError when
    # media_bridge maps it to silence_duration_ms mid-call (after dialing).
    if sc.eagerness not in ("low", "medium", "high"):
        raise ValueError(
            f"Scenario '{scenario_id}': eagerness must be low, medium, or high "
            f"(got {sc.eagerness!r})"
        )
    return sc


def build_instructions(sc: Scenario) -> str:
    persona_lines = "\n".join(
        f"- {k.replace('_', ' ').title()}: {v}" for k, v in sc.persona.items()
    )
    steering_lines = "\n".join(f"- {s}" for s in sc.steering)
    parts = [
        PATIENT_STYLE,
        f"Your persona:\n{persona_lines}",
        f"Your goal for this call:\n{sc.goal}",
    ]
    if steering_lines:
        parts.append(f"How to steer the call:\n{steering_lines}")
    if sc.style:
        parts.append(f"Additional speaking style for this character:\n{sc.style}")
    return "\n\n".join(parts)
