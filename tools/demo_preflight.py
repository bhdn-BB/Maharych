"""Read-only local demo checks. Does not validate provider credentials online."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def read_env(path):
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            values[name.strip()] = value.strip().strip("\"'")
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker-storage-path", type=Path,
                        default=Path("C:/") if sys.platform == "win32" else ROOT,
                        help="Existing path on the disk holding Docker data (Windows default: C:/)")
    args = parser.parse_args()
    errors = []

    def check(ok, message):
        print(f"{'OK' if ok else 'FAIL'}: {message}")
        if not ok:
            errors.append(message)

    root = read_env(ROOT / ".env")
    voice = read_env(ROOT / "voice_ai_service/.env")
    for name in ("JWT_SECRET", "NEXTAUTH_SECRET"):
        value = root.get(name, "")
        check(len(value) >= 32 and "change" not in value.lower(),
              f"{name} is configured in root .env (at least 32 characters)")
    for name in ("GEMINI_API_KEY",):
        value = voice.get(name, "")
        check(bool(value) and not value.lower().startswith(("your-", "replace", "placeholder")),
              f"{name} is configured in voice_ai_service/.env")
    if voice.get("GEMINI_MODEL", "").startswith("gemini-2.5"):
        print("NOTE: Gemini 2.5 requires an eligible existing project; check model access before recording.")
    if not (root.get("GOOGLE_CLIENT_ID") and root.get("GOOGLE_CLIENT_SECRET")):
        print("NOTE: Google OAuth is not configured; use email/password for the demo.")
    try:
        free_gib = shutil.disk_usage(args.docker_storage_path).free / 1024**3
        check(free_gib >= 10, f"Docker storage disk has {free_gib:.1f} GiB free (minimum 10 GiB)")
    except OSError:
        check(False, "Docker storage path is unavailable; pass --docker-storage-path")

    docker = shutil.which("docker")
    check(bool(docker), "Docker CLI is installed")
    if docker:
        for arguments, label in ((["info", "--format", "{{.ServerVersion}}"], "Docker Engine responds"),
                                 (["compose", "config", "--quiet"], "Compose configuration is valid")):
            try:
                result = subprocess.run([docker, *arguments], cwd=ROOT,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        timeout=15, check=False)
                check(result.returncode == 0, label)
            except (OSError, subprocess.TimeoutExpired):
                check(False, label + " (unavailable or timed out)")
    print("Provider access, billing and real speech must still be checked in the application.")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
