import asyncio
import json

import pytest

from agentifc.jo65 import experiment, private_suite, tap_count
from agentifc.store import Denied


def test_historical_driver_exit_zero_can_still_contain_a_failure():
    lines = [b"1..23", *(f"ok {n} - example".encode() for n in range(1, 24))]
    assert tap_count(b"\n".join(lines)) == 23
    lines[7] = b"not ok 7 - example"
    assert tap_count(b"\n".join(lines)) == 22
    lines[7] = lines[8]
    assert tap_count(b"\n".join(lines)) == 22
    assert tap_count(b"\n".join(lines[:-1])) == 0


def test_private_answers_use_the_same_public_contract_for_fresh_values():
    suite = private_suite()
    assert suite["runner"] == "native"
    for case in suite["cases"]:
        value = json.loads(case["stdin"])
        assert json.loads(case["stdout"]) == {"row": {"id": 7, "item": {"value": value}}}


def test_live_mode_requires_operator_keys_before_fetching_or_writing(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    output = tmp_path / "output"
    with pytest.raises(Denied, match="provider API keys"):
        asyncio.run(experiment(output, 1, source=tmp_path / "missing", live=True))
    assert not output.exists()
