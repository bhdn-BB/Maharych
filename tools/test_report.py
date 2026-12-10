"""Run every automated test suite with coverage and write one summary.

Output (artifacts/test-report/):
    summary.json   machine-readable results
    summary.md     tables in the explanatory-note (ПЗ) markup, ready to paste
    logs/*.log     raw output of every step

Usage (from the repository root):
    python tools/test_report.py            # unit tests + static checks + coverage
    python tools/test_report.py --system   # also black-box tests against a running stack
    python tools/test_report.py --system --lighthouse   # plus Lighthouse scores (needs Chrome)
    python tools/test_report.py --only go,python
    python tools/test_report.py --system --live-ai   # also T09/T10 (answers scored by real Gemini)
    python tools/test_report.py --llm               # LLM evaluation with real Gemini (tests/llm_eval)

The unit suites substitute Gemini, Google and (where marked) PostgreSQL /
RabbitMQ. `--llm` and `--live-ai` call the real Gemini API (key in
voice_ai_service/.env) but still use recorded or synthesized speech, so none of
this proves the live microphone -> Gemini -> PDF flow; the report says so.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "test-report"
LOGS = OUT / "logs"
GROUPS = ("go", "python", "worker", "frontend", "system", "lighthouse", "llm")
LIGHTHOUSE = "lighthouse@12.6.0"
LIGHTHOUSE_PAGES = {"Головна": "/", "Вхід": "/login"}


# --------------------------------------------------------------------------- tools

def find_go():
    found = shutil.which("go")
    if found:
        return found, {}
    for candidate in sorted((ROOT / ".tools").glob("go*/go/bin/go*"), reverse=True):
        if candidate.stem == "go":
            tools = ROOT / ".tools"
            # `go test -cover` re-invokes `go` from PATH for packages without tests.
            env = {"GOTOOLCHAIN": "local", "PATH": str(candidate.parent) + os.pathsep + os.environ.get("PATH", "")}
            if (tools / "gomodcache").is_dir():
                env["GOMODCACHE"] = str(tools / "gomodcache")
            if (tools / "gocache").is_dir():
                env["GOCACHE"] = str(tools / "gocache")
            return str(candidate), env
    return None, {}


def find_python():
    """Prefer the repository virtualenv, which carries the service requirements."""
    for candidate in (ROOT / ".venv/Scripts/python.exe", ROOT / ".venv/bin/python"):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def node_bin(package, script):
    path = ROOT / "frontend/node_modules" / package / script
    return path if path.is_file() else None


# --------------------------------------------------------------------------- runner

def run(name, cmd, cwd, env=None):
    LOGS.mkdir(parents=True, exist_ok=True)
    log_path = LOGS / f"{name}.log"
    started = time.perf_counter()
    full_env = {**os.environ, **(env or {})}
    full_env.setdefault("PYTHONIOENCODING", "utf-8")
    print(f"  -> {name} ...", end="", flush=True)
    try:
        proc = subprocess.run([str(c) for c in cmd], cwd=cwd, env=full_env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
        output, code = proc.stdout + proc.stderr, proc.returncode
    except FileNotFoundError as exc:
        output, code = f"{exc}", 127
    seconds = time.perf_counter() - started
    log_path.write_text(output, encoding="utf-8")
    print(f" {'ok' if code == 0 else 'FAIL'} ({seconds:.1f}s)")
    return {"step": name, "exit_code": code, "passed": code == 0, "seconds": round(seconds, 1),
            "log": str(log_path.relative_to(ROOT)).replace("\\", "/")}, output


def skipped(name, reason):
    print(f"  -> {name} ... skipped ({reason})")
    return {"step": name, "skipped": reason}


# --------------------------------------------------------------------------- parsers

def parse_unittest(output):
    ran = re.search(r"Ran (\d+) tests? in ([\d.]+)s", output)
    result = {"tests": int(ran.group(1)) if ran else 0, "test_seconds": float(ran.group(2)) if ran else None,
              "failures": 0, "errors": 0, "skipped": 0}
    tail = output[-400:]
    for key in ("failures", "errors", "skipped"):
        match = re.search(rf"{key}=(\d+)", tail)
        if match:
            result[key] = int(match.group(1))
    result["passed_tests"] = result["tests"] - result["failures"] - result["errors"] - result["skipped"]
    return result


def parse_go_json(output):
    tests = {"pass": 0, "fail": 0, "skip": 0}
    packages, build_failures = {}, 0
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        action, pkg = event.get("Action"), event.get("Package", "")
        if action == "build-fail":
            build_failures += 1
        if event.get("Test") and action in tests:
            tests[action] += 1
        if action == "output":
            match = re.search(r"coverage: ([\d.]+)% of statements", event.get("Output", ""))
            if match:
                packages[pkg.rsplit("/", 1)[-1]] = float(match.group(1))
    return {"tests": sum(tests.values()), "passed_tests": tests["pass"], "failures": tests["fail"],
            "skipped": tests["skip"], "errors": build_failures, "package_coverage": packages}


def go_total(output):
    match = re.search(r"total:\s+\(statements\)\s+([\d.]+)%", output)
    return float(match.group(1)) if match else None


def python_coverage(json_path, group_depth):
    data = json.loads(json_path.read_text(encoding="utf-8"))
    totals = data["totals"]
    groups = {}
    for name, info in data["files"].items():
        parts = Path(name).parts
        key = "/".join(parts[:group_depth]) if len(parts) > group_depth else Path(name).stem
        summary = info["summary"]
        bucket = groups.setdefault(key, [0, 0])
        bucket[0] += summary["num_statements"]
        bucket[1] += summary["covered_lines"]
    return {
        "lines_percent": round(100 * totals["covered_lines"] / max(totals["num_statements"], 1), 1),
        "lines_and_branches_percent": round(totals["percent_covered"], 1),
        "statements": totals["num_statements"],
        "modules": {k: round(100 * c / s, 1) for k, (s, c) in sorted(groups.items()) if s},
    }


def parse_vitest(json_path):
    data = json.loads(json_path.read_text(encoding="utf-8"))
    return {"tests": data.get("numTotalTests", 0), "passed_tests": data.get("numPassedTests", 0),
            "failures": data.get("numFailedTests", 0), "skipped": data.get("numPendingTests", 0),
            "files": data.get("numTotalTestSuites", 0)}


LATENCY = re.compile(r"^\s*(?P<name>[^:\n]+): n=(?P<n>\d+) median=(?P<median>[\d.]+)ms "
                     r"p95=(?P<p95>[\d.]+)ms max=(?P<max>[\d.]+)ms", re.M)


def parse_latency(output):
    return [{"name": m["name"].strip().split(" ... ")[-1], "n": int(m["n"]), "median_ms": float(m["median"]),
             "p95_ms": float(m["p95"]), "max_ms": float(m["max"])} for m in LATENCY.finditer(output)]


# --------------------------------------------------------------------------- suites

def suite_go(report):
    go, env = find_go()
    if not go:
        report["go"] = {"steps": [skipped("go", "Go toolchain not found")]}
        return
    cwd = ROOT / "backend"
    steps = []
    step, _ = run("go-vet", [go, "vet", "./..."], cwd, env)
    steps.append(step)
    listed = subprocess.run([go, "list", "./src/internal/..."], cwd=cwd, env={**os.environ, **env},
                            capture_output=True, text=True)
    packages = [p for p in listed.stdout.split() if "/genproto" not in p]
    profile = OUT / "go-coverage.out"
    step, output = run("go-test", [go, "test", "-json", "-covermode=atomic", f"-coverprofile={profile}", *packages],
                       cwd, env)
    step.update(parse_go_json(output))
    steps.append(step)
    total = None
    if profile.is_file():
        _, func = run("go-cover-func", [go, "tool", "cover", "-func", profile], cwd, env)
        total = go_total(func)
        subprocess.run([go, "tool", "cover", f"-html={profile}", "-o", str(OUT / "go-coverage.html")],
                       cwd=cwd, env={**os.environ, **env}, capture_output=True)
    untested = sorted(p.rsplit("/", 1)[-1] for p in packages
                      if p.rsplit("/", 1)[-1] not in step.get("package_coverage", {}))
    report["go"] = {"steps": steps, "coverage_percent": total, "untested_packages": untested}


def suite_python(report, name, cwd, discover, group_depth):
    python = find_python()
    env = {"PYTHONPATH": "src"} if name == "python" else {}
    test_db = os.environ.get("TEST_DATABASE_URL", "")
    if name == "python" and test_db.startswith(("postgres://", "postgresql://")):
        # Go tests take a libpq URL; the interview service needs the asyncpg dialect of the same database.
        env["TEST_DATABASE_URL"] = "postgresql+asyncpg://" + test_db.split("://", 1)[1].split("?", 1)[0]
    if name == "worker" and "PDF_FONT_PATH" not in os.environ:
        # The worker defaults to the Linux DejaVu path; use a Unicode TTF present on this machine.
        for font in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf"):
            if Path(font).is_file():
                env["PDF_FONT_PATH"] = font
                break
    step, output = run(f"{name}-unittest", [python, "-m", "coverage", "run", "-m", "unittest", "discover", *discover],
                       cwd, env)
    step.update(parse_unittest(output))
    if "No module named coverage" in output:
        step["note"] = f"install coverage: {python} -m pip install coverage"
    coverage = None
    if step["tests"]:
        run(f"{name}-coverage-json", [python, "-m", "coverage", "json", "-q", "-o", OUT / f"{name}-coverage.json"],
            cwd, env)
        run(f"{name}-coverage-html", [python, "-m", "coverage", "html", "-q", "-d", OUT / f"{name}-coverage-html"],
            cwd, env)
        path = OUT / f"{name}-coverage.json"
        if path.is_file():
            coverage = python_coverage(path, group_depth)
    report[name] = {"steps": [step], "coverage": coverage, "interpreter": python}


def suite_frontend(report):
    cwd = ROOT / "frontend"
    node = shutil.which("node")
    vitest = node_bin("vitest", "vitest.mjs")
    if not node or not vitest:
        report["frontend"] = {"steps": [skipped("frontend", "node or frontend/node_modules missing")]}
        return
    steps = []
    eslint = node_bin("eslint", "bin/eslint.js")
    tsc = node_bin("typescript", "bin/tsc")
    if eslint:
        steps.append(run("frontend-eslint", [node, eslint, "."], cwd)[0])
    if tsc:
        steps.append(run("frontend-tsc", [node, tsc, "--noEmit"], cwd)[0])
    results = OUT / "vitest-results.json"
    has_coverage = (cwd / "node_modules/@vitest/coverage-v8").is_dir()
    cmd = [node, vitest, "run", "--reporter=default", "--reporter=json", f"--outputFile={results}"]
    if has_coverage:
        cmd += ["--coverage", f"--coverage.reportsDirectory={OUT / 'frontend-coverage'}"]
    step, _ = run("frontend-vitest", cmd, cwd)
    if results.is_file():
        step.update(parse_vitest(results))
    steps.append(step)
    coverage = None
    summary = OUT / "frontend-coverage/coverage-summary.json"
    if summary.is_file():
        data = json.loads(summary.read_text(encoding="utf-8"))
        coverage = {k: data["total"][k]["pct"] for k in ("lines", "statements", "branches", "functions")}
    report["frontend"] = {"steps": steps, "coverage": coverage,
                          "note": None if has_coverage else
                          "coverage provider missing: cd frontend && pnpm add -D @vitest/coverage-v8@3.2.4"}


def suite_system(report, live_ai=False):
    python = find_python()  # the .venv carries websockets for the WebSocket tests
    env = {"MAHARYCH_LIVE_AI": "1"} if live_ai else {}
    step, output = run("system-tests", [python, "-m", "unittest", "discover", "-s", "tests/system", "-v"], ROOT, env)
    step.update(parse_unittest(output))
    report["system"] = {"steps": [step], "latency": parse_latency(output),
                        "base_url": os.environ.get("MAHARYCH_BASE_URL", "http://127.0.0.1:8090")}


def suite_lighthouse(report):
    npx = shutil.which("npx")
    base = os.environ.get("MAHARYCH_BASE_URL", "http://127.0.0.1:8090").rstrip("/")
    if not npx:
        report["lighthouse"] = {"steps": [skipped("lighthouse", "npx not found")]}
        return
    pages, steps = [], []
    for label, path in LIGHTHOUSE_PAGES.items():
        target = OUT / f"lighthouse-{path.strip('/') or 'home'}.json"
        step, _ = run(f"lighthouse-{path.strip('/') or 'home'}",
                      [npx, "--yes", LIGHTHOUSE, base + path, "--preset=desktop", "--quiet", "--output=json",
                       f"--output-path={target}", "--chrome-flags=--headless=new"], ROOT)
        steps.append(step)
        if target.is_file():
            categories = json.loads(target.read_text(encoding="utf-8"))["categories"]
            pages.append({"page": label, "path": path,
                          **{k: round(v["score"] * 100) for k, v in categories.items() if v.get("score") is not None}})
    report["lighthouse"] = {"steps": steps, "pages": pages}


def suite_llm(report, repeats):
    python = find_python()
    steps = []
    step, output = run("llm-metrics-unittest", [python, "-m", "unittest", "discover", "-s", "tests/llm_eval"], ROOT)
    step.update(parse_unittest(output))
    steps.append(step)
    steps.append(run("llm-make-audio", [python, "tests/llm_eval/make_audio.py"], ROOT)[0])
    started = time.time()
    step, _ = run("llm-eval", [python, "tests/llm_eval/run_eval.py", "--repeats", str(repeats)], ROOT)
    result = OUT / "llm-eval.json"
    if result.is_file() and result.stat().st_mtime >= started:
        data = json.loads(result.read_text(encoding="utf-8"))
        verdicts = [block["passed"] for blocks in data["results"].values() for block in blocks.values()
                    if isinstance(block, dict) and "passed" in block]
        step.update(indicators=len(verdicts), indicators_passed=sum(verdicts), model=data["model"])
    steps.append(step)
    report["llm"] = {"steps": steps}


# --------------------------------------------------------------------------- markdown

def pct(value):
    return "—" if value is None else f"{value:.1f}".replace(".", ",")


def test_cell(step):
    if "skipped" in step and isinstance(step["skipped"], str):
        return f"не запускалось ({step['skipped']})"
    if "indicators" in step:
        return f"{step['indicators_passed']} з {step['indicators']} показників у межах критеріїв (модель {step['model']})"
    tests = step.get("tests")
    if tests is None:
        return "зауважень немає" if step["passed"] else "є зауваження"
    status = "усі пройдено" if step["passed"] else "є помилки"
    extra = f", {step['skipped']} пропущено" if step.get("skipped") else ""
    failed = step.get("failures", 0) + step.get("errors", 0)
    failed_text = f", {failed} не пройдено" if failed else ""
    return f"{tests} тестів, {status}{extra}{failed_text}"


def write_markdown(report):
    lines = [f"Згенеровано: {report['generated_at']} · {report['platform']}", "",
             ("Модульні тести використовують підстановки замість Gemini API та Google. "
              "Оцінювання LLM і системні тести з прапорцем --live-ai звертаються до реального Gemini API, "
              "але з синтезованим або записаним мовленням; жоден набір не замінює перевірки з живим мікрофоном."
              if report["providers"].startswith("real") else
              "Усі автоматичні тести нижче використовують підстановки замість Gemini API та Google; "
              "вони не підтверджують наскрізний сценарій з реальним мікрофоном і Gemini API."), "",
             "!tcap Таблиця 4.1 – Метрики якості програмного забезпечення",
             "| Метрика | Засіб вимірювання | Значення |"]
    names = {"go-vet": ("Статичний аналіз сервера застосунку", "go vet ./..."),
             "go-test": ("Автоматичні тести сервера застосунку (Go)", "go test"),
             "python-unittest": ("Автоматичні тести сервісу співбесіди (Python)", "unittest + coverage.py"),
             "worker-unittest": ("Автоматичні тести сервісу формування PDF", "unittest + coverage.py"),
             "frontend-eslint": ("Статичний аналіз вебклієнта", "ESLint"),
             "frontend-tsc": ("Перевірка типів вебклієнта", "tsc --noEmit"),
             "frontend-vitest": ("Автоматичні тести вебклієнта", "Vitest"),
             "system-tests": ("Системні тести REST API і WebSocket", "unittest через Nginx"),
             "llm-metrics-unittest": ("Перевірка метрик оцінювання LLM", "unittest"),
             "llm-eval": ("Оцінювання LLM-компонента (Gemini API)", "tests/llm_eval")}
    for group in GROUPS:
        for step in report.get(group, {}).get("steps", []):
            if step["step"] in names:
                metric, tool = names[step["step"]]
                time_text = f" за {pct(step['seconds'])} с" if "seconds" in step else ""
                lines.append(f"| {metric} | {tool} | {test_cell(step)}{time_text} |")
    go = report.get("go", {})
    if go.get("coverage_percent") is not None:
        lines.append(f"| Покриття коду сервера застосунку | go test -cover | {pct(go['coverage_percent'])} % "
                     f"інструкцій (без згенерованого коду) |")
    for group, label in (("python", "сервісу співбесіди"), ("worker", "сервісу формування PDF")):
        cov = report.get(group, {}).get("coverage")
        if cov:
            lines.append(f"| Покриття коду {label} | coverage.py | {pct(cov['lines_percent'])} % рядків, "
                         f"{pct(cov['lines_and_branches_percent'])} % з урахуванням гілок |")
    cov = report.get("frontend", {}).get("coverage")
    if cov:
        lines.append(f"| Покриття коду вебклієнта | Vitest (v8) | {pct(cov['lines'])} % рядків, "
                     f"{pct(cov['branches'])} % гілок |")

    if go.get("steps"):
        lines += ["", "!tcap Таблиця 4.2 – Покриття коду сервера застосунку за пакетами", "| Пакет | Покриття, % |"]
        test_step = next((s for s in go["steps"] if s["step"] == "go-test"), {})
        for package, value in sorted(test_step.get("package_coverage", {}).items()):
            lines.append(f"| {package} | {pct(value)} |")
        if go.get("untested_packages"):
            lines.append(f"| {', '.join(go['untested_packages'])} | тести відсутні |")

    cov = report.get("python", {}).get("coverage")
    if cov:
        lines += ["", "!tcap Таблиця 4.x – Покриття коду сервісу співбесіди за модулями", "| Модуль | Покриття рядків, % |"]
        for module, value in cov["modules"].items():
            lines.append(f"| {module.replace('src/voice_ai_service/', '')} | {pct(value)} |")

    pages = report.get("lighthouse", {}).get("pages")
    if pages:
        lines += ["", "!tcap Таблиця 4.x – Оцінки Lighthouse (desktop)",
                  "| Сторінка | Performance | Accessibility | Best Practices | SEO |"]
        for row in pages:
            lines.append(f"| {row['page']} ({row['path']}) | {row.get('performance', '—')} | "
                         f"{row.get('accessibility', '—')} | {row.get('best-practices', '—')} | {row.get('seo', '—')} |")

    latency = report.get("system", {}).get("latency")
    if latency:
        lines += ["", "!tcap Таблиця 4.x – Час відповіді REST API через Nginx",
                  "| Запит | Кількість вимірювань | Медіана, мс | 95-й процентиль, мс | Максимум, мс |"]
        for row in latency:
            lines.append(f"| {row['name']} | {row['n']} | {pct(row['median_ms'])} | {pct(row['p95_ms'])} | "
                         f"{pct(row['max_ms'])} |")
    llm_md = OUT / "llm-eval.md"
    if any(s["step"] == "llm-eval" and "indicators" in s for s in report.get("llm", {}).get("steps", [])):
        lines += ["", llm_md.read_text(encoding="utf-8").rstrip()]
    (OUT / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--system", action="store_true", help="also run tests/system against a running stack")
    parser.add_argument("--lighthouse", action="store_true", help="also score pages with Lighthouse (needs Chrome)")
    parser.add_argument("--live-ai", action="store_true",
                        help="with --system: also run T09/T10, whose answers are scored by the real Gemini API")
    parser.add_argument("--llm", action="store_true", help="also run the LLM evaluation (real Gemini API)")
    parser.add_argument("--llm-repeats", type=int, default=3, help="evaluations per audio sample (default 3)")
    parser.add_argument("--only", help=f"comma-separated subset of: {', '.join(GROUPS)}")
    args = parser.parse_args()
    selected = set(args.only.split(",")) if args.only else (
        set(GROUPS) - {"system", "lighthouse", "llm"} | ({"system"} if args.system else set())
        | ({"lighthouse"} if args.lighthouse else set()) | ({"llm"} if args.llm else set()))
    live = [name for name, on in (("llm", "llm" in selected), ("system", "system" in selected and args.live_ai)) if on]
    OUT.mkdir(parents=True, exist_ok=True)
    report = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"),
              "platform": f"{platform.system()} {platform.release()}, Python {platform.python_version()}",
              "providers": ("real Gemini API for: " + ", ".join(live) if live
                            else "substitutes for Gemini/Google; not a live end-to-end run")}
    started = time.perf_counter()
    if "go" in selected:
        suite_go(report)
    if "python" in selected:
        suite_python(report, "python", ROOT / "voice_ai_service", ["-s", "tests"], 4)
    if "worker" in selected:
        suite_python(report, "worker", ROOT / "feedback_service", ["-s", ".", "-p", "test_*.py"], 1)
    if "frontend" in selected:
        suite_frontend(report)
    if "system" in selected:
        suite_system(report, args.live_ai)
    if "lighthouse" in selected:
        suite_lighthouse(report)
    if "llm" in selected:
        suite_llm(report, args.llm_repeats)
    report["total_seconds"] = round(time.perf_counter() - started, 1)
    (OUT / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(report)
    failed = [s["step"] for g in GROUPS for s in report.get(g, {}).get("steps", []) if s.get("passed") is False]
    print(f"\nReport: {OUT / 'summary.md'}  ({report['total_seconds']} s)")
    if failed:
        print("Failed steps: " + ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
