import concurrent.futures
import json

import pytest

from agentifc.demo import BROKEN, FIXED, PRIVATE_TESTS
from agentifc.gate import Board, grade
from agentifc.sink import final_comment
from agentifc.store import Denied, Label, Store, canonical


def setup(tmp_path, clock):
    s = Store(tmp_path, create=True)
    suite = s.ingest("suite", canonical(PRIVATE_TESTS), Label(secret=True))
    b = Board(s, clock=lambda: clock[0])
    recipient = "github://example/project/comments/17"
    b.create("case", suite, recipient, 2, 1, family="pagination")
    return s, b, recipient


def test_gate_fixed_transcript_and_durable_retry(tmp_path):
    now = [0]
    s, b, dst = setup(tmp_path, now)
    initial = s.ingest("patch", BROKEN.encode(), Label(untrusted=True))
    fixed = s.ingest("fix", FIXED.encode(), Label(untrusted=True))
    b.submit("case", 1, initial)
    b.submit("case", 1, initial)
    with pytest.raises(Denied, match="reserved"):
        b.submit("case", 1, fixed)
    with pytest.raises(Denied):
        b.verdict("case", 1, dst)
    now[0] = 10**9
    assert b.verdict("case", 1, dst) == b"FAIL"
    with pytest.raises(Denied):
        b.verdict("case", 1, "another issue")
    b.submit("case", 2, fixed)
    with pytest.raises(Denied):
        final_comment(b, "case")
    s.close()
    s = Store(tmp_path)
    b = Board(s, clock=lambda: 2 * 10**9)
    assert s.public(b.receipt("case", 2, dst)) == b"PASS"
    assert final_comment(b, "case") == (
        "https://api.github.com/repos/example/project/issues/comments/17",
        {"body": "AgentIFC\n\n1. FAIL\n2. PASS"},
    )
    with pytest.raises(Denied):
        b.submit("case", 3, fixed)
    s.close()


def test_default_and_no_late_verdict(tmp_path, monkeypatch):
    now = [0]
    s, b, dst = setup(tmp_path, now)
    candidate = s.ingest("patch", FIXED.encode(), Label())

    def slow(*_):
        now[0] = 10**9
        return True

    monkeypatch.setattr("agentifc.gate.grade", slow)
    b.submit("case", 1, candidate)
    assert b.verdict("case", 1, dst) == b"FAIL"
    now[0] = 2 * 10**9
    assert b.verdict("case", 2, dst) == b"FAIL"
    s.close()


def test_duplicate_family_and_private_candidate(tmp_path):
    s, b, dst = setup(tmp_path, [0])
    again = s.ingest("case2", json.dumps(PRIVATE_TESTS, indent=3).encode(), Label(secret=True))
    with pytest.raises(Denied):
        b.create("another", again, dst, 2, 1)
    revised = s.ingest(
        "suite2", canonical({"export": "x", "cases": [{"args": [], "expect": 3}]}), Label(secret=True)
    )
    with pytest.raises(Denied):
        b.create("revised", revised, "somewhere", 2, 1, family="pagination")
    with pytest.raises(Denied):
        b.submit("case", 1, again)
    s.close()


def test_concurrent_reservation(tmp_path):
    s, b, dst = setup(tmp_path, [0])
    candidates = [s.ingest(str(i), FIXED.encode(), Label()) for i in range(8)]

    def reserve(c):
        local = Store(tmp_path)
        try:
            Board(local, clock=lambda: 0).submit("case", 1, c)
            return 1
        except Denied:
            return 0
        finally:
            local.close()

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(reserve, candidates)) == 1
    s.close()


def test_wasm_resources_and_native_expectations():
    assert grade(FIXED.encode(), PRIVATE_TESTS)
    assert not grade(b'(module (import "host" "print" (func)))', PRIVATE_TESTS)
    assert not grade(b"no module", PRIVATE_TESTS)
    assert not grade(
        b'(module(func(export "limit")(param i32)(result i32)(loop $l br $l) i32.const 0))', PRIVATE_TESTS
    )
    native = {"runner": "sh", "cases": [{"stdin": "hello", "stdout": "hello"}]}
    assert grade(b"cat", native)
    assert not grade(b"exit 0", native)


def test_observed_release_survives_clock_rollback_and_restart(tmp_path, monkeypatch):
    now = [0]
    s, b, recipient = setup(tmp_path, now)
    candidate = s.ingest("candidate", FIXED.encode(), Label())

    def check(*_):
        with_context = Store(tmp_path)
        try:
            monitor = Board(with_context, clock=lambda: 10**9)
            assert monitor.verdict("case", 1, recipient) == b"FAIL"
        finally:
            with_context.close()
        return True

    monkeypatch.setattr("agentifc.gate.grade", check)
    b.submit("case", 1, candidate)
    s.close()
    s = Store(tmp_path)
    b = Board(s, clock=lambda: -1)
    assert b.closed_slots("case") == 1
    assert b.verdict("case", 1, recipient) == b"FAIL"
    s.close()


def test_zero_budget_and_equivalent_test_cases(tmp_path):
    s = Store(tmp_path, create=True)
    b = Board(s, clock=lambda: 0)
    suite = s.ingest("suite", canonical(PRIVATE_TESTS), Label(secret=True))
    candidate = s.ingest("candidate", FIXED.encode(), Label(untrusted=True))
    b.create("zero", suite, "issue", 0, 1)
    assert b.transcript("zero", "issue") == ()
    with pytest.raises(Denied, match="budget"):
        b.submit("zero", 1, candidate)
    permutation = {**PRIVATE_TESTS, "cases": [*reversed(PRIVATE_TESTS["cases"]), PRIVATE_TESTS["cases"][0]]}
    copy = s.ingest("other serialization", canonical(permutation), Label(secret=True))
    with pytest.raises(Denied, match="budget"):
        b.create("duplicate", copy, "another issue", 64, 1, family="new-name")
    s.close()


def test_public_transcripts_have_exactly_two_choices_per_slot(tmp_path, monkeypatch):
    from itertools import product

    monkeypatch.setattr("agentifc.gate.grade", lambda candidate, *_: candidate == b"pass")
    transcripts = set()
    for i, submissions in enumerate(product([None, b"fail", b"pass"], repeat=2)):
        store = Store(tmp_path / str(i), create=True)
        suite = store.ingest("cases", canonical(PRIVATE_TESTS), Label(secret=True))
        now = [0]
        gate = Board(store, clock=lambda now=now: now[0])
        gate.create("board", suite, "public", 2, 1)
        for slot, candidate in enumerate(submissions, 1):
            if candidate is not None:
                gate.submit("board", slot, store.ingest("candidate", candidate, Label(untrusted=True)))
        assert gate.transcript("board", "public") == ()
        first = b"PASS" if submissions[0] == b"pass" else b"FAIL"
        second = b"PASS" if submissions[1] == b"pass" else b"FAIL"
        for t, expected in (
            (10**9, (first,)),
            (0, (first,)),
            (2 * 10**9, (first, second)),
            (0, (first, second)),
        ):
            now[0] = t
            assert gate.transcript("board", "public") == expected
        transcripts.add(expected)
        store.close()
    assert transcripts == set(product([b"FAIL", b"PASS"], repeat=2))


def test_binary_black_box_grades_observed_bytes(tmp_path):
    import subprocess

    binary = tmp_path / "echo-input"
    subprocess.run(
        ["cc", "-x", "c", "-o", str(binary), "-"],
        check=True,
        input=b"#include <stdio.h>\nint main(void){int c; while ((c=getchar()) != EOF) putchar(c); return 0;}\n",
    )
    candidate = binary.read_bytes()
    suite = {"runner": "native", "cases": [{"stdin": "receipt 014\n", "stdout": "receipt 014\n"}]}
    assert grade(candidate, suite)
    suite["cases"][0]["stdout"] = "different"
    assert not grade(candidate, suite)
