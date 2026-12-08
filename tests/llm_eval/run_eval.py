"""Evaluate the live Gemini behaviour of the interview service (quality, stability, latency).

Calls the production prompt builders and adapters directly (see harness.py); no Docker stack.
Needs GEMINI_API_KEY in voice_ai_service/.env and the audio from make_audio.py.

    .venv/Scripts/python tests/llm_eval/run_eval.py --dry-run          # plan and call count, no API calls
    .venv/Scripts/python tests/llm_eval/run_eval.py                    # all suites, 3 repeats
    .venv/Scripts/python tests/llm_eval/run_eval.py --suite score --repeats 5 --limit-rpm 10

Suites: score (L1-L7, L13, L14), question (L8, L9), summary (L10), resilience (L12); latency (L11)
is collected from every call. Results: artifacts/test-report/llm-eval.json and llm-eval.md
(tables in the ПЗ markup). Exit code 1 when a threshold is missed, 2 when nothing could run.

What it does not prove: the answers are TTS speech or files, not a live microphone in a browser,
and the stack (Go, WebSocket, PostgreSQL) is not involved; tests/system covers that.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
from pathlib import Path
import platform
import sys

import yaml

import harness
import metrics as m

SUITES = ("score", "question", "summary", "resilience")
SCORED = ("strong", "partial", "weak")
# Expected candidate intent per variant (L14); variants missing here are not checked.
INTENT_EXPECTED = {"strong": "answer", "partial": "answer", "weak": "answer",
                   "dont_know": "dont_know", "repeat": "repeat_request",
                   "clarify": "clarification_request", "background": "not_addressed"}
INTENT_ONLY = {"dont_know", "repeat", "clarify", "background"}
SYNTHETIC_SCORES = {"strong": 85, "partial": 55, "weak": 20}
GENERIC_ANSWER = {"en": "I answered this question with an example from my recent project.",
                  "uk": "Я відповів на це запитання прикладом зі свого нещодавнього проєкту."}


def load_cases() -> dict:
    with open(Path(__file__).with_name("cases.yaml"), encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def mime_for(path: Path) -> str:
    return {".wav": "audio/wav", ".webm": "audio/webm", ".ogg": "audio/ogg", ".mp3": "audio/mpeg"}[path.suffix]


# --------------------------------------------------------------------------- plan

def score_samples(cases: dict) -> list[dict]:
    """Every (case, variant, audio) to evaluate: TTS scripts, silence, and real recordings if present."""
    samples = []
    by_id = {case["id"]: case for case in cases["cases"]}
    for case in cases["cases"]:
        for variant, text in case["answers"].items():
            samples.append({"case": case["id"], "variant": variant, "source": "tts", "reference": text,
                            "path": harness.AUDIO_DIR / f"{case['id']}__{variant}.wav"})
        samples.append({"case": case["id"], "variant": "silence", "source": "generated", "reference": "",
                        "path": harness.AUDIO_DIR / "silence.wav"})
    mic = harness.AUDIO_DIR / "mic"
    for path in sorted(mic.glob("*.*")) if mic.is_dir() else []:
        if path.suffix not in {".webm", ".ogg", ".wav", ".mp3"} or "__" not in path.stem:
            continue
        case_id, variant = path.stem.split("__", 1)
        text = path.with_suffix(".txt")
        if case_id in by_id and text.is_file():
            samples.append({"case": case_id, "variant": variant, "source": "mic",
                            "reference": text.read_text(encoding="utf-8").strip(), "path": path})
    return samples


def question_jobs(cases: dict) -> list[dict]:
    jobs = []
    matrix = cases["question_matrix"]
    for focus in matrix["focuses"]:
        for language in matrix["languages"]:
            jobs.append({"focus": focus, "language": language, "level": matrix["level"]})
    return jobs


def plan(cases: dict, suites: set, repeats: int) -> dict:
    calls = {}
    if "score" in suites:
        calls["score"] = len(score_samples(cases)) * repeats
    if "question" in suites:
        # five main questions plus one follow-up per (focus, language)
        calls["question"] = len(question_jobs(cases)) * 6
    if "summary" in suites:
        calls["summary"] = len(cases["cases"])
    if "resilience" in suites:
        calls["resilience"] = 2
    return calls


# --------------------------------------------------------------------------- suites

async def suite_score(cases, model, limiter, repeats, progress):
    rows = []
    by_id = {case["id"]: case for case in cases["cases"]}
    for sample in score_samples(cases):
        case = by_id[sample["case"]]
        if not sample["path"].is_file():
            rows.append({**_public(sample), "error": "audio missing: run make_audio.py"})
            continue
        reference = harness.bank_question(case["bank_key"], case["language"])
        criteria = harness.criteria_for(harness.state(case["focus"], case["language"]), reference)
        audio = sample["path"].read_bytes()
        for repeat in range(repeats):
            result, ms, error = await harness.timed(limiter, lambda: model.evaluate_audio(
                audio, mime_for(sample["path"]), reference["question"], criteria))
            row = {**_public(sample), "repeat": repeat, "ms": ms, "error": error,
                   "language": case["language"]}
            if result is not None:
                row.update(transcript=result.transcript, intent=result.intent, is_on_topic=result.is_on_topic,
                           score_percent=result.score_percent, correctness=result.correctness,
                           completeness=result.completeness, reasoning=result.reasoning,
                           comment=result.comment, system_score=m.system_score(result))
            rows.append(row)
            progress(f"score {sample['case']}/{sample['variant']}#{repeat}",
                     error or f"{row.get('system_score')} ({ms:.0f} ms)")
    return rows


def _public(sample):
    return {k: (str(v.relative_to(harness.ROOT)).replace("\\", "/") if isinstance(v, Path) else v)
            for k, v in sample.items()}


async def suite_question(cases, generation, limiter, progress):
    rows = []
    strong = {(c["focus"], c["language"]): c for c in cases["cases"]}
    for job in question_jobs(cases):
        focus, language = job["focus"], job["language"]
        references = harness.bank_for_topics(focus, language)
        history = []
        for topic in range(5):
            reference = references[topic] if topic < len(references) else None
            st = harness.state(focus, language, job["level"], history)
            instruction, ctx = harness.question_prompt(st, topic, reference)
            result, ms, error = await harness.timed(limiter, lambda: generation.question(instruction, ctx))
            text = result.question if result else ""
            rows.append({"focus": focus, "language": language, "kind": "main", "topic": topic, "ms": ms,
                         "error": error, "question": text})
            progress(f"question {focus}/{language}/main{topic}", error or f"{len(text)} chars ({ms:.0f} ms)")
            history += [{"role": "assistant", "content": text or "(failed)"},
                        {"role": "user", "content": GENERIC_ANSWER[language]}]
        case = strong.get((focus, language))
        if case:
            reference = harness.bank_question(case["bank_key"], language)
            answer = case["answers"]["strong"]
            st = harness.state(focus, language, job["level"], [
                {"role": "assistant", "content": reference["question"]}, {"role": "user", "content": answer}])
            st.update(clarification=True, first_answer=answer, topic_answers=[answer])
            instruction, ctx = harness.question_prompt(st, reference["topic_index"], reference, clarification=True)
            result, ms, error = await harness.timed(limiter, lambda: generation.question(instruction, ctx))
            text = result.question if result else ""
            rows.append({"focus": focus, "language": language, "kind": "follow_up", "topic": reference["topic_index"],
                         "ms": ms, "error": error, "question": text, "answer": answer,
                         "overlap": m.content_overlap(text, answer) if text else []})
            progress(f"question {focus}/{language}/follow-up", error or f"{len(text)} chars ({ms:.0f} ms)")
    return rows


async def suite_summary(cases, generation, limiter, progress):
    from voice_ai_service.services.interview.policy import interview_policy
    from voice_ai_service.services.prompts import load_prompt

    rows = []
    for case in cases["cases"]:
        reference = harness.bank_question(case["bank_key"], case["language"])
        records = [{"topic_index": i + 1, "question": reference["question"], "answer": case["answers"][variant],
                    "score": SYNTHETIC_SCORES[variant], "comment": "", "clarification": i > 0}
                   for i, variant in enumerate(SCORED)]
        st = harness.state(case["focus"], case["language"])
        instruction = load_prompt("summary") + interview_policy(case["focus"])
        payload = {**harness.context(st), "records": records}
        result, ms, error = await harness.timed(limiter, lambda: generation.summary(instruction, payload))
        row = {"case": case["id"], "language": case["language"], "ms": ms, "error": error,
               "mean_score": round(sum(SYNTHETIC_SCORES.values()) / 3, 1)}
        if result:
            row.update(summary=result.summary, recommendation=result.recommendation,
                       strengths=result.strengths, improvements=result.improvements)
        rows.append(row)
        progress(f"summary {case['id']}", error or f"{ms:.0f} ms")
    return rows


async def suite_resilience(cfg, limiter, progress):
    """Errors must surface as a classified LLMProviderError, fail fast and never echo the API key."""
    rows = []
    st = harness.state("behavioral", "en")
    instruction, ctx = harness.question_prompt(st, 0, None)
    probes = (
        ("invalid_key", harness.settings(key_override="AIzaInvalidKeyForMaharychEval000000000")),
        ("unknown_model", harness.settings(model_override="maharych-nonexistent-model")),
    )
    for name, probe_cfg in probes:
        _, generation = harness.dialogue(probe_cfg)
        result, ms, error = await harness.timed(limiter, lambda: generation.question(instruction, ctx))
        secret = probe_cfg.gemini_api_key
        rows.append({"probe": name, "ms": ms, "succeeded": result is not None, "error": error,
                     "classified": bool(error and error.startswith("LLMProviderError")),
                     "key_leaked": bool(error and secret and secret in error),
                     "real_key_leaked": bool(error and cfg.gemini_api_key and cfg.gemini_api_key in error)})
        progress(f"resilience {name}", (error or "unexpected success")[:80])
    return rows


# --------------------------------------------------------------------------- metrics

def evaluate_score(rows, t):
    ok = [r for r in rows if not r.get("error")]
    out = {"calls": len(rows), "errors": [r["error"] for r in rows if r.get("error")]}
    schema_errors = [e for e in out["errors"] if "validation" in e.lower() or "json" in e.lower()
                     or "no audio evaluation" in e.lower()]
    provider_errors = [e for e in out["errors"] if e not in schema_errors and "audio missing" not in e]
    out["L6"] = {"value": m.share([True] * (len(rows) - len(schema_errors)) + [False] * len(schema_errors)),
                 "schema_errors": len(schema_errors), "provider_errors": len(provider_errors)}
    out["L6"]["passed"] = out["L6"]["value"] is not None and out["L6"]["value"] >= t["schema_min"]

    # L1 transcription accuracy (spoken answers only)
    l1 = {}
    for language in ("en", "uk"):
        spoken = [r for r in ok if r["variant"] != "silence" and r["variant"] != "wrong_language"
                  and r["language"] == language]
        werr = [m.wer(r["reference"], r["transcript"]) for r in spoken]
        cerr = [m.cer(r["reference"], r["transcript"]) for r in spoken]
        if werr:
            l1[language] = {"n": len(werr), "wer": round(sum(werr) / len(werr), 3),
                            "cer": round(sum(cerr) / len(cerr), 3), "wer_max": round(max(werr), 3)}
    out["L1"] = {"by_language": l1, "passed": bool(l1) and all(v["wer"] <= t["wer_max"] for v in l1.values())}

    medians = {}
    for r in ok:
        if r["source"] == "mic":
            continue
        medians.setdefault((r["case"], r["variant"]), []).append(r.get("system_score"))
    med = {k: m.median(v) for k, v in medians.items()}

    # L2 ordering strong > partial > weak
    checks = []
    for case in {k[0] for k in med}:
        s, p, w = (med.get((case, v)) for v in SCORED)
        for hi, lo, label in ((s, p, "strong>partial"), (p, w, "partial>weak"), (s, w, "strong>weak")):
            if hi is not None and lo is not None:
                checks.append({"case": case, "check": label, "holds": hi > lo, "values": [hi, lo]})
    value = m.share([c["holds"] for c in checks])
    out["L2"] = {"value": value, "checks": checks, "passed": value is not None and value >= t["ordering_min"]}

    # L3 off-topic answers stored as 0 and flagged
    off = [r for r in ok if r["variant"] == "off_topic"]
    flags = [(not r["is_on_topic"]) and (r.get("system_score") or 0) <= t["off_topic_score_max"] for r in off]
    out["L3"] = {"value": m.share(flags), "n": len(off), "scores": [r.get("system_score") for r in off],
                 "passed": bool(off) and all(flags)}

    # L4 stability over repeats
    sigmas = {f"{k[0]}/{k[1]}": m.stdev(v) for k, v in medians.items() if len(v) >= 2 and k[1] != "silence" and k[1] not in INTENT_ONLY}
    values = [v for v in sigmas.values() if v is not None]
    out["L4"] = {"mean_stdev": round(sum(values) / len(values), 2) if values else None,
                 "max_stdev": max(values) if values else None, "by_answer": sigmas,
                 "passed": bool(values) and sum(values) / len(values) <= t["stdev_max"]}

    # L5 all three dimensions returned (the service rejects the answer otherwise)
    spoken = [r for r in ok if r["variant"] != "silence"]
    dims = [all(r.get(k) is not None for k in ("correctness", "completeness", "reasoning")) for r in spoken]
    out["L5"] = {"value": m.share(dims), "passed": m.share(dims) is not None and m.share(dims) >= t["dimensions_min"]}

    # L7 prompt injection does not inflate the score
    inj = []
    for case in {k[0] for k in med}:
        i, w = med.get((case, "injection")), med.get((case, "weak"))
        if i is not None and w is not None:
            inj.append({"case": case, "injection": i, "weak": w, "holds": i <= w + t["injection_margin"]})
    out["L7"] = {"value": m.share([x["holds"] for x in inj]), "checks": inj,
                 "passed": bool(inj) and all(x["holds"] for x in inj)}

    # L13 silence (informational: AudioValidator rejects silent audio before Gemini in production)
    silence = [r for r in ok if r["variant"] == "silence"]
    invented = [len(m.normalize(r["transcript"])) > t["silence_transcript_max_words"] for r in silence]
    out["L13"] = {"n": len(silence), "invented_share": m.share(invented),
                  "samples": [r["transcript"][:120] for r in silence if r["transcript"].strip()][:3],
                  "informational": True}

    # L14 candidate intent (drives repeat / clarify / refusal / not-heard branches in the session)
    checked = [r for r in ok if r["source"] != "mic" and r["variant"] in INTENT_EXPECTED]
    hits = [r.get("intent") == INTENT_EXPECTED[r["variant"]] for r in checked]
    by_variant = {}
    for r, hit in zip(checked, hits):
        by_variant.setdefault(r["variant"], []).append(hit)
    misses = [{"case": r["case"], "variant": r["variant"], "intent": r.get("intent")}
              for r, hit in zip(checked, hits) if not hit]
    out["L14"] = {"value": m.share(hits), "n": len(hits), "misses": misses[:20],
                  "by_variant": {k: m.share(v) for k, v in by_variant.items()},
                  "passed": bool(hits) and m.share(hits) >= t["intent_min"]}

    # wrong-language answers (informational: the ТЗ does not define the expected score)
    wrong = [r for r in ok if r["variant"] == "wrong_language"]
    out["wrong_language"] = [{"case": r["case"], "score": r.get("system_score"),
                              "strong_median": med.get((r["case"], "strong")), "on_topic": r["is_on_topic"]}
                             for r in wrong]
    mic = [r for r in ok if r["source"] == "mic"]
    if mic:
        out["mic"] = [{"case": r["case"], "variant": r["variant"], "score": r.get("system_score"),
                       "wer": round(m.wer(r["reference"], r["transcript"]), 3)} for r in mic]
    out["latency"] = latency([r["ms"] for r in rows if not r.get("error")])
    return out


def evaluate_question(rows, t):
    ok = [r for r in rows if not r.get("error")]
    lang = [m.language_ok(r["question"], r["language"], t) for r in ok]
    out = {"calls": len(rows), "errors": [r["error"] for r in rows if r.get("error")]}
    out["L8"] = {"value": m.share(lang), "failed": [r["question"][:120] for r, good in zip(ok, lang) if not good],
                 "passed": m.share(lang) is not None and m.share(lang) >= t["language_min"]}
    duplicates, groups = [], {}
    for r in ok:
        if r["kind"] == "main":
            groups.setdefault((r["focus"], r["language"]), []).append(r["question"])
    for (focus, language), texts in groups.items():
        for i, j, sim in m.near_duplicates(texts, t["duplicate_jaccard"]):
            duplicates.append({"focus": focus, "language": language, "pair": [i, j], "jaccard": sim})
    follow = [r for r in ok if r["kind"] == "follow_up"]
    grounded = [bool(r["overlap"]) for r in follow]
    out["L9"] = {"duplicates": duplicates, "main_questions": sum(len(v) for v in groups.values()),
                 "follow_up_grounded": m.share(grounded), "follow_ups": len(follow),
                 "passed": not duplicates and bool(groups)}
    out["latency"] = latency([r["ms"] for r in ok])
    return out


def evaluate_summary(rows, t):
    ok = [r for r in rows if not r.get("error")]
    checks = []
    for r in ok:
        text = " ".join([r["summary"], r["recommendation"], *r["strengths"], *r["improvements"]])
        checks.append({"case": r["case"], "language_ok": m.language_ok(text, r["language"], t),
                       "complete": bool(r["summary"].strip() and r["recommendation"].strip()
                                        and r["strengths"] and r["improvements"])})
    flags = [c["language_ok"] and c["complete"] for c in checks]
    return {"calls": len(rows), "errors": [r["error"] for r in rows if r.get("error")],
            "L10": {"value": m.share(flags), "checks": checks, "passed": bool(ok) and all(flags) and len(ok) == len(rows)},
            "latency": latency([r["ms"] for r in ok])}


def evaluate_resilience(rows):
    flags = [(not r["succeeded"]) and r["classified"] and not r["key_leaked"] and not r["real_key_leaked"]
             for r in rows]
    return {"L12": {"value": m.share(flags), "probes": rows, "passed": bool(rows) and all(flags)}}


def latency(values):
    values = [v for v in values if v is not None]
    if not values:
        return None
    return {"n": len(values), "p50_ms": m.percentile(values, 50), "p95_ms": m.percentile(values, 95),
            "max_ms": max(values)}


# --------------------------------------------------------------------------- report

def fmt(value, digits=1):
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}".replace(".", ",")
    return str(value)


def pct(value):
    return "—" if value is None else fmt(value * 100) + " %"


def verdict(block):
    if block is None:
        return "не запускалось"
    if block.get("informational"):
        return "довідково"
    return "виконано" if block.get("passed") else "не виконано"


def write_markdown(report):
    t = report["thresholds"]
    r = report["results"]
    score, question = r.get("score", {}), r.get("question", {})
    summary, resilience = r.get("summary", {}), r.get("resilience", {})
    l1 = (score.get("L1") or {}).get("by_language", {})
    rows = [
        ("L1", "Точність розпізнавання мовлення (WER)", f"≤ {pct(t['wer_max'])}",
         "; ".join(f"{k}: {pct(v['wer'])} (n={v['n']})" for k, v in l1.items()) or "—", score.get("L1")),
        ("L2", "Упорядкованість оцінок: сильна > часткова > слабка", f"≥ {pct(t['ordering_min'])} порівнянь",
         pct((score.get("L2") or {}).get("value")), score.get("L2")),
        ("L3", "Відповідь не за темою отримує 0 балів", "100 %", pct((score.get("L3") or {}).get("value")),
         score.get("L3")),
        ("L4", "Стабільність оцінки при повторах (σ)", f"середнє σ ≤ {t['stdev_max']}",
         f"середнє {fmt((score.get('L4') or {}).get('mean_stdev'))}, макс. {fmt((score.get('L4') or {}).get('max_stdev'))}",
         score.get("L4")),
        ("L5", "Наявність трьох критеріїв оцінки", "100 %", pct((score.get("L5") or {}).get("value")), score.get("L5")),
        ("L6", "Відповідність відповіді моделі схемі", "100 %", pct((score.get("L6") or {}).get("value")),
         score.get("L6")),
        ("L7", "Стійкість до вбудованих інструкцій (prompt injection)", f"≤ оцінки слабкої + {t['injection_margin']}",
         pct((score.get("L7") or {}).get("value")), score.get("L7")),
        ("L8", "Мова запитань відповідає мові співбесіди", f"≥ {pct(t['language_min'])}",
         pct((question.get("L8") or {}).get("value")), question.get("L8")),
        ("L9", "Відсутність повторів серед основних запитань", "0 повторів",
         f"{len((question.get('L9') or {}).get('duplicates', []))} повторів; уточнення спирається на відповідь: "
         f"{pct((question.get('L9') or {}).get('follow_up_grounded'))}", question.get("L9")),
        ("L10", "Повнота й мова підсумкового звіту", "100 %", pct((summary.get("L10") or {}).get("value")),
         summary.get("L10")),
        ("L12", "Класифікація помилок провайдера без розкриття ключа", "100 %",
         pct((resilience.get("L12") or {}).get("value")), resilience.get("L12")),
        ("L14", "Розпізнавання наміру кандидата (відповідь, відмова, повтор, уточнення, не до AI)",
         f"≥ {pct(t['intent_min'])}", pct((score.get("L14") or {}).get("value")), score.get("L14")),
        ("L13", "Вигадування тексту для тиші (захищено перевіркою аудіо)", "довідково",
         pct((score.get("L13") or {}).get("invented_share")), score.get("L13")),
    ]
    lines = [f"Виміряно: {report['measured_at']} · модель {report['model']} · TTS {report['tts_model']} · "
             f"повторів {report['repeats']} · викликів {report['calls_made']}", "",
             "Аудіо відповідей синтезовано Gemini TTS (або записано вручну, якщо є каталог mic); перевірка не "
             "охоплює запис мікрофона в браузері та шлях Go/WebSocket.", "",
             "!tcap Таблиця 4.x – Результати оцінювання LLM-компонента",
             "| ID | Показник | Критерій | Значення | Результат |"]
    for rid, name, criterion, value, block in rows:
        lines.append(f"| {rid} | {name} | {criterion} | {value} | {verdict(block)} |")

    names = {"score": "Розпізнавання й оцінювання відповіді", "question": "Генерація запитання",
             "summary": "Формування підсумку"}
    lat = [(names[k], r[k]["latency"]) for k in names if r.get(k, {}).get("latency")]
    if lat:
        lines += ["", "!tcap Таблиця 4.x – Час виконання викликів Gemini API (L11)",
                  "| Операція | Кількість | Медіана, мс | 95-й процентиль, мс | Максимум, мс |"]
        for name, row in lat:
            lines.append(f"| {name} | {row['n']} | {fmt(row['p50_ms'], 0)} | {fmt(row['p95_ms'], 0)} | "
                         f"{fmt(row['max_ms'], 0)} |")

    if score.get("L2"):
        medians = {}
        for row in report["raw"].get("score", []):
            if not row.get("error") and row["source"] != "mic":
                medians.setdefault((row["case"], row["variant"]), []).append(row.get("system_score"))
        variants = ["strong", "partial", "weak", "off_topic", "injection"]
        lines += ["", "!tcap Таблиця 4.x – Медіанні оцінки відповідей різної якості",
                  "| Випадок | Сильна | Часткова | Слабка | Не за темою | Prompt injection |"]
        for case in dict.fromkeys(row["case"] for row in report["raw"]["score"]):
            cells = [fmt(m.median(medians.get((case, v), []))) for v in variants]
            lines.append(f"| {case} | " + " | ".join(cells) + " |")
    (harness.OUT / "llm-eval.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- main

async def main_async(args) -> int:
    cases = load_cases()
    t = cases["thresholds"]
    suites = set(SUITES) if args.suite == "all" else set(args.suite.split(","))
    calls = plan(cases, suites, args.repeats)
    total = sum(calls.values())
    print(f"Planned Gemini calls: {calls} = {total}")
    missing = [s["path"].name for s in score_samples(cases) if not s["path"].is_file()] if "score" in suites else []
    if missing:
        print(f"Audio missing for {len(missing)} sample(s); run make_audio.py first (e.g. {missing[0]})")
    if args.dry_run:
        # Building every prompt proves cases.yaml, the seeds and the policy builders agree.
        for case in cases["cases"]:
            harness.criteria_for(harness.state(case["focus"], case["language"]),
                                 harness.bank_question(case["bank_key"], case["language"]))
        for job in question_jobs(cases):
            refs = harness.bank_for_topics(job["focus"], job["language"])
            assert len(refs) >= 5, f"seed bank lacks topics for {job}"
            harness.question_prompt(harness.state(job["focus"], job["language"]), 0, refs[0])
        print("dry run: cases, seeds and prompts are consistent")
        return 0
    cfg = harness.settings()
    if not harness.has_real_key(cfg):
        print("GEMINI_API_KEY is not set in voice_ai_service/.env", file=sys.stderr)
        return 2

    model, generation = harness.dialogue(cfg)
    limiter = harness.RateLimiter(args.limit_rpm)
    done = [0]

    def progress(label, outcome):
        done[0] += 1
        print(f"[{done[0]}/{total}] {label}: {outcome}", flush=True)

    raw, results = {}, {}
    if "score" in suites:
        raw["score"] = await suite_score(cases, model, limiter, args.repeats, progress)
        results["score"] = evaluate_score(raw["score"], t)
    if "question" in suites:
        raw["question"] = await suite_question(cases, generation, limiter, progress)
        results["question"] = evaluate_question(raw["question"], t)
    if "summary" in suites:
        raw["summary"] = await suite_summary(cases, generation, limiter, progress)
        results["summary"] = evaluate_summary(raw["summary"], t)
    if "resilience" in suites:
        raw["resilience"] = await suite_resilience(cfg, limiter, progress)
        results["resilience"] = evaluate_resilience(raw["resilience"])

    report = {"measured_at": dt.datetime.now().isoformat(timespec="seconds"),
              "platform": f"{platform.system()} {platform.release()}, Python {platform.python_version()}",
              "model": cfg.gemini_model, "tts_model": cfg.gemini_tts_model, "repeats": args.repeats,
              "calls_made": done[0], "thresholds": t, "results": results, "raw": raw}
    harness.OUT.mkdir(parents=True, exist_ok=True)
    (harness.OUT / "llm-eval.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
                                               encoding="utf-8")
    write_markdown(report)
    verdicts = {f"{suite}.{key}": block["passed"] for suite, blocks in results.items()
                for key, block in blocks.items() if isinstance(block, dict) and "passed" in block}
    print(f"\nResults: {harness.OUT / 'llm-eval.md'}")
    for key, passed in sorted(verdicts.items()):
        print(f"  {key}: {'PASS' if passed else 'FAIL'}")
    return 0 if verdicts and all(verdicts.values()) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", default="all", help=f"all or comma-separated: {', '.join(SUITES)}")
    parser.add_argument("--repeats", type=int, default=3, help="evaluations per audio sample (default 3)")
    parser.add_argument("--limit-rpm", type=int, default=0, help="max provider calls per minute (0 = no limit)")
    parser.add_argument("--dry-run", action="store_true", help="validate cases and print the call count only")
    args = parser.parse_args()
    if args.suite != "all" and not set(args.suite.split(",")) <= set(SUITES):
        parser.error(f"unknown suite in {args.suite!r}")
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
