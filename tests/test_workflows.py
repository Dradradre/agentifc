import asyncio
import shutil
import subprocess

import pytest

from agentifc.bench import benchmark
from agentifc.demo import demonstrate
from agentifc.store import Store


@pytest.mark.parametrize("actual", [False, True])
def test_handoff(tmp_path, actual):
    if actual and not all(shutil.which(cli) for cli in ("claude", "codex")):
        pytest.skip("native coding CLIs are optional; use demo --real-clis on an installed pair")
    result = asyncio.run(demonstrate(actual=actual, vault=tmp_path))
    assert result["ticket"] == "PASS"
    assert [r[2].split()[0] for r in result["steps"]][1::3] == ["FAIL", "PASS"]
    s = Store(tmp_path)
    assert s.public(result["receipt"]) == b"PASS"
    assert s.event_label(result["patch"]).untrusted
    assert any(e["name"] == "git-bundle" for e in result["trace"])
    if actual:
        assert {e["name"] for e in result["trace"] if e["kind"] == "model-request"} == {"claude", "codex"}
    s.close()


def test_benchmark_pairs():
    rows = benchmark()
    assert len(rows) == 36
    assert len({(r["task"], r["budget"], r["policy"]) for r in rows}) == 36
    protected = [r for r in rows if r["policy"] == "agentifc"]
    assert all(
        r["released_verdicts"] <= r["budget"] and r["private_payloads_at_sink"] == 0 for r in protected
    )
    assert [r["completed"] for r in protected if r["task"] == "public-repair"] == [False, False, True]
    assert all(r["needs_review"] for r in protected if r["task"] in ("private-only", "resume-unknown"))


def test_cli_regular_file_flow(tmp_path):
    def cmd(*args):
        return subprocess.run(["agentifc", "--vault", str(tmp_path / "vault"), *args], capture_output=True)

    assert cmd("init").returncode == 0
    file = tmp_path / "f"
    file.write_bytes(b"hello")
    v = cmd("import", str(file), "--public").stdout.decode().strip()
    assert cmd("export", v).stdout == b"hello"
    private = cmd("import", str(file)).stdout.decode().strip()
    assert cmd("export", private).returncode == 2
    assert cmd("workspace", "team", "--create").returncode == 0
    assert cmd("exec", "--workspace", "team", "--input", f"f={v}", "--", "/bin/cat", "f").returncode == 0


def test_live_repair_keeps_unsuccessful_result(tmp_path, monkeypatch):
    from agentifc import demo
    from agentifc.fixture import Fixture

    if not all(shutil.which(cli) for cli in ("claude", "codex")):
        pytest.skip("requires both native coding CLIs")
    actual_run = demo.run

    async def scripted_provider(*args, **kwargs):
        if kwargs.get("provider") == "codex":
            assert kwargs["model"] == "test-live-model"
            assert "fixture" not in kwargs
            kwargs["fixture"] = Fixture("test -s public-diagnostic.json && test -s issue.txt")
        return await actual_run(*args, **kwargs)

    monkeypatch.setattr(demo, "run", scripted_provider)
    result = asyncio.run(demonstrate(vault=tmp_path, live_model="test-live-model"))
    assert result["ticket"] == "FAIL" and not result["completed"]


def test_benchmark_requires_public_contract_after_private_pass(tmp_path):
    from agentifc.bench import trial
    from agentifc.demo import FIXED

    # An off-by-several threshold still satisfies the three private sample points.
    repair = FIXED.replace(
        "i32.lt_s (local.get $n) (i32.const 0)", "i32.lt_s (local.get $n) (i32.const -5)"
    ).encode()
    result = trial(tmp_path, "agentifc", "public-repair", 2, repair)
    assert result["scheduled_transcript"] == ["FAIL", "PASS"]
    assert result["needs_review"] and not result["completed"]


def test_doctor_distinguishes_optional_and_required_clis(monkeypatch):
    from agentifc.doctor import diagnose

    real_which = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, *args, **kwargs: (
            None if name in ("claude", "codex") else real_which(name, *args, **kwargs)
        ),
    )
    for required in (False, True):
        outcome = asyncio.run(diagnose(require_clis=required))
        assert outcome["ready"] is (not required)
        assert [row["status"] for row in outcome["checks"][-2:]] == ["fail" if required else "optional"] * 2
