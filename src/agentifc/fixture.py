"""Local scripted model transport for repeatable CLI compatibility tests; no model inference."""

import json
import uuid

from aiohttp import web


class Fixture:
    def __init__(self, command=None):
        self.command = command
        self.issued = False
        self.requests = 0

    def openai(self, body):
        self.requests += 1
        rid = "resp_" + uuid.uuid4().hex
        mid = "msg_" + uuid.uuid4().hex
        resp = {
            "id": rid,
            "object": "response",
            "created_at": 1,
            "status": "in_progress",
            "model": body.get("model", "fixture"),
            "output": [],
            "error": None,
        }
        events = [{"type": "response.created", "response": dict(resp)}]
        if self.command and not self.issued:
            self.issued = True
            names = {t.get("name") for t in body.get("tools", [])}
            name = "exec_command" if "exec_command" in names else "shell_command"
            args = {"cmd" if name == "exec_command" else "command": self.command}
            item = {
                "type": "function_call",
                "id": "fc_" + uuid.uuid4().hex,
                "call_id": "call_" + uuid.uuid4().hex,
                "name": name,
                "arguments": json.dumps(args),
                "status": "completed",
            }
        else:
            item = {
                "type": "message",
                "id": mid,
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "fixture-ok", "annotations": []}],
            }
        events.extend(
            [
                {"type": "response.output_item.added", "output_index": 0, "item": item},
                {"type": "response.output_item.done", "output_index": 0, "item": item},
            ]
        )
        resp.update(
            status="completed",
            output=[item],
            usage={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        )
        events.append({"type": "response.completed", "response": resp})
        for number, event in enumerate(events):
            yield {**event, "sequence_number": number}

    def anthropic(self, body):
        self.requests += 1
        if self.command and not self.issued:
            self.issued = True
            content = {
                "type": "tool_use",
                "id": "toolu_fixture",
                "name": "Bash",
                "input": {"command": self.command},
            }
            stop = "tool_use"
        else:
            content = {"type": "text", "text": "fixture-ok"}
            stop = "end_turn"
        message = {
            "type": "message",
            "id": "msg_" + uuid.uuid4().hex,
            "role": "assistant",
            "model": body["model"],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 0},
            "content": [],
        }
        start = dict(content)
        if content["type"] == "text":
            start["text"] = ""
            delta = {"type": "text_delta", "text": content["text"]}
        else:
            start["input"] = {}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(content["input"])}
        events = [
            {"type": "message_start", "message": message},
            {"type": "content_block_start", "index": 0, "content_block": start},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop, "stop_sequence": None},
                "usage": {"output_tokens": 1},
            },
            {"type": "message_stop"},
        ]
        return events, {**message, "content": [content], "stop_reason": stop}

    async def http(self, gateway, request, body, head):
        if request.path.endswith("count_tokens"):
            return web.json_response({"input_tokens": 2})
        if gateway.provider == "claude":
            events, final = self.anthropic(body)
        else:
            events = list(self.openai(body))
            final = events[-1]["response"]
        for event in events:
            gateway.record(event, head)
        if not body.get("stream"):
            return web.json_response(final)
        wire = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        return web.Response(text=wire, content_type="text/event-stream")
