"""LLM access: one OpenAI-compatible chat client (oMLX, Ollama, LM Studio, cloud APIs) and a
fake client with canned answers for tests and demos.

Replies are streamed. Reasoning ("thinking") output is kept apart from the answer: servers
send it as ``reasoning_content``/``reasoning`` deltas or inline as ``<think>...</think>``.
"""

from __future__ import annotations

import json
import random
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from axiom.config import LLMSettings, ModelSettings

FAKE_MODEL = "fake-robot"


class LLMError(Exception):
    pass


class LLMCancelled(LLMError):
    pass


@dataclass
class Chunk:
    content: str = ""
    reasoning: str = ""
    finish_reason: str | None = None


class LLMRefused(LLMError):
    """The server refused the request (HTTP 4xx), e.g. a field it doesn't know."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class LLMTruncated(LLMError):
    """The answer hit the max_tokens limit (often: all of it went to reasoning). Carries what
    was received before the cut, so the caller can keep it."""

    def __init__(self, message: str, reasoning: str = "", content: str = "") -> None:
        super().__init__(message)
        self.reasoning = reasoning
        self.content = content


ChatMessage = dict[str, str]  # {"role": "system" | "user" | "assistant", "content": "..."}


class LLMClient(Protocol):
    name: str

    def models(self) -> list[str]: ...

    def chat(
        self,
        messages: list[ChatMessage],
        model: str,
        settings: ModelSettings,
        cancel: threading.Event | None = None,
    ) -> Iterator[Chunk]: ...


def close_client(client: LLMClient) -> None:
    """Release the client's connections (clients without a `close` hold none)."""
    close = getattr(client, "close", None)
    if callable(close):
        close()


def create_client(settings: LLMSettings) -> LLMClient:
    if settings.backend == "fake":
        return FakeClient()
    return OpenAIClient(settings)


def resolve_model(client: LLMClient, settings: LLMSettings, requested: str | None) -> str:
    """The model to use: the requested one, else the configured default, else the first one."""
    if requested:
        return requested
    if settings.model:
        return settings.model
    models = client.models()
    if not models:
        raise LLMError("the LLM server lists no models; set llm.model in the configuration")
    return models[0]


# --- <think> splitting ------------------------------------------------------------------


class ThinkSplitter:
    """Routes text inside <think>...</think> to reasoning, across chunk boundaries."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.inside = False
        self.buffer = ""

    def feed(self, text: str) -> Chunk:
        self.buffer += text
        out = Chunk()
        while self.buffer:
            tag = self.CLOSE if self.inside else self.OPEN
            index = self.buffer.find(tag)
            if index >= 0:
                self._emit(out, self.buffer[:index])
                self.buffer = self.buffer[index + len(tag) :]
                self.inside = not self.inside
                continue
            # Keep a possible partial tag at the end for the next chunk.
            keep = next((n for n in range(len(tag) - 1, 0, -1) if self.buffer.endswith(tag[:n])), 0)
            self._emit(out, self.buffer[: len(self.buffer) - keep])
            self.buffer = self.buffer[len(self.buffer) - keep :]
            break
        return out

    def flush(self) -> Chunk:
        out = Chunk()
        self._emit(out, self.buffer)
        self.buffer = ""
        return out

    def _emit(self, out: Chunk, text: str) -> None:
        if self.inside:
            out.reasoning += text
        else:
            out.content += text


# --- OpenAI-compatible client -----------------------------------------------------------


class OpenAIClient:
    name = "openai"

    def __init__(self, settings: LLMSettings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        headers = {"Accept": "application/json"}
        if settings.api_key:
            headers["Authorization"] = f"Bearer {settings.api_key}"
        self._client = httpx.Client(
            base_url=settings.base_url.rstrip("/") + "/",
            headers=headers,
            timeout=httpx.Timeout(settings.timeout_s, connect=10),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def models(self) -> list[str]:
        data = self._request_json("GET", "models", timeout=15)
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise LLMError("unexpected answer from the LLM server's /models")
        return sorted(str(item["id"]) for item in items if isinstance(item, dict) and "id" in item)

    def chat(
        self,
        messages: list[ChatMessage],
        model: str,
        settings: ModelSettings,
        cancel: threading.Event | None = None,
    ) -> Iterator[Chunk]:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "max_tokens": settings.max_tokens,
            # oMLX: stop thinking after this many tokens and write the answer. Only sent when
            # set: servers that don't know the field may refuse the request.
            **(
                {"thinking_budget": settings.thinking_budget}
                if settings.thinking_budget is not None
                else {}
            ),
            **settings.extra,
        }
        if settings.temperature is not None:
            body["temperature"] = settings.temperature
        splitter = ThinkSplitter()
        received = Chunk()  # everything so far, for LLMTruncated
        try:
            with self._client.stream("POST", "chat/completions", json=body) as response:
                if response.status_code >= 400:
                    response.read()
                    raise _http_failure(response)
                for line in response.iter_lines():
                    if cancel is not None and cancel.is_set():
                        raise LLMCancelled("cancelled")
                    chunk = self._parse_line(line, splitter)
                    if chunk is None:
                        break
                    received.content += chunk.content
                    received.reasoning += chunk.reasoning
                    if chunk.finish_reason == "length":
                        rest = splitter.flush()
                        raise LLMTruncated(
                            f"the answer was cut off at max_tokens ({settings.max_tokens}): raise "
                            "Max tokens for this model in the configuration, or set a thinking "
                            "budget",
                            reasoning=received.reasoning + rest.reasoning,
                            content=received.content + rest.content,
                        )
                    if chunk.content or chunk.reasoning:
                        yield chunk
        except httpx.TimeoutException as exc:
            raise LLMError(f"the LLM server did not answer in time ({exc})") from exc
        except httpx.HTTPError as exc:
            raise LLMError(self._unreachable(exc)) from exc
        rest = splitter.flush()
        if rest.content or rest.reasoning:
            yield rest

    def _unreachable(self, exc: Exception) -> str:
        return f"cannot reach the LLM server at {self.settings.base_url}: {exc}"

    @staticmethod
    def _parse_line(line: str, splitter: ThinkSplitter) -> Chunk | None:
        """One SSE line; None at the end of the stream."""
        if not line.startswith("data:"):
            return Chunk()
        payload = line[5:].strip()
        if payload == "[DONE]":
            return None
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            return Chunk()
        if isinstance(data, dict) and data.get("error"):
            error = data["error"]
            message = error.get("message") if isinstance(error, dict) else error
            raise LLMError(f"LLM server error: {message}")
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return Chunk()  # not a chat chunk (or a malformed one): skipped
        delta = choices[0].get("delta")
        if not isinstance(delta, dict):
            delta = {}
        out = splitter.feed(delta.get("content") or "")
        out.reasoning += delta.get("reasoning_content") or delta.get("reasoning") or ""
        out.finish_reason = choices[0].get("finish_reason")
        return out

    def _request_json(self, method: str, path: str, timeout: float) -> Any:
        try:
            response = self._client.request(method, path, timeout=timeout)
        except httpx.HTTPError as exc:
            raise LLMError(self._unreachable(exc)) from exc
        if response.status_code >= 400:
            raise LLMError(_http_error(response))
        try:
            return response.json()
        except ValueError as exc:
            raise LLMError("the LLM server did not answer with JSON") from exc


def _http_failure(response: httpx.Response) -> LLMError:
    """The error for an HTTP error answer: LLMRefused for 4xx, LLMError otherwise."""
    if 400 <= response.status_code < 500:
        return LLMRefused(_http_error(response), response.status_code)
    return LLMError(_http_error(response))


def _http_error(response: httpx.Response) -> str:
    detail = response.text[:500]
    try:
        data = response.json()
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict) and error.get("message"):
            detail = str(error["message"])
        elif isinstance(data, dict) and data.get("detail"):
            detail = str(data["detail"])
    except ValueError:
        pass
    hint = " (check the API key)" if response.status_code in (401, 403) else ""
    return f"LLM server answered HTTP {response.status_code}{hint}: {detail}"


# --- fake client ------------------------------------------------------------------------

_FAKE_SHAPES: dict[str, tuple[str, str]] = {
    "rose": (
        "a rose curve with 7 petals",
        """\
import math
from axiom.draw import *

PETALS = 7


def generate(d):
    cx, cy = d.center
    r = min(d.width, d.height) * 0.4
    d.layer(1).curve(
        lambda t: (cx + r * math.cos(PETALS * t) * math.cos(t),
                   cy + r * math.cos(PETALS * t) * math.sin(t)),
        0, math.pi, steps=3000,
    )
""",
    ),
    "spiral": (
        "an Archimedean spiral",
        """\
import math
from axiom.draw import *

TURNS = 24


def generate(d):
    cx, cy = d.center
    r_max = min(d.width, d.height) * 0.42
    d.layer(1).curve(
        lambda t: (cx + r_max * t * math.cos(TURNS * 2 * math.pi * t),
                   cy + r_max * t * math.sin(TURNS * 2 * math.pi * t)),
        0, 1, steps=8000,
    )
""",
    ),
    "lissajous": (
        "a 3:4 Lissajous figure",
        """\
import math
from axiom.draw import *


def generate(d):
    cx, cy = d.center
    ax, ay = d.width * 0.4, d.height * 0.4
    d.layer(1).curve(
        lambda t: (cx + ax * math.sin(3 * t + math.pi / 2), cy + ay * math.sin(4 * t)),
        0, 2 * math.pi, steps=4000,
    )
""",
    ),
    "hexagon": (
        "nested rotating hexagons with a hatched centre",
        """\
from axiom.draw import *

RINGS = 30


def generate(d):
    cx, cy = d.center
    size = min(d.width, d.height) * 0.45
    for i in range(RINGS):
        r = size * (1 - i / RINGS)
        d.layer(1).polygon(regular_polygon(cx, cy, r, 6, rotation_deg=90 + i * 3))
    d.layer(2).hatch(regular_polygon(cx, cy, size * 0.2, 6), spacing=1.5, angle_deg=45)
""",
    ),
    "circles": (
        "concentric circles",
        """\
from axiom.draw import *

RINGS = 40


def generate(d):
    cx, cy = d.center
    r_max = min(d.width, d.height) * 0.45
    for i in range(1, RINGS + 1):
        d.layer(1).circle(cx, cy, r_max * i / RINGS)
""",
    ),
}

_BROKEN = """\
import math
from axiom.draw import *


def generate(d):
    cx, cy = d.center
    d.layer(1).circle(cx, cy, radius)  # radius is not defined
"""


class FakeClient:
    """Canned replies: picks a shape from keywords; "break" first answers with a broken
    script (to show the automatic repair), "fail" keeps failing; "truncate" first runs out of
    max tokens while thinking (to show the rescue); a "?" asks a question."""

    name = "fake"

    def __init__(self, delay_s: float = 0.01) -> None:
        self.delay_s = delay_s

    def models(self) -> list[str]:
        return [FAKE_MODEL]

    def chat(
        self,
        messages: list[ChatMessage],
        model: str,
        settings: ModelSettings,
        cancel: threading.Event | None = None,
    ) -> Iterator[Chunk]:
        last = messages[-1]["content"]
        if "truncate" in last.rsplit("Request:", 1)[-1].lower().split():
            for step in ("Choosing a shape from the request.", " Weighing every option again…"):
                if self.delay_s:
                    time.sleep(self.delay_s * 20)
                yield Chunk(reasoning=step)
            raise LLMTruncated(
                f"the answer was cut off at max_tokens ({settings.max_tokens})",
                reasoning="Choosing a shape from the request. Weighing every option again…",
            )
        text = self._reply(messages)
        yield Chunk(reasoning="Choosing a shape from the request.")
        for piece in re.findall(r"\s*\S+", text):
            if cancel is not None and cancel.is_set():
                raise LLMCancelled("cancelled")
            if self.delay_s:
                time.sleep(self.delay_s * random.random())
            yield Chunk(content=piece)

    def _reply(self, messages: list[ChatMessage]) -> str:
        last = messages[-1]["content"]
        request = last.rsplit("Request:", 1)[-1].lower()
        repairing = "failed" in last.lower() and "fix" in last.lower()
        finishing = "cut off at the length limit" in last.lower()
        first_request = (
            next((m["content"] for m in reversed(messages) if "Request:" in m["content"]), last)
            .rsplit("Request:", 1)[-1]
            .lower()
        )
        if finishing:
            request = first_request
        elif repairing:
            if "fail" in first_request.split():
                return f"Still broken.\n\nSummary: broken again\n\n```python\n{_BROKEN}```"
            request = first_request
        elif request.strip().endswith("?"):
            return "Which shape: rose, spiral, lissajous, hexagon or circles?"
        elif "break" in request.split() or "fail" in request.split():
            return f"Trying something.\n\nSummary: a circle\n\n```python\n{_BROKEN}```"
        key = next((k for k in _FAKE_SHAPES if k in request), "circles")
        summary, code = _FAKE_SHAPES[key]
        note = "Fixed the generator. " if repairing else ""
        prompt = f"Draw {summary}, centred on the page with a 15 mm margin, on layer 1."
        return (
            f"{note}Drew {summary}.\n\nSummary: {summary}\nPrompt: {prompt}\n\n```python\n{code}```"
        )
