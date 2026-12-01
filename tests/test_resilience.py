import asyncio
import subprocess
import sys

import pytest

from agentifc.demo import FIXED, PRIVATE_TESTS
from agentifc.gate import Board
from agentifc.isolate import git_exe
from agentifc.run import run
from agentifc.store import Denied, Label, Store, canonical


def test_rejected_late_submission_keeps_deadline_closed(tmp_path):
    store = Store(tmp_path, create=True)
    now = [0]
    board = Board(store, clock=lambda: now[0])
    suite = store.ingest("suite", canonical(PRIVATE_TESTS), Label(secret=True))
    patch = store.ingest("candidate", FIXED.encode(), Label(untrusted=True))
    board.create("a", suite, "public", 2, 1)
    now[0] = 10**9
    with pytest.raises(Denied, match="closed"):
        board.submit("a", 1, patch)
    store.close()
    store = Store(tmp_path)
    board = Board(store, clock=lambda: 0)
    with pytest.raises(Denied, match="closed"):
        board.submit("a", 1, patch)
    assert board.verdict("a", 1, "public") == b"FAIL"
    store.close()


def test_crash_after_reservation_survives_restart(tmp_path):
    store = Store(tmp_path, create=True)
    board = Board(store, clock=lambda: 0)
    suite = store.ingest("suite", canonical(PRIVATE_TESTS), Label(secret=True))
    patch = store.ingest("candidate", FIXED.encode(), Label(untrusted=True))
    other = store.ingest("another candidate", FIXED.encode(), Label(untrusted=True))
    board.create("a", suite, "public", 1, 1)
    store.close()
    script = """
import os, sys
from pathlib import Path
import agentifc.gate as g
from agentifc.store import Store
g.grade = lambda *_: os._exit(46)
g.Board(Store(Path(sys.argv[1])), clock=lambda:0).submit("a", 1, sys.argv[2])
"""
    result = subprocess.run([sys.executable, "-I", "-c", script, str(tmp_path), patch], check=False)
    assert result.returncode == 46
    store = Store(tmp_path)
    board = Board(store, clock=lambda: 0)
    board.submit("a", 1, patch)
    with pytest.raises(Denied, match="reserved"):
        board.submit("a", 1, other)
    assert Board(store, clock=lambda: 10**9).verdict("a", 1, "public") == b"FAIL"
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    store.close()


def test_managed_git_handoff_keeps_every_branch_tag_and_current_head(tmp_path):
    s = Store(tmp_path, create=True)
    s.workspace("team", create=True)
    git = git_exe()

    def step(script):
        result = asyncio.run(
            run(
                s,
                s.session("runner"),
                {},
                [],
                workspace="team",
                command=["/bin/sh", "-ec", script, "script", git],
            )
        )
        assert result["code"] == 0, s.public(result["transcript"])
        return s.public(result["transcript"]).strip()

    ref = step(
        'echo start > file; "$1" add file; "$1" commit -qm start; "$1" branch sibling; '
        '"$1" switch -qc topic; echo work > file; "$1" commit -qam work; "$1" tag -a v1 -m version; '
        '"$1" branch z-same; "$1" rev-parse HEAD'
    )
    assert step('"$1" symbolic-ref --short HEAD') == b"topic"
    assert step('"$1" rev-parse HEAD') == ref
    assert step('"$1" switch -q sibling; cat file') == b"start"
    assert step('"$1" switch -q --detach v1; cat file') == b"work"
    assert step('test -z "$("$1" symbolic-ref -q HEAD)"; "$1" rev-parse HEAD') == ref
    assert step('"$1" rev-parse refs/heads/z-same') == ref
    assert step('"$1" cat-file -t v1') == b"tag"
    s.close()


def test_readonly_workspace_does_not_create_new_git_commit(tmp_path):
    s = Store(tmp_path, create=True)
    s.workspace("team", create=True)

    def execute(cmd):
        return asyncio.run(run(s, s.session("agent"), {}, [], workspace="team", command=cmd))

    assert execute(["/bin/sh", "-c", "echo initial > file"])["code"] == 0
    commits = [s.public(execute([git_exe(), "rev-parse", "HEAD"])["transcript"]) for _ in range(3)]
    assert len(set(commits)) == 1
    s.close()


def test_cancel_reaps_worker_before_checkout_cleanup(monkeypatch):
    import threading

    from agentifc.isolate import Cell

    async def cancel():
        started = threading.Event()
        launched = []
        popen = subprocess.Popen

        def track(*args, **kwargs):
            process = popen(*args, **kwargs)
            launched.append(process)
            started.set()
            return process

        monkeypatch.setattr(subprocess, "Popen", track)
        cell = Cell()
        try:
            task = asyncio.create_task(cell.execute(["/bin/sleep", "30"]))
            assert await asyncio.to_thread(started.wait, 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
            assert launched[0].poll() is not None
        finally:
            cell.close()

    asyncio.run(cancel())


@pytest.mark.parametrize("version", [1, 2])
def test_old_vault_migrates_without_resetting_budget(tmp_path, version):
    store = Store(tmp_path, create=True)
    suite = store.ingest("suite", canonical(PRIVATE_TESTS), Label(secret=True))
    patch = store.ingest("candidate", FIXED.encode(), Label(untrusted=True))
    board = Board(store, clock=lambda: 0)
    board.create("vault", suite, "issue", 1, 1)
    board.submit("vault", 1, patch)
    store.db.execute("DROP TABLE suite_keys")
    store.db.execute("DROP TABLE git_heads")
    if version == 1:
        store.db.execute("ALTER TABLE boards DROP COLUMN watermark_ns")
    store.db.execute("UPDATE meta SET version=?", (version,))
    store.close()
    store = Store(tmp_path)
    board = Board(store, clock=lambda: 10**9)
    assert board.verdict("vault", 1, "issue") == b"PASS"
    assert store.public(patch) == FIXED.encode()
    assert not store.db.execute("PRAGMA foreign_key_check").fetchall()
    store.close()


def test_vault_fails_closed_on_unsafe_permissions(tmp_path):
    directory = tmp_path / "custody"
    directory.mkdir(mode=0o700)
    directory.chmod(0o777)
    with pytest.raises(Denied, match="directory"):
        Store(directory, create=True)
    assert not (directory / "custody.sqlite3").exists()
    directory.chmod(0o700)
    store = Store(directory, create=True)
    store.close()
    db = directory / "custody.sqlite3"
    db.chmod(0o644)
    with pytest.raises(Denied, match="private regular"):
        Store(directory)
    db.chmod(0o600)
    db.rename(directory / "real")
    db.symlink_to(directory / "real")
    with pytest.raises(Denied, match="private regular"):
        Store(directory)


def test_two_creators_publish_one_complete_vault(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    meet = Barrier(6)

    def initialize(_):
        meet.wait()
        try:
            store = Store(tmp_path, create=True)
        except Denied:
            return False
        store.close()
        return True

    with ThreadPoolExecutor(6) as pool:
        assert sum(pool.map(initialize, range(6))) == 1
    store = Store(tmp_path)
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert list(tmp_path.glob(".init-*")) == []
    store.close()


def test_owner_exit_stops_running_cell(tmp_path):
    import os
    import time
    from pathlib import Path

    code = """
from agentifc.isolate import Cell
import sys
cell = Cell()
print(cell.work, flush=True)
cell.run(["/bin/sh", "-c", "echo ready > started; /bin/sleep 1; echo finished > late"], timeout=5)
"""
    with subprocess.Popen(
        [sys.executable, "-I", "-c", code],
        env={**os.environ, "TMPDIR": str(tmp_path)},
        stdout=subprocess.PIPE,
        text=True,
    ) as owner:
        checkout = Path(owner.stdout.readline().strip())
        assert checkout.is_relative_to(tmp_path.resolve())
        try:
            for _ in range(200):
                if (checkout / "started").exists():
                    break
                time.sleep(0.02)
            assert (checkout / "started").is_file()
        finally:
            owner.kill()
            owner.wait(timeout=3)
    time.sleep(1.25)
    assert not (checkout / "late").exists()


def test_simultaneous_workspace_writers_preserve_both_outputs(tmp_path):
    import re
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    owner = Store(tmp_path, create=True)
    owner.workspace("team", create=True)
    meet = Barrier(2)

    class Peer(Store):
        def workspace(self, name, **kwargs):
            head = super().workspace(name, **kwargs)
            meet.wait(timeout=10)
            return head

    def write(value):
        peer = Peer(tmp_path)
        try:
            result = asyncio.run(
                run(
                    peer,
                    peer.session(value),
                    {},
                    [],
                    workspace="team",
                    command=["/bin/sh", "-c", 'printf %s "$1" > marker', "task", value],
                )
            )
            return "won", result["outputs"]["@history"], value
        except Denied as error:
            match = re.fullmatch(
                r"workspace advanced concurrently; unmerged bundle ([0-9a-f]{32})", str(error)
            )
            assert match, error
            return "lost", match[1], value
        finally:
            peer.close()

    with ThreadPoolExecutor(2) as pool:
        records = list(pool.map(write, ["left", "right"]))
    assert sorted(r[0] for r in records) == ["lost", "won"]
    for status, bundle, value in records:
        assert (owner.workspace("team") == bundle) == (status == "won")
        restored = asyncio.run(
            run(
                owner, owner.session("read"), {}, ["marker"], history=bundle, command=["/bin/cat", "marker"]
            )
        )
        assert owner.public(restored["outputs"]["marker"]) == value.encode()
        assert owner.event_label(bundle).untrusted
    owner.close()


def test_normal_checkout_shell_can_build_and_use_git():
    from agentifc.isolate import Cell

    cell = Cell()
    try:
        cell.put("main.c", b'#include <stdio.h>\nint main(void) { puts("ok"); return 0; }\n')
        result = cell.run(
            [
                "/bin/sh",
                "-ec",
                "git init --template= -q -b main; cc -o app main.c; ./app; git add main.c; git commit -qm built",
            ]
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == b"ok\n"
        assert cell.run(["/usr/bin/git", "status", "--short"]).returncode == 0
    finally:
        cell.close()
