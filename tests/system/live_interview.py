"""Drive one real interview turn by turn, with answers written per question (live Gemini).

Unlike measure_latency.py, which sends one fixed answer to every question, this driver lets an
operator (a person or an agent) read each generated question and write a fitting answer of the
intended quality (strong, partial, weak, off-topic, refusal). The text is spoken by Windows SAPI,
encoded by ffmpeg to WebM/Opus 48 kHz (what the browser records) and sent over the audio
WebSocket exactly as the browser does. One WebSocket stays open for the whole interview, as one
browser tab would, so no question is re-synthesized by a reconnect.

    .venv/Scripts/python tests/system/live_interview.py start --name i1 --level junior \
        --position frontend --focus algorithms
    # the driver writes artifacts/test-report/live/i1/q01.json and waits for a01.txt;
    # write the answer text there, the driver answers and writes r01.json and q02.json, ...
    # create a file named "stop" in the run folder to end the interview early.
    .venv/Scripts/python tests/system/live_interview.py summarize i1 i2 i3

summarize aggregates the runs into artifacts/test-report/latency.json / latency.md with the same
tables as measure_latency.py, plus per-answer transcripts and scores in live-interviews.md.
Needs the stack with a real GEMINI_API_KEY and the backend without SMTP (registration returns a JWT).
What it does not prove: the answers are synthesized speech, not a live microphone in a browser.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ws_client import connect, ms, recv_until  # noqa: E402
import measure_latency as ml  # noqa: E402

LIVE = ml.OUT / "live"
PASSWORD = "L1veInterview!"
SAPI_VOICE = "Microsoft Zira Desktop"


def speak_to_webm(text: str, target: Path) -> Path:
    """Windows SAPI speech -> WebM/Opus mono 48 kHz, the format the browser records."""
    ffmpeg = shutil.which("ffmpeg")
    if sys.platform != "win32" or not ffmpeg:
        raise RuntimeError("needs Windows SAPI and ffmpeg")
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "answer.wav"
        text_file = Path(tmp) / "answer.txt"
        text_file.write_text(text, encoding="utf-8")
        script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  f"$s.SelectVoice('{SAPI_VOICE}'); $s.Rate = 0; $s.SetOutputToWaveFile('{wav}'); "
                  f"$s.Speak([IO.File]::ReadAllText('{text_file}', [Text.Encoding]::UTF8)); $s.Dispose()")
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)
        subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(wav), "-ac", "1", "-ar", "48000",
                        "-c:a", "libopus", "-b:a", "32k", str(target)], check=True)
    return target


def audio_seconds(path: Path) -> float | None:
    probe = shutil.which("ffprobe")
    if not probe:
        return None
    out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True)
    try:
        return round(float(out.stdout.strip()), 1)
    except ValueError:
        return None


# Turns that keep the same question and send no new audio (see voice_ai grpc/servicer.py TURN_REASONS):
# "repeat" - the browser replays the audio it has; "not_heard" - record again.
SILENT_REASONS = {"repeat", "not_heard"}


def next_turn(event) -> bool:
    return (event["type"] in {"BINARY", "INTERVIEW_FINISHED"}
            or (event["type"] == "STAGE_UPDATE" and event.get("reason") in SILENT_REASONS))


def question_of(events, previous=None):
    text = next((e.get("text") for e in reversed(events) if e["type"] == "AI_TEXT" and e.get("text")), None)
    update = next((e for e in reversed(events) if e["type"] == "STAGE_UPDATE" and e.get("questionId")), None)
    return {"questionId": update["questionId"] if update else (previous or {}).get("questionId"),
            "text": text,
            "currentQuestion": update.get("currentQuestion") if update else None,
            "totalQuestions": update.get("totalQuestions") if update else None}


def write(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


async def wait_for_answer(folder: Path, number: int) -> str | None:
    """Wait (keeping the event loop, and so WebSocket pings, alive) for aNN.txt or a stop file."""
    answer = folder / f"a{number:02d}.txt"
    while True:
        if (folder / "stop").exists():
            return None
        if answer.exists():
            await asyncio.sleep(0.3)  # let the writer finish
            return answer.read_text(encoding="utf-8").strip()
        await asyncio.sleep(0.5)


async def run(args) -> int:
    folder = LIVE / args.name
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"name": args.name, "level": args.level, "position": args.position, "focus": args.focus,
            "language": "en", "voiceId": args.voice, "started_at": dt.datetime.now().isoformat(timespec="seconds"),
            "since_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}

    if args.resume:
        return await resume(args, folder)
    email = f"live-{args.name}-{uuid.uuid4().hex[:8]}@example.com"
    status, account = ml.call("POST", "/auth/register", {"email": email, "password": PASSWORD})
    if status != 201:
        raise SystemExit(f"registration failed ({status}); is the backend running without SMTP?")
    token = account["token"]
    profile = {"name": "Live", "surname": "Candidate", "phoneNumber": "+380501234567",
               "yearsOfExperience": args.years, "techStack": args.stack.split(","), "resume": args.resume_text}
    status, body = ml.call("PUT", "/profile", profile, token)
    if status != 200:
        raise SystemExit(f"profile failed: {status} {body}")

    result = {"answers": [], "meta": meta, "turns": []}
    t = time.perf_counter()
    status, body = ml.call("POST", "/interviews", {"level": args.level, "position": args.position,
                                                   "focus": args.focus, "language": "en", "voiceId": args.voice}, token)
    if status != 201:
        raise SystemExit(f"start failed: {status} {body}")
    result["create_ms"] = ms(t)
    interview_id = result["interview_id"] = meta["interview_id"] = body["id"]
    write(folder / "meta.json", {**meta, "email": email, "password": PASSWORD})

    return await drive(folder, meta, result, token, interview_id, number=1)


async def resume(args, folder: Path) -> int:
    """Reconnect to an unfinished run (driver crashed); earlier turns are kept from rNN.json."""
    saved = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    status, account = ml.call("POST", "/auth/login", {"email": saved["email"], "password": saved["password"]})
    if status != 200:
        raise SystemExit(f"login failed: {status}")
    meta = {k: v for k, v in saved.items() if k not in {"email", "password"}}
    turns = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("r[0-9][0-9].json"))]
    result = {"answers": [t["timings"] for t in turns], "meta": meta, "turns": turns,
              "create_ms": saved.get("create_ms"), "first_question": saved.get("first_question", {}),
              "resumed_after": len(turns), "interview_id": saved["interview_id"]}
    return await drive(folder, meta, result, account["token"], saved["interview_id"], number=len(turns) + 1)


async def drive(folder: Path, meta, result, token, interview_id, number: int) -> int:
    t = time.perf_counter()
    socket = await connect(token, interview_id)
    first: dict = {}
    finished = False
    try:
        events = await recv_until(socket, lambda e: e["type"] in {"BINARY", "INTERVIEW_FINISHED"}, first, t)
        if number == 1:
            result["first_question"] = first
            write(folder / "meta.json", {**json.loads((folder / "meta.json").read_text(encoding="utf-8")),
                                         "create_ms": result.get("create_ms"), "first_question": first})
        question = question_of(events)
        write(folder / f"q{number:02d}.json", question)
        print(f"Q{number}: {question['text']}", flush=True)
        while not finished:
            text = await wait_for_answer(folder, number)
            if text is None:
                break
            audio_path = folder / f"a{number:02d}.webm"
            await asyncio.to_thread(speak_to_webm, text, audio_path)
            audio = audio_path.read_bytes()
            answer_id = str(uuid.uuid4())
            command = {"answerId": answer_id, "questionId": question["questionId"]}
            await socket.send(json.dumps({**command, "type": "start_recording"}))
            await recv_until(socket, lambda e: e.get("stage") == "recording", {}, time.perf_counter())
            await socket.send(json.dumps({**command, "type": "answer"}))
            await socket.send(audio)
            sent = time.perf_counter()
            state = {"index": number}
            events = await recv_until(socket, next_turn, state, sent)
            silent = next((e.get("reason") for e in events if e["type"] == "STAGE_UPDATE"
                           and e.get("reason") in SILENT_REASONS), None)
            if silent:
                state["silent_turn"] = silent
            result["answers"].append(state)
            finished = "interview_finished_ms" in state
            transcription = next((e.get("transcription") for e in events if e["type"] == "TRANSCRIPTION"), None)
            turn = {"number": number, "question": question, "answer_text": text, "quality": args_quality(folder, number),
                    "audio_seconds": audio_seconds(audio_path), "audio_bytes": len(audio),
                    "transcription": transcription, "timings": state}
            result["turns"].append(turn)
            write(folder / f"r{number:02d}.json", turn)
            if "error" in state:
                print(f"ERROR after A{number}: {state['error']}", flush=True)
                break
            if finished:
                break
            number += 1
            if not silent:
                question = question_of(events, question)
            write(folder / f"q{number:02d}.json", question)
            print(f"Q{number}: {question['text']}", flush=True)
    finally:
        await socket.close()

    if finished:
        done = time.perf_counter()
        result["pdf_ready_ms"] = None
        for _ in range(240):
            status, _ = ml.call("GET", f"/interviews/{interview_id}/report.pdf", None, token, raw=True)
            if status == 200:
                result["pdf_ready_ms"] = ms(done)
                break
            await asyncio.sleep(0.5)
        t = time.perf_counter()
        status, feedback = ml.call("GET", f"/interviews/{interview_id}/feedback", None, token)
        result["feedback_get_ms"] = ms(t) if status == 200 else None
        if status == 200:
            write(folder / "feedback.json", feedback)
            print(f"FINISHED: overall {feedback.get('overall_score')}", flush=True)
    else:
        ml.call("POST", f"/interviews/{interview_id}/end", None, token)
        print("ENDED early", flush=True)
    meta["finished_at"] = dt.datetime.now().isoformat(timespec="seconds")
    write(folder / "result.json", result)
    (folder / "done").write_text("ok", encoding="utf-8")
    return 0


def args_quality(folder: Path, number: int) -> str | None:
    """Optional intended quality label in aNN.quality (strong/partial/weak/off_topic/refusal)."""
    label = folder / f"a{number:02d}.quality"
    return label.read_text(encoding="utf-8").strip() if label.exists() else None


def summarize(names) -> int:
    runs = []
    since = None
    for name in names:
        data = json.loads((LIVE / name / "result.json").read_text(encoding="utf-8"))
        runs.append(data)
        since = min(filter(None, [since, data["meta"]["since_utc"]]))
    answers = [a for r in runs for a in r["answers"]]
    report = {
        "measured_at": dt.datetime.now().isoformat(timespec="seconds"), "base_url": ml.BASE,
        "providers": "GEMINI", "answer_file": "per-question answers, Windows SAPI (Zira, en-US) -> WebM/Opus",
        "interviews": len(runs), "answers_ok": sum("error" not in a for a in answers),
        "answers_failed": sum("error" in a for a in answers),
        "summary": ml.build_summary(runs),
        "server": ml.server_timings(since, {r["interview_id"] for r in runs}),
        "runs": runs,
    }
    ml.OUT.mkdir(parents=True, exist_ok=True)
    (ml.OUT / "latency.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    ml.write_markdown(report)

    lines = []
    for r in runs:
        m = r["meta"]
        fb = json.loads((LIVE / m["name"] / "feedback.json").read_text(encoding="utf-8")) \
            if (LIVE / m["name"] / "feedback.json").exists() else {}
        lines += [f"## {m['name']}: {m['level']} {m['position']} {m['focus']} (en)",
                  f"overall {fb.get('overall_score')} · recommendation: {fb.get('recommendation')}", "",
                  "| # | Задум відповіді | Тривалість, с | Текст запитання, мс | Розпізнано |"]
        for t in r["turns"]:
            lines.append(f"| {t['number']} | {t.get('quality') or ''} | {t.get('audio_seconds')} | "
                         f"{t['timings'].get('ai_text_ms') or t['timings'].get('interview_finished_ms')} | "
                         f"{(t.get('transcription') or '')[:80]} |")
        for q in fb.get("questions", []):
            lines.append(f"- {q.get('score')}: {q.get('question', '')[:90]}")
        lines.append("")
    (ml.OUT / "live-interviews.md").write_text("\n".join(lines), encoding="utf-8")
    print((ml.OUT / "latency.md").read_text(encoding="utf-8"))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start")
    start.add_argument("--name", required=True)
    start.add_argument("--level")
    start.add_argument("--position")
    start.add_argument("--focus")
    start.add_argument("--voice", default="anna")
    start.add_argument("--years", type=int, default=3)
    start.add_argument("--stack", default="Go,PostgreSQL,Docker")
    start.add_argument("--resume-text", dest="resume_text", default="", help="resume text for the profile")
    start.add_argument("--resume", action="store_true", help="reconnect to the unfinished run --name")
    summary = sub.add_parser("summarize")
    summary.add_argument("names", nargs="+")
    args = parser.parse_args()
    if args.command == "start":
        return asyncio.run(run(args))
    return summarize(args.names)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    sys.exit(main())
