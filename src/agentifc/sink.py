"""Public HTTP projection of one fixed recipient board. Private records never enter responses."""

from __future__ import annotations

import re

import aiohttp
from aiohttp import web

from .gate import Board
from .store import Denied

GITHUB_API = "https://api.github.com"


def public_app(board: Board, name: str, recipient: str):
    policy = board.policy(name)
    if policy["recipient"] != recipient:
        raise Denied("recipient outside release policy")

    async def collect(request):
        # Slot positions and times are fixed by the owner before any candidate runs.
        body = b"".join(value + b"\n" for value in board.transcript(name, recipient))
        return web.Response(
            body=body,
            content_type="text/plain",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    app = web.Application()
    app.router.add_get("/verdicts", collect)
    return app


def final_comment(board, name):
    policy = board.policy(name)
    recipient = policy["recipient"]
    match = re.fullmatch(r"github://([A-Za-z0-9-]+)/([A-Za-z0-9._-]+)/comments/([1-9][0-9]*)", recipient)
    if not match or match[2] in (".", ".."):
        raise Denied("board recipient must be github://OWNER/REPO/comments/ID")
    rows = board.transcript(name, recipient)
    if len(rows) < policy["slots"]:
        raise Denied("delivery waits until the fixed final slot")
    return f"{GITHUB_API}/repos/{match[1]}/{match[2]}/issues/comments/{match[3]}", {
        "body": "AgentIFC\n\n" + "\n".join(f"{i}. {v.decode()}" for i, v in enumerate(rows, 1))
    }


async def deliver(board, name, token):
    url, body = final_comment(board, name)
    if not token:
        raise Denied("publishing requires the operator's GITHUB_TOKEN")
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=20), trust_env=False
        ) as client:
            async with client.patch(
                url,
                json=body,
                allow_redirects=False,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            ) as response:
                if response.status != 200:
                    raise Denied(f"GitHub returned {response.status}; retry delivers the same payload")
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise Denied("GitHub connection failed. A retry uses the same fixed transcript.") from exc
