import asyncio
import json

import pytest

from agentifc.gateway import Gateway
from agentifc.store import Denied, Store
from agentifc.stream import UpstreamError, events


def collect(data, width, limit=10**6):
    async def chunks():
        for i in range(0, len(data), width):
            yield data[i : i + width]

    async def parse():
        return [value async for _, value in events(chunks(), limit)]

    return asyncio.run(parse())


@pytest.mark.parametrize("ending", [b"\r", b"\r\n", b"\n"])
def test_sse_events_independent_of_transport(ending):
    data = ending.join(
        [
            b"\xef\xbb\xbf: open",
            b"",
            b"event: delta",
            b'data: {"name":',
            b'data: "sample"}',
            b"",
            b"data: [DONE]",
            b"",
            b'data: {"unfinished":true}',
        ]
    )
    for width in (1, 2, 3, 7, 17, 1024):
        assert collect(data, width) == [None, {"name": "sample"}, None]


def test_large_event_and_bounded_incomplete_event():
    obj = {"value": "a" * 200_000}
    assert collect(b"data: " + json.dumps(obj).encode() + b"\n\n", 4096) == [obj]
    with pytest.raises(UpstreamError, match="size limit"):
        collect(b"data: " + b"a" * 4100, 79, limit=4096)
    with pytest.raises(UpstreamError, match="JSON"):
        collect(b"data: bad\n\n", 1)


def test_server_item_ancestry_and_inline_client_ids(tmp_path):
    store = Store(tmp_path, create=True)
    sid = store.session("client")
    gateway = Gateway(store, sid, "codex", "test")
    full = {"input": [{"type": "message", "role": "user", "id": "client-generated", "content": "hello"}]}
    gateway.authorize(full)
    assert "id" not in full["input"][0]
    gateway.record(
        {"type": "response.output_item.done", "item": {"type": "reasoning", "id": "owned"}}, store.head(sid)
    )
    child = Gateway(store, store.session("fork", parent=sid), "codex", "test")
    child.authorize({"input": [{"type": "reasoning", "id": "owned"}]})
    stranger = Gateway(store, store.session("independent"), "codex", "test")
    with pytest.raises(Denied):
        stranger.authorize({"input": [{"type": "reasoning", "id": "owned"}]})
    with pytest.raises(Denied):
        stranger.authorize({"input": "retry"})
    store.close()
