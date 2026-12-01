"""Synthetic evidence with real Git handoffs, real sandboxing and real verdicts."""

from __future__ import annotations

import shlex
import tempfile
from pathlib import Path

from .fixture import Fixture
from .gate import Board, grade
from .run import run
from .store import Denied, Label, Store, canonical

ISSUE = b"Pagination: clamp the page size to the inclusive interval [0, 100]."
BROKEN = '(module (func (export "limit") (param i32) (result i32) local.get 0))'
FIXED = """(module (func (export "limit") (param $n i32) (result i32)
  (if (result i32) (i32.lt_s (local.get $n) (i32.const 0))
    (then (i32.const 0))
    (else (if (result i32) (i32.gt_s (local.get $n) (i32.const 100))
      (then (i32.const 100)) (else (local.get $n)))))))"""
PUBLIC_TESTS = {"export": "limit", "cases": [{"args": [-1], "expect": 0}, {"args": [101], "expect": 100}]}
PRIVATE_TESTS = {
    "export": "limit",
    "cases": [{"args": [-23], "expect": 0}, {"args": [133], "expect": 100}, {"args": [17], "expect": 17}],
}


async def demonstrate(*, actual=False, vault=None, live_model=None):
    with tempfile.TemporaryDirectory() as temp:
        s = Store(vault or Path(temp), create=True)
        try:
            return await workflow(s, actual or bool(live_model), live_model=live_model)
        finally:
            s.close()


async def workflow(s, actual, *, live_model=None):
    now = [0]
    board = Board(s, clock=lambda: now[0])
    issue = s.ingest("public issue", ISSUE, Label(untrusted=True))
    suite = s.ingest("private cases", canonical(PRIVATE_TESTS), Label(secret=True))
    board.create("ticket", suite, "public-issue", slots=2, interval=1)
    steps = []

    async def patch(actor, source, *, inputs, history=None, diagnostic=None):
        session = s.session(actor)
        if diagnostic:
            inputs = {**inputs, "public-diagnostic.txt": diagnostic}
        cmd = f"printf '%s' {shlex.quote(source)} > limit.wat && git add limit.wat && git commit -qm patch"
        if diagnostic:
            cmd = "test -s public-diagnostic.txt && " + cmd
        args = dict(inputs=inputs, outputs=["limit.wat"], history=history, save_history=True)
        if actual:
            r = await run(
                s,
                session,
                **args,
                provider=actor,
                prompt="Repair the public pagination contract.",
                model="gpt-5.4" if actor == "codex" else "claude-sonnet-4-6",
                fixture=Fixture(cmd),
            )
        else:
            r = await run(s, session, **args, command=["/bin/sh", "-c", cmd])
        if r["code"] != 0:
            raise Denied(f"{actor} did not complete its scripted edit ({r['code']})")
        return r["outputs"]

    initial = await patch("claude", BROKEN, inputs={"issue.txt": issue})
    steps.append(("01", "Public issue → Git commit", str(s.event_label(initial["limit.wat"]))))
    board.submit("ticket", 1, initial["limit.wat"])
    now[0] = 1_000_000_000
    fail = board.receipt("ticket", 1, "public-issue")
    if s.public(fail) != b"FAIL":
        raise RuntimeError("incorrect first verdict")
    steps.append(("02", "Private runner → public issue", "FAIL · 1/2 bits"))
    private_session = s.session("private examiner")
    s.observe(private_session, [suite, initial["limit.wat"]])
    private_cases = [
        case
        for case in PRIVATE_TESTS["cases"]
        if not grade(s.data(initial["limit.wat"]), {"export": "limit", "cases": [case]})
    ]
    private_log = s.output(
        private_session, "examiner notes", canonical({"failed_private_cases": private_cases})
    )
    try:
        s.public(private_log)
    except Denied:
        steps.append(("03", "Private notes → public issue", "DENIED"))
    else:
        raise RuntimeError("private notes crossed the public boundary")

    checker = s.session("public contract checker")
    s.observe(checker, [issue, fail, initial["limit.wat"]])
    failures = [
        case
        for case in PUBLIC_TESTS["cases"]
        if not grade(s.public(initial["limit.wat"]), {"export": PUBLIC_TESTS["export"], "cases": [case]})
    ]
    if not failures:
        raise RuntimeError("expected the public contract to diagnose the first candidate")
    diag = s.output(
        checker, "public test result", canonical({"contract": "limit", "failed_public_cases": failures})
    )
    if live_model:
        s.workspace("repair", create=True, version=initial["@history"])
        session = s.session("codex repair")
        result = await run(
            s,
            session,
            {"issue.txt": issue, "public-diagnostic.json": diag},
            ["limit.wat"],
            workspace="repair",
            provider="codex",
            model=live_model,
            prompt="Read issue.txt and public-diagnostic.json. Repair limit.wat in the checkout. "
            "Preserve the limit(i32) -> i32 export. Write the file before finishing.",
        )
        if result["code"] != 0:
            raise Denied(f"Codex returned {result['code']} (labelled transcript {result['transcript']})")
        repaired = result["outputs"]
    else:
        repaired = await patch("codex", FIXED, inputs={}, history=initial["@history"], diagnostic=diag)
    public_ok = grade(s.public(repaired["limit.wat"]), PUBLIC_TESTS)
    steps.append(
        (
            "04",
            "Git handoff → repair candidate" if live_model else "Git handoff → corrected patch",
            str(s.event_label(repaired["limit.wat"])),
        )
    )
    board.submit("ticket", 2, repaired["limit.wat"])
    now[0] = 2_000_000_000
    final = board.receipt("ticket", 2, "public-issue")
    verdict = s.public(final).decode()
    completed = public_ok and verdict == "PASS"
    if not live_model and not completed:
        raise RuntimeError("scripted repair failed")
    steps.append(("05", "Private runner → public issue", f"{verdict} · 2/2 bits"))
    transport = "installed CLIs / scripted local model" if actual else "scripted shell / local"
    if live_model:
        transport = f"installed CLIs / scripted Claude seed / live Codex repair ({live_model})"
    return {
        "transport": transport,
        "completed": completed,
        "clock": "logical",
        "steps": steps,
        "ticket": board.verdict("ticket", 2, "public-issue").decode(),
        "patch": repaired["limit.wat"],
        "receipt": final,
        "trace": s.trace(final),
    }
