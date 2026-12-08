"""Synthesize the answer scripts of cases.yaml into speech fixtures (Gemini TTS, cached).

    .venv/Scripts/python tests/llm_eval/make_audio.py            # only missing or changed scripts
    .venv/Scripts/python tests/llm_eval/make_audio.py --force    # re-synthesize everything
    .venv/Scripts/python tests/llm_eval/make_audio.py --dry-run  # list what would be synthesized

Output: tests/llm_eval/audio/<case>__<variant>.wav plus manifest.json (script hash per file),
so editing a script re-synthesizes only that file. `silence` is generated locally.

Real recordings (more realistic than TTS) go next to them as
tests/llm_eval/audio/mic/<case>__<variant>.webm with the spoken text in <same name>.txt;
run_eval.py picks them up automatically. Keep them out of git (the folder is ignored).
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys

import yaml

import harness

VOICES = {"en": "daniel", "uk": "anna"}


def load_cases():
    with open(harness.Path(__file__).with_name("cases.yaml"), encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def digest(text: str, language: str, voice: str) -> str:
    return hashlib.sha256(f"{voice}|{language}|{text}".encode("utf-8")).hexdigest()[:16]


def planned(cases: dict, manifest: dict, force: bool):
    for case in cases["cases"]:
        for variant, text in case["answers"].items():
            # A wrong-language answer is spoken in the other language.
            language = ("en" if case["language"] == "uk" else "uk") if variant == "wrong_language" else case["language"]
            name = f"{case['id']}__{variant}.wav"
            key = digest(text, language, VOICES[language])
            if force or manifest.get(name) != key or not (harness.AUDIO_DIR / name).is_file():
                yield name, text, language, key


async def main_async(args) -> int:
    cases = load_cases()
    harness.AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    manifest_path = harness.AUDIO_DIR / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    silence = harness.AUDIO_DIR / "silence.wav"
    if not silence.is_file():
        silence.write_bytes(harness.silent_wav())

    jobs = list(planned(cases, manifest, args.force))
    print(f"{len(jobs)} TTS call(s) needed; {len(manifest)} cached")
    if args.dry_run or not jobs:
        for name, *_ in jobs:
            print("  would synthesize", name)
        return 0
    cfg = harness.settings()
    if not harness.has_real_key(cfg):
        print("GEMINI_API_KEY is not set in voice_ai_service/.env", file=sys.stderr)
        return 2
    limiter = harness.RateLimiter(args.limit_rpm)
    failed = 0
    for name, text, language, key in jobs:
        audio, ms, error = await harness.timed(
            limiter, lambda: harness.synthesize_wav(cfg, text, language, VOICES[language]))
        if error:
            failed += 1
            print(f"  {name}: FAILED {error}")
            continue
        (harness.AUDIO_DIR / name).write_bytes(audio)
        manifest[name] = key
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
        print(f"  {name}: {len(audio) // 1024} KiB in {ms:.0f} ms")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit-rpm", type=int, default=8, help="max TTS calls per minute (default 8)")
    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
