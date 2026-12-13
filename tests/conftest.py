import os
import subprocess
from pathlib import Path

import pytest

from tiffinai.project import Project


def git(root: Path, *args: str, ts: int | None = None) -> None:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    if ts is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{ts} +0000"
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, env=env)


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def commit(root: Path, message: str, files: dict[str, str], ts: int) -> None:
    for rel, text in files.items():
        write(root, rel, text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message, ts=ts)


@pytest.fixture(autouse=True)
def own_home(tmp_path_factory, monkeypatch) -> Path:
    """A home folder of its own for every test: yours holds your settings, and must not be written to."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


@pytest.fixture
def repo(tmp_path: Path) -> Project:
    """A small git repo with a history of auth, billing and docs changes."""
    root = tmp_path / "app"
    root.mkdir()
    git(root, "init", "-q")
    t = 1_700_000_000
    commit(root, "Add login form and session handling", {
        "app/auth/login.py": "def login_user(name):\n    return name\n",
        "app/auth/session.py": "def create_session(user):\n    return user\n",
        "README.md": "# app\n",
    }, t)
    commit(root, "Fix login redirect after session expiry", {
        "app/auth/login.py": "def login_user(name):\n    return name.strip()\n\ndef redirect_after_login():\n    pass\n",
        "app/auth/session.py": "def create_session(user):\n    return user\n\ndef session_expired():\n    return False\n",
    }, t + 86400)
    commit(root, "Add invoice totals to billing", {
        "app/billing/invoice.py": "class Invoice:\n    def total(self):\n        return 0\n",
    }, t + 2 * 86400)
    commit(root, "Fix session timeout bug in login flow", {
        "app/auth/session.py": "def create_session(user):\n    return user\n\ndef session_expired():\n    return True\n",
        "app/auth/login.py": "def login_user(name):\n    return name.strip().lower()\n\ndef redirect_after_login():\n    pass\n",
    }, t + 3 * 86400)
    commit(root, "Update docs", {"docs/guide.md": "Guide\n"}, t + 4 * 86400)
    return Project(root.resolve())
