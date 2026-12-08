"""Measure interview latency on a running stack, the way the browser drives it.

Not a unit test: it registers a throw-away account, starts N interviews, answers
each question with a pre-recorded WebM/Opus file and times every step through
the public entry point (Nginx). With the real GEMINI_API_KEY configured in
voice_ai_service/.env this measures the live Gemini path (each run costs Gemini
calls: ~15 transcriptions/evaluations, ~15 questions, TTS and one summary per
interview). It does not replace the manual microphone check: the answer is a
file, not a live microphone.

Run with the repository virtualenv (needs `websockets`), stack up:

    .venv/Scripts/python tests/system/measure_latency.py --interviews 3
    .venv/Scripts/python tests/system/measure_latency.py --answers 4 --answer my-answer.webm

Results: artifacts/test-report/latency.json and latency.md (ПЗ table markup).
Server-side per-stage timings (`stage_timings` from voice_ai, `answer_timing`
from Go) are read from `docker compose logs` for the measured interviews.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from ws_client import API, BASE, connect, ms, recv_until, synthesize_answer
except ImportError:  # pragma: no cover - guidance for the operator
    raise SystemExit("Install websockets or run with the repository .venv python")

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts" / "test-report"
PASSWORD = "Latency7est!"


# --------------------------------------------------------------------------- helpers

def call(method, path, body=None, token=None, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(API + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = response.read()
            return response.status, payload if raw else (json.loads(payload) if payload else None)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def percentile(values, p):
    ordered = sorted(values)
    if not ordered:
        return None
    k = (len(ordered) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo), 1)


def stats(values):
    values = [v for v in values if v is not None]
    if not values:
        return None
    return {"n": len(values), "median_ms": round(statistics.median(values), 1),
            "p95_ms": percentile(values, 95), "min_ms": round(min(values), 1), "max_ms": round(max(values), 1)}


# --------------------------------------------------------------------------- one interview

async def run_interview(token, audio, answers, start_body):
    result = {"answers": []}
    t = time.perf_counter()
    status, body = call("POST", "/interviews", start_body, token)
    if status != 201:
        raise RuntimeError(f"start interview failed: {status} {body!r}"[:300])
    result["create_ms"] = ms(t)
    interview_id = result["interview_id"] = body["id"]

    t = time.perf_counter()
    socket = await connect(token, interview_id)
    first = {}
    try:
        events = await recv_until(socket, lambda e: e["type"] in {"BINARY", "INTERVIEW_FINISHED"}, first, t)
        result["first_question"] = state = first
        question_id = None
        for index in range(answers):
            if "error" in state:
                break
            update = next((e for e in reversed(events) if e["type"] == "STAGE_UPDATE" and e.get("questionId")), None)
            question_id = update["questionId"] if update else question_id
            if not question_id:
                raise RuntimeError("no questionId received")
            answer_id = str(uuid.uuid4())
            command = {"answerId": answer_id, "questionId": question_id}
            await socket.send(json.dumps({**command, "type": "start_recording"}))
            await recv_until(socket, lambda e: e.get("stage") == "recording", {}, time.perf_counter())
            await socket.send(json.dumps({**command, "type": "answer"}))
            await socket.send(audio)
            sent = time.perf_counter()
            state = {"index": index + 1}
            events = await recv_until(socket, lambda e: e["type"] in {"BINARY", "INTERVIEW_FINISHED"}, state, sent)
            result["answers"].append(state)
            if "interview_finished_ms" in state:
                break
    finally:
        await socket.close()

    if "interview_finished_ms" in state:
        finished = time.perf_counter()
        result["pdf_ready_ms"] = None
        for _ in range(240):
            status, _ = call("GET", f"/interviews/{interview_id}/report.pdf", None, token, raw=True)
            if status == 200:
                result["pdf_ready_ms"] = ms(finished)
                break
            await asyncio.sleep(0.5)
        t = time.perf_counter()
        status, _ = call("GET", f"/interviews/{interview_id}/feedback", None, token)
        result["feedback_get_ms"] = ms(t) if status == 200 else None
    else:
        call("POST", f"/interviews/{interview_id}/end", None, token)
    return result


# --------------------------------------------------------------------------- server logs

STAGE_LINE = re.compile(r"stage_timings interview_id=(?P<iid>\S+) answer_id=(?P<aid>\S*) command=(?P<cmd>\S+) (?P<rest>.*)")
BRIDGE_LINE = re.compile(r"answer_timing answer_id=(?P<aid>\S*) (?P<rest>.*)")


def server_timings(since: str, interview_ids):
    docker = shutil.which("docker")
    if not docker:
        return None
    proc = subprocess.run([docker, "compose", "logs", "--no-color", "--since", since, "voice_ai", "backend"],
                          cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    stages, bridge = {}, {}
    for line in proc.stdout.splitlines():
        if (m := STAGE_LINE.search(line)) and m["iid"] in interview_ids:
            for name, value in re.findall(r"(\w+)_ms=(\d+)", m["rest"]):
                stages.setdefault(f"{'start' if m['cmd'] == 'start' else 'answer'}.{name}", []).append(float(value))
        elif m := BRIDGE_LINE.search(line):
            for name, value in re.findall(r"(\w+)_ms=(\d+)", m["rest"]):
                bridge.setdefault(name, []).append(float(value))
    return {"voice_ai": {k: stats(v) for k, v in sorted(stages.items())},
            "go_bridge": {k: stats(v) for k, v in sorted(bridge.items())}}


# --------------------------------------------------------------------------- report

LABELS = {
    "create_ms": "Створення співбесіди (POST /interviews)",
    "first_text": "Підключення → текст першого запитання",
    "first_audio": "Підключення → озвучення першого запитання",
    "transcription_ms": "Надсилання відповіді → розпізнаний текст",
    "ai_text_ms": "Надсилання відповіді → текст наступного запитання",
    "audio_ms": "Надсилання відповіді → озвучення наступного запитання",
    "finish_ms": "Остання відповідь → підсумковий результат",
    "pdf_ready_ms": "Завершення → PDF-звіт доступний",
    "feedback_get_ms": "Отримання результату (GET /feedback)",
}


def fmt(value):
    return "—" if value is None else f"{value:.0f}" if value >= 100 else f"{value:.1f}".replace(".", ",")


def build_summary(runs):
    answers = [a for r in runs for a in r["answers"] if "error" not in a]
    regular = [a for a in answers if "interview_finished_ms" not in a]
    finals = [a for a in answers if "interview_finished_ms" in a]
    return {
        "create_ms": stats([r["create_ms"] for r in runs]),
        "first_text": stats([r["first_question"].get("ai_text_ms") for r in runs]),
        "first_audio": stats([r["first_question"].get("audio_ms") for r in runs]),
        "transcription_ms": stats([a.get("transcription_ms") for a in answers]),
        "ai_text_ms": stats([a.get("ai_text_ms") for a in regular]),
        "audio_ms": stats([a.get("audio_ms") for a in regular]),
        "finish_ms": stats([a.get("interview_finished_ms") for a in finals]),
        "pdf_ready_ms": stats([r.get("pdf_ready_ms") for r in runs]),
        "feedback_get_ms": stats([r.get("feedback_get_ms") for r in runs]),
    }


def write_markdown(report):
    lines = [f"Виміряно: {report['measured_at']} · {report['providers']} · {report['interviews']} співбесід, "
             f"{report['answers_ok']} відповідей ({report['answers_failed']} з помилкою)", "",
             "!tcap Таблиця 4.x – Час відгуку під час проходження співбесіди",
             "| Етап | Кількість вимірювань | Медіана, мс | 95-й процентиль, мс | Максимум, мс |"]
    for key, label in LABELS.items():
        row = report["summary"].get(key)
        if row:
            lines.append(f"| {label} | {row['n']} | {fmt(row['median_ms'])} | {fmt(row['p95_ms'])} | {fmt(row['max_ms'])} |")
    server = report.get("server") or {}
    voice = {k: v for k, v in (server.get("voice_ai") or {}).items() if v and k.startswith("answer.")}
    if voice:
        names = {"validate_audio": "Перевірка аудіо (ffprobe)", "transcribe_evaluate": "Gemini: розпізнавання й оцінка",
                 "generate_question": "Gemini: генерація запитання", "generate_summary": "Gemini: підсумок співбесіди",
                 "tts": "Gemini TTS: озвучення", "total": "Усього в сервісі співбесіди"}
        lines += ["", "!tcap Таблиця 4.x – Розподіл часу обробки відповіді за етапами (сервіс співбесіди)",
                  "| Етап | Кількість | Медіана, мс | 95-й процентиль, мс |"]
        for key, row in voice.items():
            name = key.split(".", 1)[1]
            lines.append(f"| {names.get(name, name)} | {row['n']} | {fmt(row['median_ms'])} | {fmt(row['p95_ms'])} |")
    (OUT / "latency.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--interviews", type=int, default=3, help="number of interviews (default 3)")
    parser.add_argument("--answers", type=int, default=15, help="answers per interview, max 15 (default: full)")
    parser.add_argument("--answer", type=Path, help="WebM/Opus answer file (default: synthesized English speech)")
    parser.add_argument("--language", default="en", choices=["en", "uk"])
    parser.add_argument("--focus", default="behavioral")
    parser.add_argument("--providers", default="GEMINI", help="label stored with the results (GEMINI or FAKE)")
    args = parser.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    audio_path = args.answer or synthesize_answer(OUT / "fixtures" / "answer-en.webm")
    audio = audio_path.read_bytes()
    since = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    email = f"latency-{uuid.uuid4().hex[:12]}@example.com"
    status, account = call("POST", "/auth/register", {"email": email, "password": PASSWORD})
    if status != 201:
        raise SystemExit(f"Stack not reachable at {BASE} or registration failed: {status}")
    token = account["token"]
    status, _ = call("PUT", "/profile", {"name": "Latency", "surname": "Probe", "phoneNumber": "+380501234567",
                                         "yearsOfExperience": 3, "techStack": ["Go", "PostgreSQL"], "resume": ""}, token)
    if status != 200:
        raise SystemExit(f"Profile update failed: {status}")

    start_body = {"level": "middle", "position": "backend", "focus": args.focus, "language": args.language}
    runs = []
    for number in range(args.interviews):
        print(f"interview {number + 1}/{args.interviews} ...", flush=True)
        try:
            run = asyncio.run(run_interview(token, audio, min(args.answers, 15), start_body))
        except Exception as exc:  # keep partial results
            print(f"  failed: {exc}")
            continue
        runs.append(run)
        errors = [a["error"] for a in run["answers"] if "error" in a]
        print(f"  {len(run['answers'])} answers, first question {run['first_question'].get('audio_ms')} ms"
              + (f", errors: {errors}" if errors else ""))

    answers = [a for r in runs for a in r["answers"]]
    report = {
        "measured_at": dt.datetime.now().isoformat(timespec="seconds"), "base_url": BASE,
        "providers": args.providers, "answer_file": str(audio_path), "answer_bytes": len(audio),
        "interviews": len(runs), "answers_ok": sum("error" not in a for a in answers),
        "answers_failed": sum("error" in a for a in answers),
        "summary": build_summary(runs) if runs else {},
        "server": server_timings(since, {r["interview_id"] for r in runs}),
        "runs": runs,
    }
    (OUT / "latency.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(report)
    print(f"\nResults: {OUT / 'latency.md'}")
    for key, row in report["summary"].items():
        if row:
            print(f"  {LABELS[key]}: median {row['median_ms']} ms, p95 {row['p95_ms']} ms (n={row['n']})")
    return 0 if runs else 1


if __name__ == "__main__":
    sys.exit(main())
