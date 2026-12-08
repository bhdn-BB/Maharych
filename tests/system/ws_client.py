"""Minimal audio WebSocket client shared by the system tests and measure_latency.py.

Drives the interview exactly as the browser does: one-time ticket, `start_recording`, then an
`answer` header followed by a single binary blob. Needs the `websockets` package (repository
.venv); importing this module without it raises ImportError, so callers can skip.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

import websockets

ROOT = Path(__file__).resolve().parents[2]
BASE = os.environ.get("MAHARYCH_BASE_URL", "http://127.0.0.1:8090").rstrip("/")
ORIGIN = os.environ.get("MAHARYCH_ORIGIN", "http://localhost:8090")
API = BASE + "/api/v1"
WS = API.replace("http", "ws", 1)
EVENT_TIMEOUT = 90  # seconds; one Gemini round trip must fit well inside
FIXTURES = ROOT / "artifacts" / "test-report" / "fixtures"

ANSWER_TEXT = {
    "en": ("In my last project I designed a REST service in Go backed by PostgreSQL. "
           "I started from the requirements and the expected load, chose a simple layered "
           "architecture, added caching for the hottest reads and covered the critical paths "
           "with tests. When latency grew, I profiled the queries, added an index and the "
           "ninety-fifth percentile dropped by half."),
}


def ms(start):
    return round((time.perf_counter() - start) * 1000, 1)


def post_json(path, body, token):
    request = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None,
                                     method="POST", headers={"Content-Type": "application/json",
                                                             "Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = response.read()
            return response.status, json.loads(payload) if payload else None
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def synthesize_answer(target: Path = FIXTURES / "answer-en.webm") -> Path:
    """English speech fixture via Windows SAPI + ffmpeg, so Gemini hears real words (cached)."""
    if target.is_file():
        return target
    ffmpeg = shutil.which("ffmpeg")
    if sys.platform != "win32" or not ffmpeg:
        raise RuntimeError("answer fixture needs Windows SAPI and ffmpeg; pass a WebM/Opus file instead")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "answer.wav"
        text = ANSWER_TEXT["en"].replace("'", "''")
        script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  f"$s.SetOutputToWaveFile('{wav}'); $s.Speak('{text}'); $s.Dispose()")
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)
        subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(wav), "-ac", "1", "-ar", "48000",
                        "-c:a", "libopus", "-b:a", "32k", str(target)], check=True)
    return target


def tone_webm(seconds: int, target: Path) -> Path:
    """A WebM/Opus tone of the given length (for the 120 s limit); small enough to pass 8 MiB."""
    if target.is_file():
        return target
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found")
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", "16k", str(target)], check=True)
    return target


async def connect(token, interview_id):
    status, ticket = post_json(f"/interviews/{interview_id}/audio-ticket", None, token)
    if status != 200:
        raise RuntimeError(f"audio ticket failed: {status}")
    return await websockets.connect(f"{WS}/interviews/{interview_id}/audio?ticket={ticket['ticket']}",
                                    origin=ORIGIN, max_size=16 * 1024 * 1024)


async def recv_until(socket, stop, timings=None, started=None, record_binary="audio_ms", timeout=EVENT_TIMEOUT):
    """Read events until `stop(event)` is true; note the first time each type arrived.

    Binary frames (question audio) are reported to `stop` as {"type": "BINARY"}. An ERROR event
    ends the wait and is kept in `timings["error"]`.
    """
    timings = {} if timings is None else timings
    started = started or time.perf_counter()
    events = []
    while True:
        message = await asyncio.wait_for(socket.recv(), timeout)
        if isinstance(message, bytes):
            timings.setdefault(record_binary, ms(started))
            if stop({"type": "BINARY"}):
                return events
            continue
        event = json.loads(message)
        events.append(event)
        timings.setdefault(event["type"].lower() + "_ms", ms(started))
        if event["type"] == "ERROR":
            timings["error"] = event.get("error", "")
            return events
        if stop(event):
            return events


def question_ready(event):
    """The question is on screen and spoken (or the interview is over)."""
    return event["type"] in {"BINARY", "INTERVIEW_FINISHED"}


def current_question_id(events, fallback=None):
    update = next((e for e in reversed(events) if e["type"] == "STAGE_UPDATE" and e.get("questionId")), None)
    return update["questionId"] if update else fallback


async def first_question(token, interview_id):
    """Connect and wait for the (restored) current question; returns (socket, events)."""
    socket = await connect(token, interview_id)
    events = await recv_until(socket, question_ready)
    return socket, events


async def send_answer(socket, question_id, audio, answer_id=None, start=True):
    """`start_recording` (optional) + `answer` header + blob; returns (answer_id, events until next question)."""
    answer_id = answer_id or str(uuid.uuid4())
    command = {"answerId": answer_id, "questionId": question_id}
    if start:
        await socket.send(json.dumps({**command, "type": "start_recording"}))
        await recv_until(socket, lambda e: e.get("stage") == "recording")
    await socket.send(json.dumps({**command, "type": "answer"}))
    await socket.send(audio)
    return answer_id, await recv_until(socket, question_ready)
