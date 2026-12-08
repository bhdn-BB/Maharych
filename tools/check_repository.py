"""Check publishable files without printing secret values or changing the index."""
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SECRET_PATTERNS = (
    re.compile(rb"AIza[0-9A-Za-z_-]{35}"),
    re.compile(rb"gh[pousr]_[0-9A-Za-z]{36,}"),
    re.compile(rb"github_pat_[0-9A-Za-z_]{40,}"),
    re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)
TEXT_SUFFIXES = {".py", ".go", ".ts", ".tsx", ".js", ".json", ".yml", ".yaml", ".md", ".toml", ".conf", ".ps1", ".sh", ".example"}


def main():
    result = subprocess.run(
        ["git", "-c", f"safe.directory={ROOT.as_posix()}", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT, capture_output=True, check=True,
    )
    errors = []
    checked = 0
    for name in sorted(set(result.stdout.decode("utf-8").split("\0")) - {""}):
        path = ROOT / name
        if not path.is_file():  # Already-deleted files still present in the old index.
            continue
        parts = path.relative_to(ROOT).parts
        if ((path.name == ".env" or path.name.startswith(".env.")) and path.name != ".env.example") or any(
            part in {"node_modules", ".next", "__pycache__", ".tools", "tmp", "artifacts"}
            or part.startswith(".venv") for part in parts
        ) or name.endswith(".claude/settings.local.json"):
            errors.append(f"Local-only file in Git candidates: {name}")
            continue
        if path.stat().st_size > 10 * 1024 * 1024 or path.suffix.lower() in {".exe", ".pyc", ".test"}:
            errors.append(f"Binary/build output or file over 10 MiB: {name}")
            continue
        if path.suffix.lower() in TEXT_SUFFIXES:
            content = path.read_bytes()
            if any(pattern.search(content) for pattern in SECRET_PATTERNS):
                errors.append(f"Potential credential in {name}; inspect locally (value hidden)")
        checked += 1
    for error in errors:
        print(f"FAIL: {error}")
    print(f"Checked {checked} existing Git candidates; {len(errors)} issue(s).")
    print("Pattern checks do not replace reviewing git diff --cached before publishing.")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
