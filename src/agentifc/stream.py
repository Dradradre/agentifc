"""Bounded SSE framing for provider JSON events. TCP chunk boundaries carry no semantics."""

from __future__ import annotations

import json

WIRE_LIMIT = 12 * 1024 * 1024


class UpstreamError(Exception):
    """A provider response could not be safely relayed."""


def event_data(frame):
    fields = []
    for line in frame.split(b"\n"):
        field, _, value = line.partition(b":")
        if field == b"data":
            fields.append(value.removeprefix(b" "))
    data = b"\n".join(fields)
    if not data or data == b"[DONE]":
        return None
    try:
        obj = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise UpstreamError("invalid event JSON") from exc
    if not isinstance(obj, dict):
        raise UpstreamError("expected a provider event object")
    return obj


async def events(chunks, limit=WIRE_LIMIT):
    pending = bytearray()
    skip_lf = False
    first = True
    for_search = 0
    async for chunk in chunks:
        if skip_lf:
            chunk = chunk.removeprefix(b"\n")
        skip_lf = chunk.endswith(b"\r")
        pending.extend(chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))
        while (end := pending.find(b"\n\n", for_search)) >= 0:
            if end > limit:
                raise UpstreamError("event exceeds size limit")
            frame = bytes(pending[:end])
            del pending[: end + 2]
            if first:
                frame = frame.removeprefix(b"\xef\xbb\xbf")
                first = False
            yield frame + b"\n\n", event_data(frame)
            for_search = 0
        if len(pending) > limit + 1:
            raise UpstreamError("event exceeds size limit")
        for_search = max(0, len(pending) - 1)
    # SSE requires a blank line to dispatch an event. Never register a partial final record.


async def read_json_body(content, limit=WIRE_LIMIT):
    raw = bytearray()
    async for chunk in content.iter_chunked(64 * 1024):
        if len(raw) + len(chunk) > limit:
            raise UpstreamError("response exceeds size limit")
        raw.extend(chunk)
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise UpstreamError("invalid response JSON") from exc
    if not isinstance(obj, dict):
        raise UpstreamError("expected a response object")
    return bytes(raw), obj
