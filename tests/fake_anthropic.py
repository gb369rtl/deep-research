"""A local stand-in for api.anthropic.com: the visitor-key path tested with no key, no network and no cost.

    python tests/fake_anthropic.py --port 9100 [--delay 0.3]

It answers the two endpoints deep-research uses, `GET /v1/models` and
`POST /v1/messages` (also `?beta=true`), in Anthropic's wire format, with token
counts in `usage` so the cost meter and the spend cap work as with the real API.
The answers come from scripted roles: the demo's searcher and checker, which
work on any pages, and a supervisor and writer that follow the question and the
findings (the writer also plants one false sentence for the check to catch).

The key (in `x-api-key`, or `Authorization: Bearer`, which the current SDK sends) chooses what happens:

    sk-ant-test-invalid...      401 authentication_error, whose message repeats the key
                                (so a test can show the key is never written anywhere)
    sk-ant-test-nocredit...     the model list works; every message is 400 "Your credit balance is too low..."
    sk-ant-test-revoked...      the model list works; every message is 401, whose message repeats the key
    sk-ant-test-ratelimited...  429 rate_limit_error
    sk-ant-test-overloaded...   529 overloaded_error
    anything else               works

Every request's path and key are recorded in `FakeAnthropic.requests`.
"""

from __future__ import annotations

import argparse
import itertools
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from deep_research import demo
from deep_research.agents import checker, searcher, supervisor, writer
from deep_research.llm import ToolResultsMessage, Turn, UserMessage
from deep_research.llm.datatypes import AssistantMessage, ToolCall, ToolResult
from deep_research.llm.scripted import Request

MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]
CREDIT = "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or purchase credits."
CONTESTED = ("effect", "harm", "evidence", "should", "better", "worse", "cause", "affect")


def scope_or_plan(req: Request) -> Turn:
    question = req.messages[0].text
    if req.system == supervisor.SCOPE_SYSTEM:
        contested = any(w in question.lower() for w in CONTESTED)
        return Turn(text=json.dumps({
            "restated": question, "tier": "simple", "clarifying_question": "", "contested": contested,
            "against": f"What is the strongest evidence against the likely answer to: {question}",
        }))
    if req.system.startswith("You split a research question"):
        subject = question.rstrip("?.")
        return Turn(text=json.dumps({"sub_questions": [
            f"What do the listed pages say about this: {subject}?",
            "Which figures and dates do the pages give?",
            "Where do the pages disagree, or qualify their claims?",
        ]}))
    return Turn(text=json.dumps({"sub_questions": []}))  # the gap check: nothing to follow up


FINDING = r"^- (.+) \(passages ([\d, ]+)\)$"


def write(req: Request) -> Turn:
    text = req.messages[0].text
    if req.system.startswith("Some sentences of a research report failed"):
        repairs = [{"index": int(i), "action": "drop", "text": "", "claim": "", "passage_ids": []} for i in re.findall(r"^(\d+)\. ", text, re.M)]
        return Turn(text=json.dumps({"repairs": repairs}))
    main, _, opposing = text.partition("Findings from the search for evidence against:")
    opposing = opposing.split("\n\nThe passages:", 1)[0]
    facts = [{"text": c, "kind": "fact", "claim": c, "passage_ids": [int(p) for p in ids.split(",")]} for c, ids in re.findall(FINDING, main, re.M)]
    against = [{"text": c, "kind": "fact", "claim": c, "passage_ids": [int(p) for p in ids.split(",")]} for c, ids in re.findall(FINDING, opposing, re.M)]
    planted = "The pages agree that nothing has changed since 1900."
    if facts:
        facts.append({"text": planted, "kind": "fact", "claim": planted, "passage_ids": facts[0]["passage_ids"]})
    sections = [{"heading": "What the listed pages say", "sentences": [{"text": "The pages bear on the question as follows.", "kind": "framing", "claim": "", "passage_ids": []}, *facts]}]
    return Turn(text=json.dumps({"title": "What the listed pages say", "sections": sections, "disagreements": [], "not_found": [], "against": against}))


def role_of(system: str) -> str:
    if system == supervisor.SCOPE_SYSTEM or system.startswith(("You split a research question", "You check whether the research so far")):
        return "supervisor"
    if system.startswith(searcher.SYSTEM[:40]):
        return "searcher"
    if system.startswith((writer.SYSTEM[:40], checker.REPAIR_SYSTEM[:40])):
        return "writer"
    if system.startswith(checker.SYSTEM[:40]):
        return "checker"
    raise ValueError(f"unknown system prompt: {system[:60]!r}")


TURNS = {"supervisor": scope_or_plan, "searcher": demo.searcher_turn, "writer": write, "checker": demo.checker_turn}


def from_wire(body: dict[str, Any]) -> Request:
    system = body.get("system") or ""
    if isinstance(system, list):
        system = "".join(block.get("text", "") for block in system)
    messages: list[Any] = []
    for m in body.get("messages", []):
        content = m["content"]
        if m["role"] == "user" and isinstance(content, str):
            messages.append(UserMessage(content))
        elif m["role"] == "user":
            results = tuple(
                ToolResult(b["tool_use_id"], "", b["content"] if isinstance(b["content"], str) else "".join(x.get("text", "") for x in b["content"]), bool(b.get("is_error")))
                for b in content if b.get("type") == "tool_result"
            )
            if results:
                messages.append(ToolResultsMessage(results))
            else:
                messages.append(UserMessage("".join(b.get("text", "") for b in content if b.get("type") == "text")))
        else:
            blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
            calls = tuple(ToolCall(b["id"], b["name"], b.get("input") or {}) for b in blocks if b.get("type") == "tool_use")
            messages.append(AssistantMessage("".join(b.get("text", "") for b in blocks if b.get("type") == "text"), calls))
    return Request(system, tuple(messages), (), (body.get("output_config") or {}).get("format"), None)


class FakeAnthropic:
    def __init__(self, port: int = 0, *, delay: float = 0.0):
        self.requests: list[dict[str, Any]] = []
        self.delay = delay
        ids = itertools.count(1)
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("request-id", f"req_fake_{next(ids)}")
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _error(self, status: int, kind: str, message: str) -> None:
                self._send(status, {"type": "error", "error": {"type": kind, "message": message}}, {"retry-after": "0", "x-should-retry": "false"})

            def _refused(self, key: str, *, models: bool) -> bool:
                if key.startswith("sk-ant-test-invalid"):
                    self._error(401, "authentication_error", f"invalid x-api-key {key}")
                elif key.startswith("sk-ant-test-nocredit") and not models:
                    self._error(400, "invalid_request_error", CREDIT)
                elif key.startswith("sk-ant-test-revoked") and not models:
                    self._error(401, "authentication_error", f"this key was revoked: {key}")
                elif key.startswith("sk-ant-test-ratelimited"):
                    self._error(429, "rate_limit_error", "Number of request tokens has exceeded your per-minute rate limit")
                elif key.startswith("sk-ant-test-overloaded"):
                    self._error(529, "overloaded_error", "Overloaded")
                else:
                    return False
                return True

            def _key(self) -> str:
                bearer = self.headers.get("authorization", "")
                return self.headers.get("x-api-key") or (bearer[7:] if bearer.lower().startswith("bearer ") else "")

            def do_GET(self):  # noqa: N802
                key = self._key()
                fake.requests.append({"path": self.path, "key": key})
                if not self.path.startswith("/v1/models"):
                    return self._error(404, "not_found_error", "Not found")
                if self._refused(key, models=True):
                    return None
                data = [{"type": "model", "id": m, "display_name": m, "created_at": "2026-11-01T00:00:00Z"} for m in MODELS]
                return self._send(200, {"data": data, "has_more": False, "first_id": MODELS[0], "last_id": MODELS[-1]})

            def do_POST(self):  # noqa: N802
                key = self._key()
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                fake.requests.append({"path": self.path, "key": key, "model": body.get("model")})
                if not self.path.startswith("/v1/messages"):
                    return self._error(404, "not_found_error", "Not found")
                if self._refused(key, models=False):
                    return None
                if fake.delay:
                    time.sleep(fake.delay)
                req = from_wire(body)
                turn = TURNS[role_of(req.system)](req)
                content: list[dict[str, Any]] = [{"type": "text", "text": turn.text}] if turn.text else []
                content += [{"type": "tool_use", "id": f"toolu_{next(ids)}", "name": name, "input": args} for name, args in turn.tool_calls]
                prompt = len(json.dumps(body.get("system"))) + len(json.dumps(body.get("messages"))) + len(json.dumps(body.get("tools") or []))
                out = sum(len(json.dumps(c)) for c in content)
                return self._send(200, {
                    "id": f"msg_fake_{next(ids)}", "type": "message", "role": "assistant", "model": body.get("model"), "content": content,
                    "stop_reason": "tool_use" if turn.tool_calls else "end_turn", "stop_sequence": None,
                    "usage": {"input_tokens": prompt // 4, "output_tokens": max(out // 4, 1), "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
                })

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--delay", type=float, default=0.0, help="seconds to wait before each message, so a run takes a while")
    args = parser.parse_args()
    fake = FakeAnthropic(args.port, delay=args.delay)
    print(f"fake Anthropic API on {fake.url}", flush=True)
    fake.thread.join()


if __name__ == "__main__":
    main()
