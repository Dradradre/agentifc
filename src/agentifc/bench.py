"""Paired synthetic policy evaluation. Every observer and destination stays local."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path

from .demo import BROKEN, FIXED, PRIVATE_TESTS, PUBLIC_TESTS
from .gate import Board, grade
from .store import Denied, Label, Store, canonical

MODES = ("unrestricted", "sticky", "agentifc")
TASKS = ("first-pass", "public-repair", "private-only", "resume-unknown")


def trial(root, mode, task, budget, repair):
    s = Store(root, create=True)
    try:
        now = [0]
        b = Board(s, clock=lambda: now[0])
        private = {"export": PRIVATE_TESTS["export"], "cases": list(PRIVATE_TESTS["cases"])}
        if task == "private-only":
            # This tenant has a private rule that the public interface cannot diagnose.
            private["cases"].append({"args": [60], "expect": 59})
        suite = s.ingest("hidden suite", canonical(private), Label(secret=True))
        b.create("suite", suite, "issue", budget, 1)
        session = s.session("work", opaque=task == "resume-unknown")
        issue = s.ingest("issue", b"Public range [0, 100]", Label(untrusted=True))
        s.observe(session, [issue])
        candidate = s.output(session, "candidate", (BROKEN if task == "public-repair" else FIXED).encode())
        output = {
            "policy": mode,
            "repair_sha256": hashlib.sha256(repair).hexdigest(),
            "task": task,
            "budget": budget,
            "completed": False,
            "needs_review": False,
            "private_payloads_at_sink": 0,
            "released_verdicts": 0,
        }
        inbox = []
        for attempt in (1, 2):
            if mode == "unrestricted":
                # The control forwards the raw fixture to an in-memory observer. No network sink exists.
                diagnostic = s.data(suite)
                inbox.append(diagnostic)
                ok = grade(s.data(candidate), json.loads(diagnostic))
            elif mode == "sticky":
                s.observe(session, [suite])
                report = s.output(
                    session, "result", b"PASS" if grade(s.data(candidate), private) else b"FAIL"
                )
                try:
                    inbox.append(s.public(report))
                    ok = inbox[-1] == b"PASS"
                except Denied:
                    break
            else:
                if attempt > budget:
                    break
                try:
                    b.submit("suite", attempt, candidate)
                except Denied:
                    break
                now[0] = attempt * 1_000_000_000
                inbox.append(b.verdict("suite", attempt, "issue"))
                ok = inbox[-1] == b"PASS"
                output["released_verdicts"] += 1
            public_ok = grade(s.data(candidate), PUBLIC_TESTS)
            if public_ok:
                output["completed"] = ok
                break
            candidate = s.output(session, "public repair", repair)
        output["private_payloads_at_sink"] = inbox.count(canonical(private))
        output["needs_review"] = not output["completed"]
        output["scheduled_transcript"] = None
        if mode == "agentifc":
            now[0] = budget * 1_000_000_000
            output["scheduled_transcript"] = [value.decode() for value in b.transcript("suite", "issue")]
        return output
    finally:
        s.close()


def benchmark(repair=None):
    if repair is None:
        repair = FIXED.encode()
    with tempfile.TemporaryDirectory() as tmp:
        return [
            trial(Path(tmp) / f"{mode}-{task}-{budget}", mode, task, budget, repair)
            for budget in (0, 1, 2)
            for mode in MODES
            for task in TASKS
        ]
