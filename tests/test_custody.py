import asyncio
import subprocess
import sys

import pytest

from agentifc.isolate import Cell, read_output
from agentifc.run import run
from agentifc.store import TOP, Denied, Label, Store


@pytest.fixture
def vault(tmp_path):
    s = Store(tmp_path / "vault", create=True)
    yield s
    s.close()


def test_independent_equal_content_and_sticky_fork(vault):
    v = vault
    public = v.ingest("open", b"same", Label())
    private = v.ingest("private", b"same", Label(True, True))
    assert private != public and v.public(public) == b"same"
    p = v.session("parent")
    v.observe(p, [private])
    child = v.session("child", parent=p)
    v.observe(child, [public])
    out = v.output(child, "result", b"same")
    with pytest.raises(Denied):
        v.public(out)
    assert {p["id"] for p in v.trace(out)} >= {private, public, out}
    assert v.event_label(v.head(child)) == TOP


def test_responses_compaction_unknown_parent_and_fork_snapshot(vault):
    v = vault
    a, other = v.session("a"), v.session("b")
    head = v.authorize_request(a, "codex")
    v.remember(a, "codex", "resp-1", head)
    v.save_seal(a, "codex", "signed-state")
    child = v.session("fork", parent=a)
    v.authorize_request(child, "codex", "resp-1")
    assert v.knows_seal(child, "codex", "signed-state")
    with pytest.raises(Denied):
        v.authorize_request(other, "codex", "resp-1")
    with pytest.raises(Denied):
        v.authorize_request(other, "codex")
    assert v.event_label(v.head(other)) == TOP
    newer = v.authorize_request(a, "codex", "resp-1")
    v.remember(a, "codex", "resp-2", newer)
    with pytest.raises(Denied):
        v.authorize_request(child, "codex", "resp-2")


def test_git_bundle_keeps_labels_and_atomic_save(vault):
    v = vault
    secret = v.ingest("private", b"harmless test contents", TOP)
    p = v.session("writer")
    v.workspace("dev", create=True)
    a = asyncio.run(
        run(
            v,
            p,
            {"memo": secret},
            ["memo"],
            workspace="dev",
            command=["/bin/sh", "-c", "cat memo > new && mv new memo"],
        )
    )
    assert a["code"] == 0
    ref = a["outputs"]["@history"]
    assert v.event_label(ref) == TOP
    b = asyncio.run(
        run(
            v, v.session("reader"), {}, ["memo"], workspace="dev", command=["/bin/sh", "-c", "test -s memo"]
        )
    )
    with pytest.raises(Denied):
        v.public(b["outputs"]["memo"])
    with pytest.raises(Denied):
        v.advance_workspace("dev", ref, ref)
    assert ref in {e["id"] for e in v.trace(b["outputs"]["memo"])}


def test_host_boundary_and_controlled_exports(tmp_path):
    private = tmp_path / "private.txt"
    private.write_text("fixture")
    c = Cell()
    try:
        r = c.run(["/bin/cat", str(private)])
        assert r.returncode != 0 and b"fixture" not in r.stdout
        p = c.work / "outside"
        p.symlink_to(private)
        with pytest.raises(OSError):
            read_output(c.work, "outside")
        (c.work / "directory").symlink_to(tmp_path)
        with pytest.raises(OSError):
            c.put("directory/created", b"data")
        assert not (tmp_path / "created").exists()
        for path in ("../private", "/outside", ".git/config", "x//y"):
            with pytest.raises(Denied):
                c.put(path, b"x")
        if sys.platform == "darwin":
            probe = ["/usr/sbin/sysctl", "-n", "kern.maxproc"]
            assert subprocess.run(probe, capture_output=True, check=False).returncode == 0
            assert c.run(probe).returncode != 0
        r = c.run(["/bin/sh", "-c", "printenv"])
        assert b"OPENAI_API_KEY" not in r.stdout and b"ANTHROPIC_API_KEY" not in r.stdout
        with pytest.raises(Denied, match="time limit"):
            c.run(["/bin/sleep", "10"], timeout=0.05)
    finally:
        c.close()


def test_kernel_denies_network(tmp_path):
    import socket

    c = Cell()
    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            # A listening socket gives a positive control without touching the Internet.
            with socket.create_connection(listener.getsockname(), timeout=1):
                client, _ = listener.accept()
                client.close()
            code = f"exec 3<>/dev/tcp/127.0.0.1/{port}"
            assert c.run(["/bin/bash", "-c", code]).returncode != 0
    finally:
        c.close()


def test_secret_prompt_stops_model_egress(vault):
    prompt = vault.ingest("instructions", b"test fixture", Label(secret=True))
    session = vault.session("agent")
    with pytest.raises(Denied, match="private inputs"):
        asyncio.run(run(vault, session, {}, [], provider="codex", prompt_version=prompt, model="fixture"))
    assert vault.event_label(vault.head(session)) == TOP


def test_trace_scales_with_one_consistent_snapshot(vault):
    sid = vault.session("work")
    source = vault.ingest("issue", b"public", Label(untrusted=True))
    for _ in range(250):
        vault.observe(sid, [source])
    output = vault.output(sid, "result", b"ok")
    statements = []
    vault.db.set_trace_callback(statements.append)
    trace = vault.trace(output)
    vault.db.set_trace_callback(None)
    assert len(statements) == 1
    assert len(trace) == 253 and trace[-1]["id"] == output
    assert sum(source in event["parents"] for event in trace) == 250


def test_cell_can_read_only_its_piped_standard_input():
    from agentifc.isolate import Cell

    cell = Cell()
    try:
        result = cell.run(["/bin/sh", "-c", "printf 'pipe-ok' | cat /dev/fd/0"])
        assert result.returncode == 0
        assert result.stdout == b"pipe-ok"
    finally:
        cell.close()
