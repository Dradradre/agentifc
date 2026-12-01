"""A trusted black-box examiner and a finite, scheduled public result board."""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import sys
import time

from .store import Denied, Label, Store, canonical, suite_fingerprint

IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
MAX_CANDIDATE = 256 * 1024


def check_suite(data):
    if isinstance(data, dict) and data.get("runner") in ("sh", "native"):
        cases = data.get("cases")
        if set(data) != {"runner", "cases"} or not isinstance(cases, list) or not 1 <= len(cases) <= 16:
            raise Denied("native suites require 1 to 16 cases")
        for case in cases:
            if not isinstance(case, dict) or set(case) != {"stdin", "stdout"}:
                raise Denied("native cases require stdin and stdout")
            if any(not isinstance(x, str) or len(x.encode()) > 65536 for x in case.values()):
                raise Denied("native case data must be bounded UTF-8 text")
        return data
    if not isinstance(data, dict) or set(data) != {"export", "cases"}:
        raise Denied("suite requires export and cases")
    if not isinstance(data["export"], str) or not IDENT.fullmatch(data["export"]):
        raise Denied("invalid export")
    cases = data["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= 64:
        raise Denied("suite must contain 1 to 64 cases")
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"args", "expect"}:
            raise Denied("case requires args and expect")
        if not isinstance(case["args"], list) or len(case["args"]) > 8:
            raise Denied("case accepts up to eight i32 arguments")
        if any(type(i) is not int or not -(2**31) <= i < 2**31 for i in [*case["args"], case["expect"]]):
            raise Denied("case values must be signed i32 integers")
    return data


def examine(candidate: bytes, suite: dict) -> bool:
    """Guest imports are empty. A fresh instance for each private input."""
    import wasmtime as w

    check_suite(suite)
    if not candidate or len(candidate) > MAX_CANDIDATE:
        return False
    config = w.Config()
    config.consume_fuel = True
    config.parallel_compilation = False
    config.cranelift_nan_canonicalization = True
    config.wasm_relaxed_simd_deterministic = True
    config.memory_reservation = 8 * 1024 * 1024
    config.memory_reservation_for_growth = 0
    config.wasm_threads = False
    config.wasm_multi_memory = False
    config.wasm_memory64 = False
    engine = w.Engine(config)
    try:
        module = w.Module(engine, candidate)
        if module.imports:
            return False
        for case in suite["cases"]:
            with w.Store(engine) as store:
                store.set_limits(
                    memory_size=8 * 1024 * 1024, table_elements=256, instances=1, tables=1, memories=1
                )
                store.set_fuel(100_000)
                instance = w.Instance(store, module, [])
                export = instance.exports(store).get(suite["export"])
                if not isinstance(export, w.Func):
                    return False
                signature = export.type(store)
                if signature.params != [w.ValType.i32()] * len(case["args"]):
                    return False
                if signature.results != [w.ValType.i32()]:
                    return False
                if export(store, *case["args"]) != case["expect"]:
                    return False
        return True
    except (w.WasmtimeError, w.Trap, ValueError, TypeError):
        return False


def grade_native(candidate, suite, protected=None):
    """Each case gets its own offline cell. Only that case's input crosses into it."""
    from .isolate import Cell

    for case in suite["cases"]:
        cell = Cell(protected)
        try:
            cell.put("program", candidate)
            cell.put("input", case["stdin"].encode())
            program = cell.work / "program"
            program.chmod(0o700)
            # Fixed entry point, no interpolation of untrusted strings into shell source.
            argv = [
                "/bin/sh",
                "-c",
                "ulimit -c 0 && ulimit -f 16384 && "
                + (
                    "exec /bin/sh ./program < ./input"
                    if suite["runner"] == "sh"
                    else "exec ./program < ./input"
                ),
            ]
            result = cell.run(argv, timeout=2)
            if result.returncode or result.stdout != case["stdout"].encode():
                return False
        except (Denied, OSError, subprocess.TimeoutExpired):
            return False
        finally:
            cell.close()
    return True


def grade(candidate, suite, protected=None):
    import base64

    if len(candidate) > MAX_CANDIDATE:
        return False
    check_suite(suite)
    if "runner" in suite:
        return grade_native(candidate, suite, protected)
    payload = canonical({"candidate": base64.b64encode(candidate).decode(), "suite": suite})
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-m", "agentifc.examiner"],
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            env={"PATH": "/usr/bin:/bin"},
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0 and result.stdout == b"PASS"


class Board:
    def __init__(self, store: Store, *, clock=time.time_ns):
        self.store = store
        self.clock = clock

    def create(self, name, suite, recipient, slots, interval, *, family=None):
        if (
            not isinstance(name, str)
            or not IDENT.fullmatch(name)
            or not isinstance(recipient, str)
            or not recipient
            or type(slots) is not int
            or not 0 <= slots <= 64
            or type(interval) not in (int, float)
            or not math.isfinite(interval)
            or not 0 < interval <= 86400
        ):
            raise Denied("invalid board policy")
        if int(interval * 1_000_000_000) == 0:
            raise Denied("zero-length slot")
        if self.store.event_label(suite) != Label(True, False):
            raise Denied("a private suite must be imported as SECRET/TRUSTED by its owner")
        definition = check_suite(json.loads(self.store.data(suite)))
        digest = hashlib.sha256(canonical(definition)).hexdigest()
        identity = suite_fingerprint(definition)
        family = digest if family is None else family
        if not isinstance(family, str) or not IDENT.fullmatch(family):
            raise Denied("invalid secret family")

        db = self.store.db
        with self.store.write():
            # An identical private suite remains in the same budget domain across imports.
            row = db.execute(
                """SELECT 1 FROM boards WHERE name=? OR family=? OR suite_digest=?""",
                (name, family, digest),
            ).fetchone()
            if row or db.execute("SELECT 1 FROM suite_keys WHERE digest=?", (identity,)).fetchone():
                raise Denied("board name or suite already has a release budget")
            start = self.clock()
            db.execute(
                "INSERT INTO boards VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    name,
                    suite,
                    recipient,
                    family,
                    digest,
                    slots,
                    start,
                    int(interval * 1_000_000_000),
                    start,
                ),
            )

            db.execute("INSERT INTO suite_keys VALUES(?,?)", (identity, name))

    def policy(self, name):
        row = self.store.db.execute("SELECT * FROM boards WHERE name=?", (name,)).fetchone()
        if row is None:
            raise Denied("unknown board")
        return row

    def deadline(self, policy, slot):
        if type(slot) is not int or not 1 <= slot <= policy["slots"]:
            raise Denied("slot outside the owner's release budget")
        return policy["start_ns"] + policy["interval_ns"] * slot

    def _tick(self, name):
        """Caller holds the write transaction. An observed deadline stays closed after a clock step."""
        db = self.store.db
        policy = self.policy(name)
        last = policy["start_ns"] + policy["slots"] * policy["interval_ns"]
        observed = min(self.clock(), last)
        if observed <= policy["watermark_ns"]:
            return policy["watermark_ns"]
        db.execute("UPDATE boards SET watermark_ns=? WHERE name=?", (observed, name))
        return observed

    def closed_slots(self, name):
        with self.store.write():
            observed = self._tick(name)
            p = self.policy(name)
            return min(p["slots"], (observed - p["start_ns"]) // p["interval_ns"])

    def submit(self, name, slot, candidate):
        policy = self.policy(name)
        closes = self.deadline(policy, slot)
        # This gate grades code originating on the public side only.
        source = self.store.public(candidate)
        db = self.store.db
        with self.store.write():
            closed = self._tick(name) >= closes
            prior = db.execute(
                "SELECT candidate FROM votes WHERE board=? AND slot=?", (name, slot)
            ).fetchone()
            if prior is None and not closed:
                db.execute("INSERT INTO votes VALUES(?,?,?,NULL)", (name, slot, candidate))
        # Return policy errors only after committing the observed clock, including on retries.
        if prior is not None:
            if prior[0] == candidate:
                return
            raise Denied("slot already reserved")
        if closed:
            raise Denied("slot closed")
        # Crash after reservation consumes this slot. No private diagnostic goes to the caller.
        result = grade(source, json.loads(self.store.data(policy["suite"])), self.store.root)
        with self.store.write():
            if self._tick(name) < closes:
                db.execute(
                    "UPDATE votes SET decision=? WHERE board=? AND slot=?", (int(result), name, slot)
                )

    def transcript(self, name, recipient):
        """Read all visible positions from a single clock observation and database snapshot."""
        with self.store.write():
            policy = self.policy(name)
            if recipient != policy["recipient"]:
                raise Denied("recipient outside release policy")
            now = self._tick(name)
            count = min(policy["slots"], (now - policy["start_ns"]) // policy["interval_ns"])
            rows = self.store.db.execute(
                "SELECT slot FROM votes WHERE board=? AND slot<=? AND decision=1", (name, count)
            )
            passed = {row[0] for row in rows}
            return tuple(b"PASS" if slot in passed else b"FAIL" for slot in range(1, count + 1))

    def verdict(self, name, slot, recipient) -> bytes:
        policy = self.policy(name)
        self.deadline(policy, slot)
        visible = self.transcript(name, recipient)
        if slot > len(visible):
            raise Denied("publication slot has not closed")
        return visible[slot - 1]

    def receipt(self, name, slot, recipient):
        result = self.verdict(name, slot, recipient)
        with self.store.write():
            candidate = self.store.db.execute(
                "SELECT candidate FROM votes WHERE board=? AND slot=?", (name, slot)
            ).fetchone()
            parents = [self.policy(name)["suite"]]
            if candidate:
                parents.append(candidate[0])
            return self.store._version("release", f"{name}/{slot}", result, Label(), parents)
