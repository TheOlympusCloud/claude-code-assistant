"""Knowledge repository: clone, pull, commit and push over SSH with a deploy key.

Shared by the server (clone at start, commit and push after each turn) and the
tool hook (pull before Claude reads or edits it). Every git call holds one file
lock, so a pull in a hook never races a commit in the server.
"""

from __future__ import annotations

import fcntl
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

_LOGGER = logging.getLogger("claude_voice.knowledge")

GIT_TIMEOUT = 20  # a pull runs inside Claude Code's 30 s hook budget
CLONE_TIMEOUT = 300
PULL_EVERY = 60  # seconds between pulls triggered by tool use

_KEY = re.compile(r"-----BEGIN ([A-Z ]+)-----(.*?)-----END \1-----", re.S)


def normalize_key(raw: str) -> str:
    """Rebuild an SSH private key whose line breaks a form field turned into spaces."""
    match = _KEY.search(raw or "")
    if not match:
        return ""
    kind, body = match.group(1), "".join(match.group(2).split())
    lines = [body[i : i + 70] for i in range(0, len(body), 70)]
    return "\n".join([f"-----BEGIN {kind}-----", *lines, f"-----END {kind}-----", ""])


class Knowledge:
    """A clone of the knowledge repository in the add-on's storage."""

    def __init__(self, data: Path, url: str, branch: str, name: str = "", email: str = "") -> None:
        self.url = url.strip()
        self.branch = branch
        self.path = data / "knowledge"
        self._lock = data / "git.lock"
        self._stamp = data / "git.pulled"
        self.key_file = data / "ssh" / "deploy_key"
        ssh_cmd = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            f"UserKnownHostsFile={data / 'ssh' / 'known_hosts'}",
            "-o",
            "IdentitiesOnly=yes",
            "-i",
            str(self.key_file),
        ]
        name, email = name.strip() or "Home Assistant", email.strip() or "homeassistant@localhost"
        self.env = {
            "GIT_SSH_COMMAND": " ".join(ssh_cmd),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": name,
            "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": name,
            "GIT_COMMITTER_EMAIL": email,
        }

    def install_key(self, raw: str) -> bool:
        """Store the deploy key from the options (or remove an old one). True if pushing is possible."""
        self.key_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = normalize_key(raw)
        if not key:
            self.key_file.unlink(missing_ok=True)
            return False
        self.key_file.write_text(key, encoding="utf-8")
        self.key_file.chmod(0o600)
        return True

    @property
    def can_push(self) -> bool:
        return self.key_file.exists()

    @property
    def ready(self) -> bool:
        return (self.path / ".git").is_dir()

    def _git(self, *args: str, cwd: Path | None = None, timeout: int = GIT_TIMEOUT) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                ["git", *args],
                cwd=cwd or self.path,
                env={**os.environ, **self.env},
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(["git", *args], 124, "", f"timed out after {timeout} s")

    def _locked(self, func):
        with open(self._lock, "w", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return func()

    def _report(self, what: str, result: subprocess.CompletedProcess) -> bool:
        if result.returncode == 0:
            return True
        # git never prints the deploy key; stderr names the host and the reason.
        _LOGGER.warning("git %s failed: %s", what, result.stderr.strip()[-500:])
        return False

    def prepare(self) -> bool:
        """Clone the repository, or point an existing clone at the configured URL and pull."""
        if not self.url:
            return False

        def run() -> bool:
            if not self.ready:
                cloned = self._report(
                    "clone",
                    self._git(
                        "clone",
                        "--branch",
                        self.branch,
                        self.url,
                        str(self.path),
                        cwd=self.path.parent,
                        timeout=CLONE_TIMEOUT,
                    ),
                )
                if not cloned:
                    shutil.rmtree(self.path, ignore_errors=True)  # retry from scratch next start
                self._stamp.touch()  # a fresh clone counts as a pull
                return cloned
            self._git("remote", "set-url", "origin", self.url)
            return self._pull()

        return self._locked(run)

    def _pull(self) -> bool:
        ok = self._report("pull", self._git("pull", "--rebase", "--autostash", "origin", self.branch))
        self._stamp.touch()
        return ok

    def pull_if_stale(self) -> None:
        """Pull before use, at most once per PULL_EVERY seconds."""
        if not self.ready:
            return
        try:
            if time.time() - self._stamp.stat().st_mtime < PULL_EVERY:
                return
        except FileNotFoundError:
            pass
        self._locked(self._pull)

    def commit_and_push(self) -> str | None:
        """Commit whatever Claude changed and push it. Returns the commit id, if any."""
        if not self.ready:
            return None

        def run() -> str | None:
            changed = self._git("status", "--porcelain").stdout.splitlines()
            commit = None
            if changed:
                files = sorted({line[3:].strip('"') for line in changed})
                summary = ", ".join(files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else "")
                self._git("add", "-A")
                if self._report("commit", self._git("commit", "-q", "-m", f"notes: update {summary}")):
                    commit = self._git("rev-parse", "--short", "HEAD").stdout.strip()
            if self.can_push and self._git("rev-list", "--count", f"origin/{self.branch}..HEAD").stdout.strip() not in (
                "",
                "0",
            ):
                # Someone else may have pushed meanwhile: rebase once, then push.
                self._pull()
                self._report("push", self._git("push", "origin", f"HEAD:{self.branch}"))
            return commit

        return self._locked(run)
