import asyncio

import aiohttp
from aiohttp import web

from agentifc.demo import PRIVATE_TESTS
from agentifc.fixture import Fixture
from agentifc.gate import Board
from agentifc.gateway import Gateway
from agentifc.sink import public_app
from agentifc.store import Label, Store, canonical


def test_http_ws_and_opaque_fail_closed(tmp_path):
    async def check():
        s = Store(tmp_path, create=True)
        f = Fixture()
        sid = s.session("codex")
        gate = Gateway(s, sid, "codex", "fixture", fixture=f)
        await gate.start()
        try:
            base = f"http://127.0.0.1:{gate.port}/v1/responses"
            headers = {"Authorization": "Bearer " + gate.token}
            async with aiohttp.ClientSession() as client:
                async with client.post(base, json={"model": "fixture", "input": "a"}) as r:
                    assert r.status == 403
                async with client.post(base, headers=headers, json={"model": "fixture", "input": "a"}) as r:
                    assert r.status == 200
                    parent = (await r.json())["id"]
                async with client.ws_connect(base, headers=headers) as ws:
                    await ws.send_json(
                        {
                            "type": "response.create",
                            "model": "fixture",
                            "previous_response_id": parent,
                            "input": [{"role": "user", "content": "b"}],
                        }
                    )
                    async for msg in ws:
                        event = msg.json()
                        if event["type"] == "response.completed":
                            break
                    assert event["response"]["status"] == "completed"
                for payload in (
                    {"tools": [{"type": "web_search"}]},
                    {"mcp_servers": [{}]},
                    {"input": [{"type": "item_reference", "id": "external"}]},
                ):
                    async with client.post(
                        base, headers=headers, json={"model": "fixture", **payload}
                    ) as r:
                        assert r.status == 403
                gate.record(
                    {
                        "type": "response.output_item.done",
                        "item": {"type": "compaction", "encrypted_content": "recorded-opaque"},
                    },
                    s.head(sid),
                )
                async with client.post(
                    base,
                    headers=headers,
                    json={
                        "model": "fixture",
                        "input": [{"type": "compaction", "encrypted_content": "recorded-opaque"}],
                    },
                ) as r:
                    assert r.status == 200
                before = f.requests
                async with client.post(
                    base, headers=headers, json={"previous_response_id": "unknown"}
                ) as r:
                    assert r.status == 403
                async with client.post(base, headers=headers, json={"input": "plain"}) as r:
                    assert r.status == 403
                assert f.requests == before
        finally:
            await gate.close()
            s.close()

    asyncio.run(check())


def test_public_board_returns_only_closed_slots(tmp_path):
    async def check():
        now = [0]
        s = Store(tmp_path, create=True)
        b = Board(s, clock=lambda: now[0])
        b.create("ticket", s.ingest("suite", canonical(PRIVATE_TESTS), Label(secret=True)), "issue", 2, 1)
        runner = web.AppRunner(public_app(b, "ticket", "issue"))
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        try:
            url = f"http://127.0.0.1:{runner.addresses[0][1]}"
            async with aiohttp.ClientSession() as client:
                for clock, expected in ((0, b""), (10**9, b"FAIL\n"), (2 * 10**9, b"FAIL\nFAIL\n")):
                    now[0] = clock
                    async with client.get(url + "/verdicts") as r:
                        assert await r.read() == expected
                async with client.get(url + "/trace") as r:
                    assert r.status == 404
        finally:
            await runner.cleanup()
            s.close()

    asyncio.run(check())


def test_isolated_cell_uses_gateway_only(tmp_path):
    import socket

    from agentifc.isolate import Cell

    async def check():
        s = Store(tmp_path, create=True)
        gateway = Gateway(s, s.session("transport"), "codex", "fixture", fixture=Fixture())
        await gateway.start()
        cell = Cell()
        cell.sock = gateway.socket
        try:
            body = '{"model":"fixture","input":"hello"}'
            request = (
                f"POST /v1/responses HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {gateway.token}\r\n"
                f"Content-Type: application/json\r\nConnection: close\r\nContent-Length: {len(body)}\r\n\r\n{body}"
            )
            args = [
                "/bin/bash",
                "-c",
                'exec 3<>/dev/tcp/127.0.0.1/$1 && printf "%s" "$2" >&3 && cat <&3',
                "probe",
                str(gateway.port),
                request,
            ]
            result = await asyncio.to_thread(cell.run, args, port=gateway.port)
            assert result.returncode == 0 and b"fixture-ok" in result.stdout
            with socket.socket() as other:
                other.bind(("127.0.0.1", 0))
                other.listen()
                probe = ["/bin/bash", "-c", f"exec 3<>/dev/tcp/127.0.0.1/{other.getsockname()[1]}"]
                assert (await asyncio.to_thread(cell.run, probe, port=gateway.port)).returncode != 0
        finally:
            cell.close()
            await gateway.close()
            s.close()

    asyncio.run(check())


def test_upstream_transport_and_credentials(tmp_path, monkeypatch):
    import json

    from agentifc.gateway import UPSTREAM

    async def check():
        observed = []

        async def remote(request):
            observed.append(request.headers["Authorization"])
            completed = {
                "type": "response.completed",
                "response": {"id": "from-upstream", "object": "response", "output": []},
            }
            if request.method == "GET":
                ws = web.WebSocketResponse()
                await ws.prepare(request)
                event = await ws.receive_json()
                assert event["previous_response_id"] == "from-upstream"
                await ws.send_json(
                    {**completed, "response": {**completed["response"], "id": "from-socket"}}
                )
                await ws.close()
                return ws
            return web.Response(text=f"data: {json.dumps(completed)}\n\n", content_type="text/event-stream")

        app = web.Application()
        app.router.add_route("*", "/v1/responses", remote)
        upstream = web.AppRunner(app)
        await upstream.setup()
        await web.TCPSite(upstream, "127.0.0.1", 0).start()
        monkeypatch.setitem(UPSTREAM, "codex", f"http://127.0.0.1:{upstream.addresses[0][1]}")
        s = Store(tmp_path, create=True)
        sid = s.session("real protocol")
        gate = Gateway(s, sid, "codex", "fixture", key="operator-fixture-key")
        await gate.start()
        try:
            url = f"http://127.0.0.1:{gate.port}/v1/responses"
            auth = {"Authorization": "Bearer " + gate.token}
            async with aiohttp.ClientSession() as client:
                async with client.post(url, json={"model": "fixture", "input": "ok"}, headers=auth) as r:
                    assert r.status == 200 and b"from-upstream" in await r.read()
                async with client.ws_connect(url, headers=auth) as ws:
                    await ws.send_json(
                        {
                            "type": "response.create",
                            "previous_response_id": "from-upstream",
                            "input": "next",
                        }
                    )
                    assert (await ws.receive_json())["response"]["id"] == "from-socket"
                assert observed == ["Bearer operator-fixture-key"] * 2
                for payload in (
                    {"future_state": "ref"},
                    {"input": [{"id": "unmanaged"}]},
                    {"tools": [{"type": "namespace", "tools": [{"type": "web_search"}]}]},
                ):
                    async with client.post(url, json=payload, headers=auth) as r:
                        assert r.status == 403
                assert len(observed) == 2
        finally:
            await gate.close()
            await upstream.cleanup()
            s.close()

    asyncio.run(check())


def test_relay_joins_anthropic_signatures_and_sanitizes_http_errors(tmp_path, monkeypatch):
    import json

    import pytest

    from agentifc.gateway import UPSTREAM
    from agentifc.store import Denied

    async def check():
        async def provider(req):
            body = await req.json()
            if body.get("stream") is not True:
                return web.json_response({"operator_detail": "synthetic-private-detail"}, status=429)
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(req)
            messages = [
                {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking"}},
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "signature_delta", "signature": "part1"},
                },
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "signature_delta", "signature": "part2"},
                },
                {"type": "content_block_stop", "index": 0},
            ]
            for msg in messages:
                data = json.dumps(msg, indent=2)
                wire = b"\r\n".join(b"data: " + line.encode() for line in data.splitlines()) + b"\r\n\r\n"
                for i in range(0, len(wire), 7):
                    await response.write(wire[i : i + 7])
            await response.write_eof()
            return response

        app = web.Application()
        app.router.add_post("/v1/messages", provider)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        monkeypatch.setitem(UPSTREAM, "claude", f"http://127.0.0.1:{runner.addresses[0][1]}")
        store = Store(tmp_path, create=True)
        sid = store.session("owner")
        gateway = Gateway(store, sid, "claude", "local", key="synthetic-key")
        await gateway.start()
        try:
            url = f"http://127.0.0.1:{gateway.port}/v1/messages"
            headers = {"x-api-key": gateway.token}
            async with aiohttp.ClientSession() as client:
                async with client.post(
                    url, headers=headers, json={"model": "local", "stream": True, "messages": []}
                ) as response:
                    assert b"content_block_stop" in await response.read()
                assert store.knows_seal(sid, "claude", "part1part2")
                assert not store.knows_seal(sid, "claude", "part1")
                async with client.post(
                    url, headers=headers, json={"model": "local", "messages": []}
                ) as response:
                    assert response.status == 429
                    assert b"synthetic-private-detail" not in await response.read()
            peer = Gateway(store, store.session("other"), "claude", "local")
            with pytest.raises(Denied):
                peer.authorize(
                    {
                        "messages": [
                            {
                                "role": "assistant",
                                "content": [
                                    {"type": "thinking", "thinking": "example", "signature": "part1part2"}
                                ],
                            }
                        ]
                    }
                )
        finally:
            await gateway.close()
            await runner.cleanup()
            store.close()

    asyncio.run(check())


def test_websocket_refuses_provider_redirect(tmp_path, monkeypatch):
    from agentifc.gateway import UPSTREAM

    async def check():
        arrivals = []

        async def redirect(request):
            raise web.HTTPFound("/elsewhere")

        async def other(request):
            arrivals.append(True)
            return web.Response(status=400)

        app = web.Application()
        app.router.add_get("/v1/responses", redirect)
        app.router.add_get("/elsewhere", other)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        monkeypatch.setitem(UPSTREAM, "codex", f"http://127.0.0.1:{runner.addresses[0][1]}")
        store = Store(tmp_path, create=True)
        gateway = Gateway(store, store.session("socket"), "codex", "test", key="local-fixture-only")
        await gateway.start()
        try:
            async with (
                aiohttp.ClientSession() as client,
                client.ws_connect(
                    f"http://127.0.0.1:{gateway.port}/v1/responses",
                    headers={"Authorization": "Bearer " + gateway.token},
                ) as ws,
            ):
                await ws.send_json({"type": "response.create", "model": "test", "input": "fixture"})
                result = await ws.receive()
                assert result.type == aiohttp.WSMsgType.CLOSE and result.data == 1011
            assert arrivals == []
        finally:
            await gateway.close()
            await runner.cleanup()
            store.close()

    asyncio.run(check())


def test_github_retry_delivers_identical_pinned_comment(tmp_path, monkeypatch):
    import pytest

    from agentifc.sink import deliver
    from agentifc.store import Denied

    async def check():
        calls = []

        async def publish(req):
            calls.append((req.method, req.path, req.headers["Authorization"], await req.json()))
            return web.json_response({}, status=503 if len(calls) == 1 else 200)

        app = web.Application()
        app.router.add_route("*", "/{rest:.*}", publish)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        monkeypatch.setattr("agentifc.sink.GITHUB_API", f"http://127.0.0.1:{runner.addresses[0][1]}")
        s = Store(tmp_path, create=True)
        now = [0]
        b = Board(s, clock=lambda: now[0])
        b.create(
            "nightly",
            s.ingest("suite", canonical(PRIVATE_TESTS), Label(secret=True)),
            "github://example/demo/comments/9",
            1,
            1,
        )
        try:
            with pytest.raises(Denied, match="final slot"):
                await deliver(b, "nightly", "local")
            now[0] = 10**9
            with pytest.raises(Denied, match="GITHUB_TOKEN"):
                await deliver(b, "nightly", None)
            assert not calls
            with pytest.raises(Denied, match="503"):
                await deliver(b, "nightly", "local")
            await deliver(b, "nightly", "local")
            assert (
                calls
                == [
                    (
                        "PATCH",
                        "/repos/example/demo/issues/comments/9",
                        "Bearer local",
                        {"body": "AgentIFC\n\n1. FAIL"},
                    )
                ]
                * 2
            )
        finally:
            s.close()
            await runner.cleanup()

    asyncio.run(check())
