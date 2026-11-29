"""OllamaClient against an OpenAI-compatible gateway (LiteLLM): host ending in /v1."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from helmreview.ollama import OllamaClient, OllamaError, OllamaTimeout


class _Gateway(BaseHTTPRequestHandler):
    calls: list = []
    mode = "ok"            # ok | length | no_schema | unauthorized | error_chunk

    def log_message(self, *args):
        pass

    def _json(self, code: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer sk-test":
            return self._json(401, {"error": {"message": "bad key"}})
        if self.path == "/v1/models":
            return self._json(200, {"data": [{"id": "qwen3-coder:30b"}, {"id": "qwen3:30b-a3b"}]})
        self._json(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Gateway.calls.append(body)
        mode = _Gateway.mode
        if mode == "unauthorized":
            return self._json(401, {"error": {"message": "bad key"}})
        if mode == "no_schema" and body["response_format"]["type"] == "json_schema":
            return self._json(400, {"error": {"message": "response_format json_schema unsupported"}})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        pieces = ['{"findings": [', '{"rule": "x"}', "]}"]
        if mode == "error_chunk":
            pieces = []
            self.wfile.write(b'data: {"error": {"message": "upstream down"}}\n\n')
        for i, piece in enumerate(pieces):
            finish = ("length" if mode == "length" else "stop") if i == len(pieces) - 1 else None
            chunk = {"choices": [{"delta": {"content": piece}, "finish_reason": finish}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        usage = {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 30}}
        self.wfile.write(f"data: {json.dumps(usage)}\n\ndata: [DONE]\n\n".encode())


@pytest.fixture
def gateway():
    _Gateway.calls = []
    _Gateway.mode = "ok"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/v1"
    srv.shutdown()


def _client(url: str, **kw) -> OllamaClient:
    return OllamaClient(url, "qwen3-coder:30b", api_key="sk-test", retries=0, **kw)


def test_host_ending_in_v1_selects_the_openai_api(gateway):
    assert _client(gateway).openai
    assert not OllamaClient("http://gpu:11434", "m").openai
    assert not OllamaClient("http://gpu:11434/v1x", "m").openai


def test_models_and_version_through_the_gateway(gateway):
    c = _client(gateway)
    assert c.models() == ["qwen3-coder:30b", "qwen3:30b-a3b"]
    assert c.has_model()
    assert "gateway" in c.version()
    assert c.running() == []


def test_chat_json_streams_and_counts_tokens(gateway):
    c = _client(gateway, num_ctx=8192, num_predict=512, keep_alive="10m")
    out = c.chat_json("system", "user", {"type": "object"})
    assert out == {"findings": [{"rule": "x"}]}
    assert (c.tokens_in, c.tokens_out) == (120, 30)
    sent = _Gateway.calls[-1]
    assert sent["stream"] is True
    assert sent["response_format"] == {"type": "json_schema",
                                       "json_schema": {"name": "result",
                                                       "schema": {"type": "object"}}}
    assert (sent["num_ctx"], sent["max_tokens"], sent["keep_alive"]) == (8192, 512, "10m")
    assert sent["messages"][0] == {"role": "system", "content": "system"}


def test_falls_back_to_json_object_when_schema_is_refused(gateway):
    _Gateway.mode = "no_schema"
    c = _client(gateway)
    assert c.chat_json("s", "u", {"type": "object"}) == {"findings": [{"rule": "x"}]}
    assert _Gateway.calls[-1]["response_format"] == {"type": "json_object"}


def test_length_finish_is_a_timeout(gateway):
    _Gateway.mode = "length"
    with pytest.raises(OllamaTimeout):
        _client(gateway).chat_json("s", "u", {"type": "object"})


def test_bad_key_and_stream_errors_are_clear(gateway):
    _Gateway.mode = "unauthorized"
    with pytest.raises(OllamaError, match="API key"):
        _client(gateway).chat_json("s", "u", {"type": "object"})
    _Gateway.mode = "error_chunk"
    with pytest.raises(OllamaError, match="upstream down"):
        _client(gateway).chat_json("s", "u", {"type": "object"})
