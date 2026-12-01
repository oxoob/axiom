import json
import threading

import httpx
import pytest

from axiom.config import LLMSettings, ModelSettings
from axiom.llm import (
    FakeClient,
    LLMCancelled,
    LLMError,
    LLMRefused,
    LLMTruncated,
    OpenAIClient,
    ThinkSplitter,
    resolve_model,
)


def sse(*deltas: dict) -> bytes:
    lines = ["data: " + json.dumps({"choices": [{"delta": delta}]}) for delta in deltas] + [
        "data: [DONE]"
    ]
    return ("\n\n".join(lines) + "\n\n").encode()


def client_for(handler, **settings) -> OpenAIClient:
    llm = LLMSettings(base_url="http://llm.test/v1", api_key="k-test", **settings)
    return OpenAIClient(llm, transport=httpx.MockTransport(handler))


def test_think_splitter_across_chunks() -> None:
    splitter = ThinkSplitter()
    chunks = [splitter.feed(t) for t in ["Hi <th", "ink>plan", "ning</thi", "nk> there"]]
    chunks.append(splitter.flush())
    assert "".join(c.content for c in chunks) == "Hi  there"
    assert "".join(c.reasoning for c in chunks) == "planning"


def test_streams_content_and_reasoning() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        seen["url"] = str(request.url)
        body = sse({"reasoning_content": "hmm"}, {"content": "Hello"}, {"content": " world"})
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    client = client_for(handler)
    settings = ModelSettings(temperature=0.3, max_tokens=999, extra={"top_k": 20})
    chunks = list(client.chat([{"role": "user", "content": "hi"}], "m1", settings))
    assert "".join(c.content for c in chunks) == "Hello world"
    assert "".join(c.reasoning for c in chunks) == "hmm"
    assert seen["auth"] == "Bearer k-test"
    assert seen["url"] == "http://llm.test/v1/chat/completions"
    assert seen["body"]["model"] == "m1"
    assert seen["body"]["stream"] is True
    assert seen["body"]["temperature"] == 0.3
    assert seen["body"]["max_tokens"] == 999
    assert seen["body"]["top_k"] == 20


def test_cut_off_answer_is_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        lines = [
            "data: " + json.dumps({"choices": [{"delta": {"reasoning_content": "hmm " * 50}}]}),
            "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "length"}]}),
            "data: [DONE]",
        ]
        return httpx.Response(200, content=("\n\n".join(lines) + "\n\n").encode())

    with pytest.raises(LLMTruncated, match=r"cut off at max_tokens \(500\)") as cut:
        list(client_for(handler).chat([], "m", ModelSettings(max_tokens=500)))
    assert cut.value.reasoning == "hmm " * 50  # what came before the cut is kept
    assert cut.value.content == ""


def test_thinking_budget_is_sent_only_when_set() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=sse({"content": "ok"}))

    client = client_for(handler)
    list(client.chat([], "m", ModelSettings(max_tokens=16_000, thinking_budget=12_000)))
    list(client.chat([], "m", ModelSettings(max_tokens=16_000)))
    assert bodies[0]["thinking_budget"] == 12_000
    assert "thinking_budget" not in bodies[1]


def test_http_errors_are_explained() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid key"}})

    with pytest.raises(LLMRefused, match=r"HTTP 401 \(check the API key\): invalid key"):
        list(client_for(handler).chat([], "m", ModelSettings()))
    with pytest.raises(LLMError, match="401"):
        client_for(handler).models()


def test_unreachable_server() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with pytest.raises(LLMError, match="cannot reach the LLM server"):
        client_for(handler).models()


def test_models_and_resolve() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "b-model"}, {"id": "a-model"}]})

    client = client_for(handler)
    assert client.models() == ["a-model", "b-model"]
    llm = LLMSettings()
    assert resolve_model(client, llm, None) == "a-model"
    assert resolve_model(client, llm.model_copy(update={"model": "b-model"}), None) == "b-model"
    assert resolve_model(client, llm, "x") == "x"


def test_per_model_settings_fall_back_to_the_section() -> None:
    llm = LLMSettings(
        temperature=0.5, max_tokens=4000, models={"big": ModelSettings(max_tokens=30_000)}
    )
    assert llm.for_model("big").max_tokens == 30_000
    assert llm.for_model("big").temperature == 0.5
    assert llm.for_model("other").max_tokens == 4000


def test_fake_client_cancel() -> None:
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(LLMCancelled):
        list(
            FakeClient().chat(
                [{"role": "user", "content": "Request: rose"}], "f", ModelSettings(), cancel
            )
        )


def test_malformed_stream_chunks_are_skipped() -> None:
    lines = [
        'data: {"choices": ["not an object"]}',
        'data: {"choices": [{"delta": "not an object"}]}',
        'data: {"choices": {"0": {}}}',
        "data: [1, 2, 3]",
        "data: " + json.dumps({"choices": [{"delta": {"content": "fine"}}]}),
        "data: [DONE]",
    ]
    body = ("\n\n".join(lines) + "\n\n").encode()
    client = client_for(lambda request: httpx.Response(200, content=body))
    chunks = list(client.chat([{"role": "user", "content": "hi"}], "m", ModelSettings()))
    assert "".join(c.content for c in chunks) == "fine"


def test_clients_release_their_connections() -> None:
    from axiom.llm import close_client

    client = client_for(lambda request: httpx.Response(200, json={"data": []}))
    close_client(client)
    assert client._client.is_closed
    close_client(FakeClient())  # nothing to close: no error
