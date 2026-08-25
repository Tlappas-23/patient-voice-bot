"""Outbound call placement, status polling, and recording download via Twilio."""

import time

import requests
from twilio.rest import Client as TwilioClient

from . import config

FINAL_STATUSES = {"completed", "busy", "failed", "no-answer", "canceled"}


class CallManager:
    def __init__(self):
        self.client = TwilioClient(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)

    def place_call(self, scenario_id: str, label: str) -> str:
        """Dial the test line with a bidirectional media stream and dual-channel
        recording (agent on one channel, our patient bot on the other)."""
        stream_url = (
            config.PUBLIC_BASE_URL.replace("https://", "wss://").replace("http://", "ws://")
            + "/media-stream"
        )
        twiml = (
            "<Response><Connect>"
            f'<Stream url="{stream_url}">'
            f'<Parameter name="scenario" value="{scenario_id}"/>'
            f'<Parameter name="label" value="{label}"/>'
            "</Stream></Connect></Response>"
        )
        call = self.client.calls.create(
            to=config.TARGET_NUMBER,
            from_=config.TWILIO_FROM_NUMBER,
            twiml=twiml,
            record=True,
            recording_channels="dual",
            time_limit=config.MAX_CALL_SECONDS + 60,
        )
        return call.sid

    def wait_for_completion(self, call_sid: str, timeout: int = 600) -> str:
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = self.client.calls(call_sid).fetch().status
            if status in FINAL_STATUSES:
                return status
            time.sleep(3)
        return "timeout"

    def download_recording(self, call_sid: str, label: str, timeout: int = 120):
        """Recordings become available shortly after the call ends; poll, then
        download as MP3 (stereo — one side per channel)."""
        deadline = time.time() + timeout
        recording = None
        while time.time() < deadline:
            recs = self.client.recordings.list(call_sid=call_sid)
            done = [r for r in recs if r.status == "completed"]
            if done:
                recording = done[0]
                break
            time.sleep(5)
        if recording is None:
            return None

        url = (
            f"https://api.twilio.com/2010-04-01/Accounts/{config.TWILIO_ACCOUNT_SID}"
            f"/Recordings/{recording.sid}.mp3?RequestedChannels=2"
        )
        resp = requests.get(
            url, auth=(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN), timeout=60
        )
        resp.raise_for_status()
        config.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        path = config.RECORDINGS_DIR / f"{label}.mp3"
        path.write_bytes(resp.content)
        return str(path)
