"""Exercise actual local isolation and provider adapters with public synthetic inputs."""

from __future__ import annotations

import platform
import shutil
import socket
import tempfile
from pathlib import Path

from .fixture import Fixture
from .gate import grade
from .isolate import Cell
from .run import run
from .store import Denied, Store


async def diagnose(*, require_clis=False):
    backend = {"Darwin": "Seatbelt", "Linux": "bubblewrap"}.get(platform.system(), "unsupported OS")
    rows = []
    with tempfile.TemporaryDirectory(prefix="ifc-check-") as temp:
        root = Path(temp)
        control = root / "host-only"
        control.write_text("local test marker")
        cell = Cell()
        try:
            cell.put("inside", b"public probe")
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                script = (
                    'test -s inside && ! cat "$1" >/dev/null 2>&1 && '
                    "! (exec 3<>/dev/tcp/127.0.0.1/$2) 2>/dev/null && "
                    "git init --template= -q -b main"
                )
                probe = await cell.execute(
                    [
                        "/bin/bash",
                        "-c",
                        script,
                        "probe",
                        str(control),
                        str(listener.getsockname()[1]),
                    ],
                    timeout=10,
                )
            isolated = probe.returncode == 0
        except (OSError, Denied):
            isolated = False
        finally:
            cell.close()
        hint = f"{backend} read a projected file, isolated the host marker and socket, and initialized Git."
        if not isolated:
            hint = (
                f"Check {backend} and system Git. Linux needs working bubblewrap user namespaces. "
                "See the platform section in docs/field-guide.md."
            )
        rows.append({"check": "checkout", "status": "pass" if isolated else "fail", "detail": hint})
        suite = {"export": "test", "cases": [{"args": [], "expect": 1}]}
        works = grade(b'(module (func (export "test") (result i32) i32.const 1))', suite)
        rows.append(
            {
                "check": "private Wasm examiner",
                "status": "pass" if works else "fail",
                "detail": "Independent worker evaluated a fixed module."
                if works
                else "Check the installation with uv sync --frozen.",
            }
        )
        store = Store(root / "vault", create=True)
        try:
            for provider, model in (("claude", "claude-sonnet-4-6"), ("codex", "gpt-5.4")):
                if shutil.which(provider) is None:
                    status = "fail" if require_clis else "optional"
                    detail = "Native executable missing from PATH."
                elif not isolated:
                    status, detail = "skip", "Requires a working checkout sandbox."
                else:
                    fixture = Fixture()
                    try:
                        result = await run(
                            store,
                            store.session(provider),
                            {},
                            [],
                            provider=provider,
                            model=model,
                            prompt="Reply to the local compatibility probe.",
                            fixture=fixture,
                            timeout=30,
                        )
                        ok = result["code"] == 0 and fixture.requests > 0
                    except (OSError, Denied):
                        ok = False
                    status = "pass" if ok else "fail"
                    detail = (
                        "Native CLI completed a local model turn."
                        if ok
                        else "Check the native executable and supported CLI flags in docs/field-guide.md."
                    )
                rows.append({"check": provider, "status": status, "detail": detail})
        finally:
            store.close()
    return {
        "ready": all(r["status"] != "fail" for r in rows),
        "platform": platform.system(),
        "checks": rows,
    }
