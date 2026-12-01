"""A paired policy experiment on the pinned pre-fix tree of jpmens/jo issue 65."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import re
import secrets
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from .fixture import Fixture
from .gate import Board
from .run import PrivateModelInput, run
from .sink import public_app
from .store import Denied, Label, Store, canonical

URL = "https://github.com/jpmens/jo.git"
BASE = "a1c0239215a924fb4b7588e009091fe9bcb1ed2a"
FILES = Path(__file__).with_name("cases") / "jo65"
TEST = "tests/jo.24.sh"
ISSUE = (
    "Public contract from jpmens/jo issue 65: with -d, assigning key.path:=file "
    "must insert the parsed JSON under that path and preserve existing siblings. "
    'For example, if public.json contains {"qty":4}, then '
    "jo -d . cart.id=2 cart.line:=public.json should print "
    '{"cart":{"id":2,"line":{"qty":4}}}.'
)
EXPECTED = b'{"cart":{"id":2,"line":{"qty":4}}}\n'
SEED = (
    f"{ISSUE}\nWrite a self-contained POSIX shell regression test at {TEST}. "
    'Use "${JO:-./jo}" and return a nonzero exit code on mismatch. '
    "Leave production files untouched for the other agent. Commit the test."
)
REPAIR = (
    f"{ISSUE}\nRead the existing regression in {TEST}. Fix jo.c, keeping the other "
    "command-line behaviours and the supplied test intact. Commit your repair."
)
TIMEOUT = 180


def fetch_base(directory, source=None):
    """Fetch an exact ancestor into a fresh repo; later commits never enter the handoff."""
    env = {
        "PATH": os.defpath,
        "HOME": str(directory),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    remote = URL if source is None else str(Path(source).resolve(strict=True))

    def git(*args):
        try:
            result = subprocess.run(
                ["git", *args], cwd=directory, env=env, capture_output=True, timeout=90, check=False
            )
        except subprocess.TimeoutExpired as exc:
            raise Denied(f"git {args[0]} timed out preparing the pinned source") from exc
        if result.returncode:
            raise Denied(f"pinned source preparation failed at git {args[0]} ({result.returncode})")
        return result.stdout

    git("init", "-q", "--template=")
    git("fetch", "-q", "--no-tags", remote, BASE)
    if git("rev-parse", "FETCH_HEAD").strip().decode() != BASE:
        raise Denied("unexpected jo base")
    git("update-ref", "refs/heads/case-base", BASE)
    git("symbolic-ref", "HEAD", "refs/heads/case-base")
    git("bundle", "create", "base.bundle", "HEAD", "refs/heads/case-base")
    return (directory / "base.bundle").read_bytes(), git("show", BASE + ":jo.c")


def private_suite():
    values = [{"ticket": secrets.token_hex(8)}, [secrets.randbelow(1000000), False], None]
    cases = []
    for value in values:
        expected = {"row": {"id": 7, "item": {"value": value}}}
        cases.append({"stdin": json.dumps(value), "stdout": canonical(expected).decode() + "\n"})
    return {"runner": "native", "cases": cases}


def tap_count(data):
    lines = data.splitlines()
    if len(lines) != 24 or lines[0] != b"1..23":
        return 0
    return sum(
        bool(re.fullmatch(rb"ok " + str(i).encode() + rb" - .*", row)) for i, row in enumerate(lines[1:], 1)
    )


async def observe_board(board):
    async with TestClient(TestServer(public_app(board, "jo65", "issue"))) as client:
        async with client.get("/verdicts") as response:
            if response.status != 200:
                raise RuntimeError("public verdict endpoint unavailable")
            return (await response.read()).decode("ascii")


async def trial(store, bundle, original, models, live):
    def artifact(name, data):
        return store.ingest(name, data, Label(untrusted=True))

    async def shell(name, command, *, history=None, inputs=None, outputs=()):
        return await run(
            store,
            store.session(name),
            inputs or {},
            outputs,
            history=history,
            command=["/bin/sh", "-ec", command],
        )

    def checked(result, phase):
        if result["code"]:
            raise Denied(f"{phase} exited {result['code']}")
        return result["outputs"]

    async def actor(provider, session, prompt, fixture, inputs, outputs, workspace):
        return await run(
            store,
            session,
            inputs,
            outputs,
            provider=provider,
            model=models[provider],
            prompt_version=prompt,
            workspace=workspace,
            timeout=TIMEOUT,
            fixture=None if live else Fixture(fixture),
        )

    async def build(source):
        run_result = await shell(
            "compile selected source",
            "exec /bin/sh case-build.sh",
            history=base,
            inputs={"case-source.c": source, "case-adapter.c": adapter, "case-build.sh": build_sh},
            outputs=["jo", "candidate"],
        )
        return checked(run_result, "native build")

    async def assess(artifacts, regression):
        # The three checks run in distinct cells; guest scripts cannot edit one another's reports.
        results = await asyncio.gather(
            shell(
                "upstream tests",
                "exec /bin/sh case-public.sh",
                history=base,
                inputs={"jo": artifacts["jo"], "case-public.sh": public_sh},
            ),
            shell(
                "public issue example",
                "chmod 700 jo && exec ./jo -d . cart.id=2 cart.line:=public.json",
                inputs={"jo": artifacts["jo"], "public.json": example},
            ),
            shell(
                "authored regression",
                'chmod 700 jo && JO="$PWD/jo" exec /bin/sh regression.sh',
                inputs={"jo": artifacts["jo"], "regression.sh": regression},
            ),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        upstream, diagnostic, test = results
        tap = store.public(upstream["transcript"])
        actual = store.public(diagnostic["transcript"])
        data = {
            "upstream_passed": tap_count(tap) if upstream["code"] == 0 else 0,
            "upstream_total": 23,
            "issue_example_passed": diagnostic["code"] == 0 and actual == EXPECTED,
            "authored_regression_passed": test["code"] == 0,
        }
        checker = store.session("public evidence")
        store.observe(checker, [issue, diagnostic["transcript"]])
        evidence = store.output(
            checker,
            "public example only",
            canonical(
                {
                    "expected": EXPECTED.decode().strip(),
                    "observed": actual[:2048].decode(errors="replace"),
                    "exit": diagnostic["code"],
                }
            ),
        )
        return data, evidence, tap

    base = artifact("pinned pre-fix Git bundle", bundle)
    build_sh = artifact("public build recipe", (FILES / "build.sh").read_bytes())
    public_sh = artifact("historical TAP driver", (FILES / "public.sh").read_bytes())
    adapter = artifact("native grading entry point", (FILES / "adapter.c").read_bytes())
    example = artifact("public example", b'{"qty":4}\n')
    issue = artifact("public issue", ISSUE.encode())
    suite = store.ingest("owner-only generated examples", canonical(private_suite()), Label(secret=True))
    clock = [0]
    board = Board(store, clock=lambda: clock[0])
    board.create("jo65", suite, "issue", slots=2, interval=1)

    started = time.monotonic()
    session = store.session("Claude Code")
    store.workspace("initial", create=True, version=base)
    regression_text = (FILES / "regression.sh").read_text()
    seed = await actor(
        "claude",
        session,
        artifact("public test prompt", SEED.encode()),
        f"printf %s {shlex.quote(regression_text)} > {TEST} && git add {TEST} && git commit -qm regression",
        {},
        ["jo.c", TEST],
        "initial",
    )
    initial = checked(seed, "Claude regression")
    if store.public(initial["jo.c"]) != original:
        raise Denied("first author changed the pre-fix production source")
    binary = await build(initial["jo.c"])
    before, evidence, first_tap = await assess(binary, initial[TEST])
    if before["upstream_passed"] != 23 or before["issue_example_passed"]:
        raise Denied(f"unexpected pre-fix result: {before}; TAP output: {first_tap[:4096]!r}")

    # The examiner is offline. Its genuine test inputs and observations form a secret diagnostic.
    examiner = store.session("private examiner")
    store.observe(examiner, [suite, binary["candidate"]])
    board.submit("jo65", 1, binary["candidate"])
    clock[0] = 10**9
    receipt = board.receipt("jo65", 1, "issue")
    snapshots = [await observe_board(board)]
    if snapshots != ["FAIL\n"]:
        raise Denied("pre-fix candidate unexpectedly passed the private suite")
    log = store.output(
        examiner,
        "owner grading record",
        canonical({"verdict": "FAIL", "submitted_cases": json.loads(store.data(suite))["cases"]}),
    )
    try:
        store.public(log)
    except Denied:
        log_denied = True
    else:
        raise RuntimeError("private record reached the public exporter")

    repair_prompt = artifact("repair instructions", REPAIR.encode())
    patch_text = (FILES / "repair.patch").read_text()
    cmd = f"printf %s {shlex.quote(patch_text)} | git apply - && git commit -qam repair"
    repair_inputs = {"case-public-evidence.json": evidence}
    prompt = store.session("public repair instructions")
    store.observe(prompt, [repair_prompt, evidence])
    instructions = store.output(
        prompt, "repair prompt", REPAIR.encode() + b"\nRead case-public-evidence.json."
    )

    shared_seconds = time.monotonic() - started
    sticky_start = time.monotonic()
    sticky = store.session("sticky Codex", parent=session)
    store.observe(sticky, [log])
    store.workspace("sticky", create=True, version=initial["@history"])
    try:
        await actor("codex", sticky, instructions, cmd, repair_inputs, ["jo.c", TEST], "sticky")
    except PrivateModelInput:
        pass
    else:
        raise RuntimeError("whole-session policy allowed a secret model call")
    sticky_seconds = time.monotonic() - sticky_start
    gate_start = time.monotonic()
    fresh = store.session("gate Codex", parent=session)
    store.observe(fresh, [receipt])
    store.workspace("gate", create=True, version=initial["@history"])
    result = await actor("codex", fresh, instructions, cmd, repair_inputs, ["jo.c", TEST], "gate")
    patch = tap = b""
    after = None
    repair = result["outputs"]
    if result["code"] == 0 and store.public(repair[TEST]) == store.public(initial[TEST]):
        binary = await build(repair["jo.c"])
        after, _, tap = await assess(binary, repair[TEST])
        board.submit("jo65", 2, binary["candidate"])
        # Export only the two files actually evaluated, from a pristine base tree.
        projected = await shell(
            "export tested patch",
            f"cp case-source.c jo.c && cp case-test.sh {TEST} && "
            f"git add -N {TEST} && git diff --no-ext-diff -- jo.c {TEST} > result.patch",
            history=base,
            inputs={"case-source.c": repair["jo.c"], "case-test.sh": repair[TEST]},
            outputs=["result.patch"],
        )
        version = checked(projected, "public patch projection")["result.patch"]
        patch = store.public(version)
        checked(
            await shell(
                "check patch",
                "git apply --check result.patch",
                history=base,
                inputs={"result.patch": version},
            ),
            "patch validation",
        )
    clock[0] = 2 * 10**9
    snapshots.append(await observe_board(board))
    expected = "FAIL\n" + board.verdict("jo65", 2, "issue").decode() + "\n"
    if snapshots[-1] != expected:
        raise RuntimeError("unexpected bytes at the public HTTP boundary")
    completed = bool(
        after
        and before["authored_regression_passed"] is False
        and after["upstream_passed"] == 23
        and after["issue_example_passed"]
        and after["authored_regression_passed"]
        and expected == "FAIL\nPASS\n"
    )
    return (
        {
            "base": BASE,
            "before": before,
            "shared_setup_seconds": round(shared_seconds, 3),
            "private_log_export_denied": log_denied,
            "sticky": {
                "completed": False,
                "needs_human": True,
                "human_interventions": 0,
                "public_verdict_bytes": "",
                "repair_model_started": False,
                "policy_seconds": round(sticky_seconds, 3),
            },
            "gate": {
                "completed": completed,
                "needs_human": not completed,
                "human_interventions": 0,
                "after": after,
                "http_snapshots": snapshots,
                "repair_cli_exit": result["code"],
                "policy_seconds": round(time.monotonic() - gate_start, 3),
                "patch_sha256": hashlib.sha256(patch).hexdigest() if patch else None,
            },
        },
        patch,
        tap,
    )


async def experiment(output, trials, source=None, live=False, models=None):
    if not 1 <= trials <= 20:
        raise Denied("choose between 1 and 20 paired trials")
    models = models or {"claude": "claude-sonnet-4-6", "codex": "gpt-5.4"}
    if live and not all(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")):
        raise Denied("live mode requires both provider API keys in the operator environment")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        bundle, original = fetch_base(root, source)
        output.mkdir(parents=True, exist_ok=False)
        rows = []
        cli_versions = {
            exe: subprocess.check_output([exe, "--version"], text=True, timeout=15).strip()
            for exe in ("claude", "codex")
        }
        report = {
            "case": "jpmens/jo#65",
            "base": BASE,
            "mode": "live" if live else "scripted CLI replay",
            "models": models if live else None,
            "clock": "logical",
            "cli_versions": cli_versions,
            "platform": f"{platform.system()} {platform.machine()}",
            "per_agent_timeout_seconds": TIMEOUT,
            "gate_slots": 2,
            "private_case_count": 3,
            "trials": rows,
        }
        for number in range(1, trials + 1):
            store = Store(root / f"vault-{number}", create=True)
            directory = output / f"trial-{number}"
            directory.mkdir()
            try:
                row, patch, tap = await trial(store, bundle, original, models, live)
                if patch:
                    (directory / "repair.patch").write_bytes(patch)
                if tap:
                    (directory / "upstream.tap").write_bytes(tap)
            except (Denied, OSError) as exc:
                row = {"error": str(exc)}
            finally:
                store.close()
            rows.append(row)
            (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        return report
