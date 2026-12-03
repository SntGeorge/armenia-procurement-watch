"""Smoke tests for the shell scripts: no network, no side effects (HOME points to an empty temp dir)."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = sorted((ROOT / "scripts").glob("*.sh"))
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")

# every script, with an argument it cannot accept; some also get a second bad call
BAD_CALLS = [(s.name, ["--bogus-argument"]) for s in SCRIPTS] + [
    ("mac_crawl.sh", ["start", "abc", "def"]),
    ("mac_crawl.sh", ["start", "5", "3"]),
    ("install_launchd.sh", ["25", "99"]),
    ("install_launchd.sh", ["6", "40", "extra"]),
    ("fetch_samples.sh", ["12", "abc"]),
    ("merge_store.sh", ["--no-upload", "extra"]),
    ("run_full_crawl.sh", ["--stop", "extra"]),
    ("store.sh", ["restore", "extra"]),
]
BAD_WORDS = ("command not found", "unbound variable", "syntax error", "Traceback", "No such file")


def run(script: str, args: list[str], tmp_path: Path):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)}  # no GITHUB_REPOSITORY, no gh login
    return subprocess.run([BASH, str(ROOT / "scripts" / script), *args], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=30)


def test_every_script_is_covered():
    assert {n for n, _ in BAD_CALLS} == {s.name for s in SCRIPTS} and len(SCRIPTS) >= 7


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda s: s.name)
def test_syntax(script):
    r = subprocess.run([BASH, "-n", str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("name,args", BAD_CALLS, ids=lambda v: v if isinstance(v, str) else " ".join(v))
def test_bad_arguments_print_usage_and_do_not_crash(name, args, tmp_path):
    r = run(name, args, tmp_path)
    out = r.stdout + r.stderr
    assert r.returncode == 2, out                      # a controlled refusal, not a crash
    assert "usage" in out.lower(), out
    assert not any(w in out for w in BAD_WORDS), out
    assert list(tmp_path.iterdir()) == []              # nothing was created: no logs, no agents, no data


def test_mac_crawl_does_not_use_sys_base_executable():
    text = (ROOT / "scripts" / "mac_crawl.sh").read_text(encoding="utf-8")
    assert "sys.base_executable" not in text           # sys._base_executable (underscore) is the one that exists on every Python
    assert "sys._base_executable" in text
