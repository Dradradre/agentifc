"""Operator entry point. Cells never receive vault paths, operator credentials or policy flags."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sqlite3
import sys
from importlib.metadata import version
from pathlib import Path

from .bench import benchmark
from .demo import demonstrate
from .fixture import Fixture
from .gate import MAX_CANDIDATE, Board
from .run import run
from .store import MAX_FILE, Denied, Label, Store


def parser():
    p = argparse.ArgumentParser(
        prog="agentifc", description="Run coding agents across information boundaries."
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {version('agentifc')}")
    p.add_argument("--vault", type=Path, default=Path(".agentifc"), help="owner-only custody directory")
    sub = p.add_subparsers(dest="op", required=True)
    sub.add_parser("init", help="create a private local vault")
    check = sub.add_parser("doctor", help="exercise the local sandbox, examiner and installed native CLIs")
    check.add_argument("--require-clis", action="store_true", help="fail when either CLI is missing")
    check.add_argument("--json", action="store_true")
    i = sub.add_parser("import", help="bring an explicitly classified file into custody")
    i.add_argument("file", type=Path)
    i.add_argument("--public", action="store_true")
    i.add_argument("--trusted", action="store_true", help="owner vouches for source integrity")
    i = sub.add_parser("session", help="create, fork or conservatively resume a session")
    i.add_argument("name")
    i.add_argument("--parent")
    i.add_argument("--opaque", action="store_true")
    i = sub.add_parser("workspace", help="create a shared versioned Git checkout or inspect its head")
    i.add_argument("name")
    i.add_argument("--create", action="store_true")
    i.add_argument("--from-bundle")
    for tool in ("claude", "codex", "exec"):
        i = sub.add_parser(tool, help=f"run {tool} in an isolated Git checkout")
        i.add_argument("--session", help="continue an existing information-flow lineage")
        i.add_argument("--input", action="append", default=[], metavar="PATH=VERSION")
        i.add_argument("--out", action="append", default=[], metavar="PATH")
        i.add_argument("--history", help="initialize checkout from a labelled Git bundle")
        i.add_argument("--workspace", help="named checkout shared by both CLIs")
        i.add_argument(
            "--save-history", action="store_true", help="capture committed refs in a labelled bundle"
        )
        i.add_argument("--timeout", default=120, type=int)
        if tool == "exec":
            i.add_argument("command", nargs=argparse.REMAINDER)
        else:
            i.add_argument("--model")
            i.add_argument(
                "--fixture", action="store_true", help="local scripted response, no API key needed"
            )
            prompts = i.add_mutually_exclusive_group(required=True)
            prompts.add_argument("prompt", nargs="?")
            prompts.add_argument(
                "--prompt-from", metavar="VERSION", help="use a classified prompt artifact"
            )
    i = sub.add_parser("export", help="write public artifact bytes to stdout")
    i.add_argument("version")
    i = sub.add_parser("trace", help="inspect trusted, operator-only provenance as JSON")
    i.add_argument("event")
    i = sub.add_parser("board", help="open an immutable budget and fixed release schedule")
    i.add_argument("name")
    i.add_argument("--suite", required=True)
    i.add_argument("--recipient", required=True)
    i.add_argument("--bits", type=int, required=True)
    i.add_argument("--family", help="owner-assigned budget domain across equivalent suites")
    i.add_argument("--interval", type=float, required=True, help="seconds between closing times")
    i = sub.add_parser("submit", help="privately register a candidate before its slot closes")
    i.add_argument("name")
    i.add_argument("slot", type=int)
    i.add_argument("candidate")
    for op in ("verdict", "receipt"):
        i = sub.add_parser(
            op,
            help="read fixed public outcome" if op == "verdict" else "create a traceable release artifact",
        )
        i.add_argument("name")
        i.add_argument("slot", type=int)
        i.add_argument("--recipient", required=True)
    i = sub.add_parser("deliver", help="publish closed slots to the owner-pinned GitHub comment")
    i.add_argument("name")
    i = sub.add_parser("serve", help="serve only a board’s scheduled public verdicts on loopback")
    i.add_argument("name")
    i.add_argument("--recipient", required=True)
    i.add_argument("--port", type=int, default=8042)
    i = sub.add_parser("demo", help="run a complete failed-test repair and cross-agent Git handoff")
    mode = i.add_mutually_exclusive_group()
    mode.add_argument("--real-clis", action="store_true")
    mode.add_argument(
        "--live-repair",
        metavar="CODEX_MODEL",
        help="use scripted Claude seed and request a live Codex repair",
    )
    i.add_argument("--keep", type=Path, help="save the demo in a new vault")
    i.add_argument("--json", action="store_true")
    i = sub.add_parser("jo65", help="compare two policies on the historical jpmens/jo issue 65")
    i.add_argument("--output", type=Path, required=True, help="new directory for the report, patch and TAP")
    i.add_argument("--trials", type=int, default=1)
    i.add_argument("--source", type=Path, help="local Git repository containing the pinned ancestor")
    i.add_argument("--live", action="store_true", help="use both provider APIs instead of scripted replies")
    i.add_argument("--claude-model", default=os.environ.get("AGENTIFC_CLAUDE_MODEL"))
    i.add_argument("--codex-model", default=os.environ.get("AGENTIFC_CODEX_MODEL"))
    i = sub.add_parser("bench", help="compare three policies on paired synthetic fixtures")
    i.add_argument(
        "--repair-candidate", type=Path, help="replay the same supplied WAT or Wasm repair in all scenarios"
    )
    i.add_argument("--json", action="store_true")
    return p


def dump(obj):
    print(json.dumps(obj, ensure_ascii=True, indent=2))


def execute(args):
    op = args.op
    if op == "doctor":
        from .doctor import diagnose

        result = asyncio.run(diagnose(require_clis=args.require_clis))
        if args.json:
            dump(result)
        else:
            for row in result["checks"]:
                print(f"{row['status'].upper():<9} {row['check']:<22} {row['detail']}")
        return 0 if result["ready"] else 1
    if op == "demo":
        r = asyncio.run(demonstrate(actual=args.real_clis, vault=args.keep, live_model=args.live_repair))
        if args.json:
            dump(r)
        else:
            print("AgentIFC   /   PUBLIC ISSUE 014\n" + r["transport"] + "   ·   logical release clock\n")
            for idx, event, outcome in r["steps"]:
                print(f"{idx}    {event:<34}  {outcome}")
            if args.live_repair:
                print("Ticket completed" if r["completed"] else "Ticket requires review")
        return 0 if r["completed"] else 1
    if op == "jo65":
        from .jo65 import experiment

        if args.live and not (args.claude_model and args.codex_model):
            raise Denied("select both live models with --claude-model and --codex-model")
        models = {"claude": args.claude_model, "codex": args.codex_model} if args.live else None
        report = asyncio.run(experiment(args.output, args.trials, args.source, args.live, models))
        dump(report)
        return 0 if all(row.get("gate", {}).get("completed") for row in report["trials"]) else 1
    if op == "bench":
        if args.repair_candidate:
            with args.repair_candidate.open("rb") as f:
                repair = f.read(MAX_CANDIDATE + 1)
            if len(repair) > MAX_CANDIDATE:
                raise Denied("repair candidate exceeds grading limit")
            rows = benchmark(repair)
        else:
            rows = benchmark()
        if args.json:
            dump(rows)
        else:
            print("Synthetic policy fixtures · four paired tickets per row\n")
            print("bits  policy          complete   review   private payloads at mock sink")
            for bits in (0, 1, 2):
                for mode in ("unrestricted", "sticky", "agentifc"):
                    subset = [r for r in rows if r["budget"] == bits and r["policy"] == mode]
                    print(
                        f"{bits:>4}  {mode:<14}  {sum(r['completed'] for r in subset)}/4"
                        f"        {sum(r['needs_review'] for r in subset)}        "
                        f"{sum(r['private_payloads_at_sink'] for r in subset)}"
                    )
        return 0
    s = Store(args.vault, create=op == "init")
    try:
        b = Board(s)
        if op == "init":
            print(s.root)
        elif op == "import":
            with args.file.open("rb") as f:
                data = f.read(MAX_FILE + 1)
            print(s.ingest(args.file.name, data, Label(not args.public, not args.trusted)))
        elif op == "session":
            print(s.session(args.name, parent=args.parent, opaque=args.opaque))
        elif op == "workspace":
            print(s.workspace(args.name, create=args.create, version=args.from_bundle) or "empty")
        elif op == "export":
            sys.stdout.buffer.write(s.public(args.version))
        elif op == "trace":
            dump(s.trace(args.event))
        elif op == "board":
            b.create(args.name, args.suite, args.recipient, args.bits, args.interval, family=args.family)
            dump(dict(b.policy(args.name)))
        elif op == "deliver":
            from .sink import deliver

            asyncio.run(deliver(b, args.name, os.environ.get("GITHUB_TOKEN")))
            print("delivered")
        elif op == "serve":
            from aiohttp import web

            from .sink import public_app

            web.run_app(
                public_app(b, args.name, args.recipient), host="127.0.0.1", port=args.port, access_log=None
            )
        elif op == "submit":
            b.submit(args.name, args.slot, args.candidate)
            print("reserved")
        elif op == "verdict":
            sys.stdout.buffer.write(b.verdict(args.name, args.slot, args.recipient) + b"\n")
        elif op == "receipt":
            print(b.receipt(args.name, args.slot, args.recipient))
        else:
            items = {}
            for arg in args.input:
                path, sep, version = arg.partition("=")
                if not sep or not version or path in items:
                    raise Denied("expected unique PATH=VERSION inputs")
                items[path] = version
            sid = args.session or s.session(op)
            if op == "exec":
                cmd = args.command[1:] if args.command[:1] == ["--"] else args.command
                if not cmd or not (exe := shutil.which(cmd[0], path="/usr/bin:/bin")):
                    raise Denied("expected an executable after --")
                adapter = {"command": [exe, *cmd[1:]]}
            else:
                model = args.model or os.environ.get("AGENTIFC_" + op.upper() + "_MODEL")
                if args.fixture and not model:
                    model = "gpt-5.4" if op == "codex" else "claude-sonnet-4-6"
                adapter = {
                    "provider": op,
                    "prompt": args.prompt,
                    "prompt_version": args.prompt_from,
                    "model": model,
                    "fixture": Fixture() if args.fixture else None,
                }
            r = asyncio.run(
                run(
                    s,
                    sid,
                    items,
                    args.out,
                    history=args.history,
                    save_history=args.save_history,
                    workspace=args.workspace,
                    timeout=args.timeout,
                    **adapter,
                )
            )
            dump(r)
            return 0 if r["code"] == 0 else 1
        return 0
    finally:
        s.close()


def main():
    try:
        return execute(parser().parse_args())
    except (Denied, ValueError, OSError, sqlite3.Error) as exc:
        print(f"agentifc: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
