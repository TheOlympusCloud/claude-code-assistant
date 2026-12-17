"""Knowledge repository: deploy key handling, clone, pull before use, commit and push."""

import os
import subprocess
import time

from knowledge import Knowledge, normalize_key

KEY_BODY = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZWQyNTUxOQAAACD" * 2


def test_key_survives_a_form_that_turned_line_breaks_into_spaces():
    wrapped = "\n".join(KEY_BODY[i : i + 70] for i in range(0, len(KEY_BODY), 70))
    proper = f"-----BEGIN OPENSSH PRIVATE KEY-----\n{wrapped}\n-----END OPENSSH PRIVATE KEY-----\n"
    flattened = proper.replace("\n", " ")
    assert normalize_key(flattened) == proper
    assert normalize_key(proper) == proper
    assert normalize_key("not a key") == ""


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def make_origin(tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    git("init", "-q", "-b", "main", cwd=seed)
    (seed / "HOME.md").write_text("one\n")
    git("add", ".", cwd=seed)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=seed)
    origin = tmp_path / "origin.git"
    git("clone", "-q", "--bare", str(seed), str(origin), cwd=tmp_path)
    return seed, origin


def test_key_file_is_private_and_removed_when_the_option_is_cleared(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    knowledge = Knowledge(data, "file:///nowhere", "main")
    assert knowledge.install_key(f"-----BEGIN OPENSSH PRIVATE KEY----- {KEY_BODY} -----END OPENSSH PRIVATE KEY-----")
    assert knowledge.can_push and oct(knowledge.key_file.stat().st_mode & 0o777) == "0o600"
    assert not knowledge.install_key("")
    assert not knowledge.can_push


def test_pull_before_use_is_throttled(tmp_path):
    seed, origin = make_origin(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    knowledge = Knowledge(data, f"file://{origin}", "main")
    assert knowledge.prepare()
    # Someone else pushes a change.
    (seed / "HOME.md").write_text("two\n")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "two", cwd=seed)
    git("push", "-q", str(origin), "main", cwd=seed)
    knowledge.pull_if_stale()  # pulled moments ago by prepare: skipped
    assert (knowledge.path / "HOME.md").read_text() == "one\n"
    stamp = data / "git.pulled"
    old = time.time() - 120
    os.utime(stamp, (old, old))
    knowledge.pull_if_stale()
    assert (knowledge.path / "HOME.md").read_text() == "two\n"


def test_commit_rebases_on_a_remote_change_and_pushes(tmp_path):
    seed, origin = make_origin(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    knowledge = Knowledge(data, f"file://{origin}", "main", "Pablo", "p@example.com")
    knowledge.install_key(f"-----BEGIN OPENSSH PRIVATE KEY----- {KEY_BODY} -----END OPENSSH PRIVATE KEY-----")
    assert knowledge.prepare()
    (seed / "OTHER.md").write_text("from elsewhere\n")
    git("add", ".", cwd=seed)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "other", cwd=seed)
    git("push", "-q", str(origin), "main", cwd=seed)
    (knowledge.path / "PREFERENCES.md").write_text("likes tea\n")
    assert knowledge.commit_and_push()
    assert git("log", "--format=%an %s", "main", cwd=origin).splitlines()[:2] == [
        "Pablo notes: update PREFERENCES.md",
        "t other",
    ]
    assert knowledge.commit_and_push() is None  # nothing new


def test_without_a_key_changes_stay_local(tmp_path):
    _, origin = make_origin(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    knowledge = Knowledge(data, f"file://{origin}", "main")
    assert knowledge.prepare()
    (knowledge.path / "A.md").write_text("a\n")
    assert knowledge.commit_and_push()
    assert git("log", "--format=%s", "main", cwd=origin) == "init"


def test_an_unreachable_server_does_not_stop_the_add_on(tmp_path, monkeypatch):
    import knowledge as module

    monkeypatch.setattr(module, "CLONE_TIMEOUT", 1)
    data = tmp_path / "data"
    data.mkdir()
    # A git "server" that never answers: the clone times out instead of hanging or raising.
    stall = tmp_path / "stall.sh"
    stall.write_text("#!/bin/sh\nsleep 30\n")
    stall.chmod(0o755)
    knowledge = Knowledge(data, "ssh://git@example.invalid/repo.git", "main")
    knowledge.env["GIT_SSH_COMMAND"] = str(stall)
    assert knowledge.prepare() is False
    assert not knowledge.ready
