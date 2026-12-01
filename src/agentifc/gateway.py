"""Per-cell model boundary. Upstream credentials remain in the trusted parent."""

from __future__ import annotations

import asyncio
import hmac
import secrets
import sys
import tempfile
from pathlib import Path

import aiohttp
from aiohttp import WSMsgType, web

from .store import Denied, Store
from .stream import WIRE_LIMIT, UpstreamError, events, read_json_body

UPSTREAM = {"claude": "https://api.anthropic.com", "codex": "https://api.openai.com"}
ROUTES = {
    "claude": {"/v1/messages", "/v1/messages/count_tokens"},
    "codex": {"/v1/responses", "/v1/responses/compact"},
}
# The accepted protocol surface is explicit. New provider features require review.
FIELDS = {
    "codex": set(
        """type model input instructions previous_response_id tools tool_choice stream store
        include reasoning text metadata client_metadata prompt_cache_key prompt_cache_retention
        parallel_tool_calls max_output_tokens max_tool_calls temperature top_p service_tier truncation
        stream_options generate""".split()
    ),
    "claude": set(
        """model messages system max_tokens metadata tools tool_choice stream thinking
        output_config context_management temperature top_p top_k stop_sequences service_tier cache_control""".split()
    ),
}
CONTENT_TYPES = set(
    """message input_text output_text text reasoning summary_text reasoning_text compaction
    function_call function_call_output custom_tool_call custom_tool_call_output tool_use tool_result
    thinking redacted_thinking ephemeral""".split()
)


def validate_tools(definitions, provider):
    if not isinstance(definitions, list):
        raise Denied("invalid tools")
    for tool in definitions:
        if not isinstance(tool, dict):
            raise Denied("invalid tool")
        kind = tool.get("type", "custom" if provider == "claude" else None)
        if kind in {"custom", "function"} and "name" in tool:
            continue
        if provider == "codex" and kind == "namespace":
            validate_tools(tool.get("tools"), provider)
        else:
            raise Denied("server-side tool outside policy")


def sealed_state(obj):
    if obj.get("type") == "redacted_thinking":
        return obj.get("data")
    if obj.get("type") in {"thinking", "signature_delta"}:
        return obj.get("signature")
    return obj.get("encrypted_content")


def objects(value):
    if isinstance(value, dict):
        yield value
        for key, item in value.items():
            # A client tool's arguments are application data, including arbitrary JSON schemas.
            if key == "input" and value.get("type") in {"tool_use", "custom_tool_call"}:
                continue
            yield from objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from objects(item)


async def reject_redirect(_client, _context, params):
    params.response.close()
    raise UpstreamError("provider redirects are disabled")


class Gateway:
    def __init__(self, store: Store, session, provider, model, *, key=None, fixture=None):
        self.store, self.session = store, session
        self.provider, self.model, self.key = provider, model, key
        self.fixture = fixture
        self.token = secrets.token_hex(32)
        self.runner = self.client = self.private = self.socket = None

    async def start(self):
        app = web.Application(client_max_size=WIRE_LIMIT)
        app.router.add_route("*", "/{tail:.*}", self.dispatch)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = self.runner.addresses[0][1]
        if sys.platform.startswith("linux"):
            # sockaddr_un has a short fixed path field, independent of the owner's TMPDIR.
            self.private = tempfile.TemporaryDirectory(prefix="ifc-gw-", dir="/tmp")
            self.socket = Path(self.private.name) / "model.sock"
            await web.UnixSite(self.runner, str(self.socket)).start()
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(reject_redirect)
        self.client = aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=[trace],
            timeout=aiohttp.ClientTimeout(total=180),
            auto_decompress=True,
            trust_env=False,
        )

    async def close(self):
        if self.runner:
            await self.runner.cleanup()
        if self.client:
            await self.client.close()
        if self.private:
            self.private.cleanup()

    def normalize_item_ids(self, items):
        """Keep provider references in custody. Locally constructed inline items need no server ID."""
        if not isinstance(items, list):
            return False
        unknown = False
        for item in items:
            if not isinstance(item, dict) or "id" not in item:
                continue
            identifier = item["id"]
            if not isinstance(identifier, str) or not identifier:
                raise Denied("invalid item identifier")
            if self.store.knows_seal(self.session, "codex:item", identifier):
                continue
            kind = item.get("type", "message" if "role" in item else None)
            required = {
                "message": {"role", "content"},
                "function_call": {"call_id", "name", "arguments"},
                "custom_tool_call": {"call_id", "name", "input"},
                "function_call_output": {"call_id", "output"},
                "custom_tool_call_output": {"call_id", "output"},
            }
            if kind in required and required[kind].issubset(item):
                del item["id"]
            else:
                unknown = True
        return unknown

    def authorize(self, body):
        if not isinstance(body, dict):
            raise Denied("invalid request")
        unknown = False
        if body.get("model", self.model) != self.model:
            raise Denied("model outside policy")
        if body.keys() - FIELDS[self.provider]:
            raise Denied("unsupported request field")
        previous = body.get("previous_response_id")
        if previous is not None and (not isinstance(previous, str) or not previous):
            raise Denied("invalid response identifier")
        validate_tools(body.get("tools", []), self.provider)
        choice = body.get("tool_choice", "auto")
        selected = choice.get("type") if isinstance(choice, dict) else choice
        if selected not in {"auto", "none", "required", "any", "tool", "function", "custom"}:
            raise Denied("unsupported tool selection")
        for obj in objects([body.get(k) for k in ("input", "messages", "system")]):
            if obj.keys() & {"file_id", "file_url", "image_url", "container_id", "vector_store_ids"}:
                raise Denied("unmanaged remote input")
            if ("id" in obj and not (obj.get("type") or obj.get("role"))) or (
                "type" in obj and obj["type"] not in CONTENT_TYPES
            ):
                raise Denied("unsupported content type")
            # Missing state in an explicitly opaque item is also an unknown ancestor.
            blob = sealed_state(obj)
            if blob is not None or obj.get("type") in {"compaction", "redacted_thinking", "thinking"}:
                if (
                    not isinstance(blob, str)
                    or not blob
                    or not self.store.knows_seal(self.session, self.provider, blob)
                ):
                    unknown = True
        if self.provider == "codex":
            unknown |= self.normalize_item_ids(body.get("input"))
        return self.store.authorize_request(
            self.session, self.provider, body.get("previous_response_id"), opaque=unknown
        )

    def record(self, obj, head):
        if not isinstance(obj, dict):
            return
        metadata = obj.get("response", obj)
        if isinstance(metadata, dict) and (
            metadata.get("object") == "response"
            or obj.get("type") in {"response.created", "response.completed"}
        ):
            rid = metadata.get("id")
            if isinstance(rid, str):
                self.store.remember(self.session, self.provider, rid, head)
        # Only provider-emitted state fields establish custody. A tool result may
        # contain arbitrary JSON that happens to use the same field names.
        items = []
        if isinstance(metadata, dict) and metadata.get("object") in {"response", "response.compaction"}:
            items = metadata.get("output", [])
        elif obj.get("type") == "response.output_item.done":
            items = [obj.get("item")]
        elif obj.get("type") == "message":
            items = obj.get("content", [])
        elif obj.get("type") == "content_block_start":
            items = [obj.get("content_block")]
        for item in items:
            if self.provider == "codex" and isinstance(item, dict) and isinstance(item.get("id"), str):
                self.store.save_seal(self.session, "codex:item", item["id"])
            if isinstance(item, dict) and item.get("type") in {
                "reasoning",
                "compaction",
                "thinking",
                "redacted_thinking",
            }:
                blob = sealed_state(item)
                if isinstance(blob, str) and blob:
                    self.store.save_seal(self.session, self.provider, blob)

    def headers(self, request):
        if self.provider == "claude":
            headers = {"x-api-key": self.key, "anthropic-version": "2023-06-01"}
            if beta := request.headers.get("anthropic-beta"):
                headers["anthropic-beta"] = beta
            return headers
        headers = {"Authorization": "Bearer " + self.key}
        if beta := request.headers.get("OpenAI-Beta"):
            headers["OpenAI-Beta"] = beta
        return headers

    async def dispatch(self, request):
        credential = request.headers.get("x-api-key", "") or request.headers.get(
            "Authorization", ""
        ).removeprefix("Bearer ")
        if not hmac.compare_digest(credential.encode(), self.token.encode()):
            raise web.HTTPForbidden()
        if request.path not in ROUTES[self.provider]:
            raise web.HTTPNotFound()
        try:
            if request.method == "GET" and request.headers.get("Upgrade", "").lower() == "websocket":
                if self.provider == "codex" and request.path == "/v1/responses":
                    return await self.websocket(request)
            if request.method != "POST":
                raise web.HTTPMethodNotAllowed(request.method, ["POST"])
            try:
                body = await request.json()
                head = self.authorize(body)
            except (Denied, ValueError, TypeError, RecursionError):
                raise web.HTTPForbidden(text="request outside session policy") from None
            if self.fixture is not None:
                return await self.fixture.http(self, request, body, head)
            async with self.client.post(
                UPSTREAM[self.provider] + request.path,
                headers=self.headers(request),
                json=body,
                allow_redirects=False,
            ) as remote:
                if 300 <= remote.status < 400:
                    raise web.HTTPBadGateway()
                if not 200 <= remote.status < 300:
                    return web.json_response(
                        {
                            "error": {
                                "type": "upstream_error",
                                "message": f"Provider returned HTTP {remote.status}.",
                            }
                        },
                        status=remote.status,
                    )
                if remote.content_type == "text/event-stream":
                    return await self.relay_events(request, remote, head)
                if remote.content_type != "application/json":
                    raise UpstreamError("unsupported response type")
                raw, obj = await read_json_body(remote.content)
                self.record(obj, head)
                return web.Response(body=raw, status=remote.status, content_type=remote.content_type)
        except (
            aiohttp.ClientError,
            TimeoutError,
            UpstreamError,
            ValueError,
            TypeError,
            KeyError,
            RecursionError,
        ):
            raise web.HTTPBadGateway(text="provider request failed") from None

    async def relay_events(self, request, remote, head):
        downstream = web.StreamResponse(status=remote.status, headers={"Content-Type": "text/event-stream"})
        await downstream.prepare(request)
        signatures = {}
        try:
            async for frame, event in events(remote.content.iter_chunked(64 * 1024)):
                if event is not None:
                    self.record(event, head)
                    if self.provider == "claude":
                        self.record_signature(event, signatures)
                await downstream.write(frame)
        except (aiohttp.ClientError, TimeoutError, UpstreamError, Denied, KeyError, TypeError):
            await downstream.write(
                b'event: error\ndata: {"type":"error","error":{"type":"upstream_error","message":"Provider stream interrupted."}}\n\n'
            )
        await downstream.write_eof()
        return downstream

    def record_signature(self, event, signatures):
        index = event.get("index")
        kind = event.get("type")
        if kind == "content_block_start" and event["content_block"]["type"] == "thinking":
            signatures[index] = bytearray()
        elif (
            kind == "content_block_delta"
            and index in signatures
            and event["delta"]["type"] == "signature_delta"
        ):
            part = event["delta"]["signature"]
            if not isinstance(part, str):
                raise UpstreamError("invalid signature delta")
            value = signatures[index]
            value.extend(part.encode())
            if len(value) > WIRE_LIMIT:
                raise UpstreamError("signature exceeds size limit")
        elif kind == "content_block_stop" and index in signatures:
            value = signatures.pop(index)
            if value:
                self.store.save_seal(self.session, self.provider, value.decode())

    async def websocket(self, request):
        downstream = web.WebSocketResponse(max_msg_size=WIRE_LIMIT)
        await downstream.prepare(request)
        remote = None
        try:
            async for msg in downstream:
                if msg.type != WSMsgType.TEXT:
                    break
                event = msg.json()
                if not isinstance(event, dict) or event.get("type") != "response.create":
                    raise Denied("unsupported WebSocket event")
                head = self.authorize(event)
                if self.fixture is not None:
                    for part in self.fixture.openai(event):
                        self.record(part, head)
                        await downstream.send_json(part)
                    continue
                if remote is None:
                    remote = await self.client.ws_connect(
                        UPSTREAM[self.provider] + "/v1/responses",
                        headers=self.headers(request),
                        max_msg_size=WIRE_LIMIT,
                    )
                await remote.send_json(event)
                while True:
                    answer = await asyncio.wait_for(remote.receive(), 180)
                    if answer.type != WSMsgType.TEXT:
                        raise UpstreamError("upstream closed")
                    try:
                        decoded = answer.json()
                    except (ValueError, RecursionError) as exc:
                        raise UpstreamError("invalid WebSocket JSON") from exc
                    if not isinstance(decoded, dict):
                        raise UpstreamError("invalid WebSocket event")
                    self.record(decoded, head)
                    await downstream.send_str(answer.data)
                    if decoded.get("type") in {
                        "response.completed",
                        "response.failed",
                        "response.incomplete",
                        "error",
                    }:
                        break
        except (aiohttp.ClientError, TimeoutError, UpstreamError):
            await downstream.close(code=1011, message=b"provider unavailable")
        except (Denied, ValueError, TypeError, RecursionError):
            await downstream.close(code=1008, message=b"session policy")
        finally:
            if remote:
                await remote.close()
        return downstream
