import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from axiom.config import ModelSettings, load_settings
from axiom.design import DesignBusy, DesignManager, parse_reply
from axiom.design.prompts import system_prompt
from axiom.llm import Chunk, FakeClient, LLMError
from axiom.plotter import Estimate
from axiom.plotter.models import model_info
from axiom.projects import PageSize, ProjectCreate, ProjectStore, Tool

SCRIPT = "from axiom.draw import *\n\ndef generate(d):\n    d.circle(50, 50, 20)\n"


# --- reply parsing ----------------------------------------------------------------------


def test_parse_reply_with_script() -> None:
    reply = parse_reply(
        "<think>hmm</think>A circle.\n\nSummary: one circle\n\n```python\n" + SCRIPT + "```\n"
    )
    assert reply.script == SCRIPT
    assert reply.summary == "one circle"
    assert reply.text == "A circle."


def test_parse_reply_markdown_summary_and_untagged_fence() -> None:
    reply = parse_reply("**Summary:** two circles\n```\n" + SCRIPT + "```")
    assert reply.summary == "two circles"
    assert reply.script == SCRIPT
    assert reply.text == ""


def test_parse_reply_question_has_no_script() -> None:
    reply = parse_reply("Which colour, The Artist?\n```text\nnot code\n```")
    assert reply.script is None
    assert reply.summary == ""
    assert "Which colour" in reply.text and "not code" in reply.text


def test_parse_reply_takes_the_last_generator_and_survives_a_missing_fence_end() -> None:
    reply = parse_reply("```python\ndef generate(d): pass\n```\nBetter:\n```python\n" + SCRIPT)
    assert reply.script == SCRIPT


# --- system prompt ----------------------------------------------------------------------


def test_system_prompt_has_persona_constraints_contract_and_project(tmp_path: Path) -> None:
    settings = load_settings(tmp_path)
    store = ProjectStore(tmp_path / "projects")
    project = store.create(
        ProjectCreate(
            title="Waves",
            size=PageSize(width_mm=210, height_mm=297),
            tools=[Tool(layer=1, name="Micron", width_mm=0.3), Tool(layer=2, color="#ff0000")],
            notes="Blue paper.",
        )
    )
    prompt = system_prompt(project, settings.persona, settings.design, model_info(9))
    for needle in [
        "You are The Robot (pronouns it/its)",
        "The Artist (pronouns he/him)",
        "NextDraw",
        "cannot fill",
        "generate(d)",
        "Allowed imports: axiom.draw, bisect",
        "hatch(polygon, spacing",
        "210 × 297 mm",
        "layer 1: pen (Micron), 0.3 mm wide",
        "layer 2: pen, 0.5 mm wide, colour #ff0000",
        "Blue paper.",
        "Summary:",
        "choose the most plausible reading quickly",
        "Keep everything the current iteration draws exactly as it is",
        "random.Random(7)",
    ]:
        assert needle in prompt


# --- design loop ------------------------------------------------------------------------


class Scripted:
    """LLM client that answers with prepared replies, in order."""

    name = "scripted"

    def __init__(self, *replies: str | Exception, gate: threading.Event | None = None) -> None:
        self.replies = list(replies)
        self.requests: list[list[dict]] = []
        self.gate = gate

    def models(self) -> list[str]:
        return ["scripted-model"]

    def chat(self, messages, model, settings: ModelSettings, cancel=None) -> Iterator[Chunk]:
        self.requests.append(messages)
        if self.gate is not None:
            self.gate.wait(5)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        yield Chunk(reasoning="thinking")
        yield Chunk(content=reply)


@pytest.fixture
def env(tmp_path: Path):
    settings = load_settings(tmp_path)
    store = ProjectStore(settings.projects_dir)
    store.create(ProjectCreate(title="Demo", size=PageSize(width_mm=100, height_mm=100)))
    return settings, store


def manager(env, client, estimate=None) -> DesignManager:
    settings, store = env
    return DesignManager(
        store,
        lambda: settings,
        estimate=estimate or (lambda svg: Estimate(10, 100, 120, 2)),
        client_factory=lambda s: client,
    )


def good(summary: str = "a circle") -> str:
    return f"Here it is.\nSummary: {summary}\n```python\n{SCRIPT}```"


BROKEN = "Oops.\nSummary: broken\n```python\ndef generate(d):\n    d.circle(1, 1, radius)\n```"


def run_turn(m: DesignManager, text: str, parent="latest"):
    job = m.start("demo", text, parent)
    assert m.wait("demo", 30)
    return job


def test_turn_creates_an_iteration(env) -> None:
    _, store = env
    client = Scripted(good())
    job = run_turn(manager(env, client), "draw a circle")
    assert job.state == "done", job.error
    assert job.iterations == [1]
    iteration = store.iteration("demo", 1)
    assert iteration.status == "ok"
    assert iteration.parent is None
    assert iteration.summary == "a circle"
    assert iteration.model == "scripted-model"
    assert iteration.check and iteration.check["ok"]
    assert iteration.estimate == {"time_s": 10, "total_mm": 120, "pendown_mm": 100, "pen_lifts": 2}
    assert iteration.stats and iteration.stats["paths"] == 1
    assert store.iteration_file("demo", 1, "generator").read_text() == SCRIPT
    assert iteration.has_reasoning
    assert store.iteration_file("demo", 1, "reasoning").read_text() == "thinking"
    messages = store.conversation("demo")
    assert [(m.role, m.iteration) for m in messages] == [("artist", None), ("robot", 1)]
    assert messages[1].text == "Here it is."
    assert messages[1].model == "scripted-model"
    assert iteration.message == messages[0].id
    # the request reached the LLM after the system prompt
    sent = client.requests[0]
    assert sent[0]["role"] == "system" and "generate(d)" in sent[0]["content"]
    assert sent[-1]["content"].endswith("Request: The Artist: draw a circle")


def test_next_turn_builds_on_the_latest_iteration_with_its_script(env) -> None:
    _, store = env
    client = Scripted(good(), good("bigger"))
    m = manager(env, client)
    run_turn(m, "draw a circle")
    run_turn(m, "make it bigger")
    assert store.iteration("demo", 2).parent == 1
    last = client.requests[1]
    assert "Iteration #1 (a circle)" in last[-1]["content"]
    assert SCRIPT.strip() in last[-1]["content"]
    # history: the first turn's messages
    assert [x["role"] for x in last[1:-1]] == ["user", "assistant"]
    assert last[2]["content"].startswith("[iteration #1]")
    assert store.conversation("demo")[2].iteration == 1  # the artist's message refers to #1


def test_fresh_start_and_explicit_parent(env) -> None:
    _, store = env
    m = manager(env, Scripted(good(), good(), good(), good()))
    run_turn(m, "one")
    run_turn(m, "two")
    run_turn(m, "from scratch", parent=None)
    run_turn(m, "back to one", parent=1)
    assert [i.parent for i in store.iterations("demo")] == [None, 1, None, 1]


def test_question_makes_no_iteration(env) -> None:
    _, store = env
    job = run_turn(manager(env, Scripted("Which shape, The Artist?")), "draw something")
    assert job.state == "done"
    assert job.iterations == []
    assert store.iterations("demo") == []
    assert store.conversation("demo")[-1].text == "Which shape, The Artist?"


def test_failed_script_is_repaired_automatically(env) -> None:
    _, store = env
    client = Scripted(BROKEN, good("fixed"))
    job = run_turn(manager(env, client), "draw")
    assert job.state == "done"
    assert job.iterations == [1, 2]
    first, second = store.iterations("demo")
    assert first.status == "error" and "radius" in (first.error or "")
    assert second.status == "ok" and second.parent == 1
    # each attempt keeps its own reasoning
    assert first.has_reasoning and second.has_reasoning
    repair = client.requests[1]
    assert repair[-2]["role"] == "assistant" and "radius" in repair[-2]["content"]
    assert "failed" in repair[-1]["content"] and "NameError" in repair[-1]["content"]


def test_repairs_stop_and_the_robot_asks(env) -> None:
    settings, store = env
    job = run_turn(manager(env, Scripted(BROKEN, BROKEN, BROKEN)), "draw")
    assert settings.design.max_repairs == 2
    assert job.state == "done"
    assert job.iterations == [1, 2, 3]
    assert [i.status for i in store.iterations("demo")] == ["error"] * 3
    assert [i.parent for i in store.iterations("demo")] == [None, 1, 2]
    last = store.conversation("demo")[-1]
    assert last.role == "robot"
    assert (
        "#3 still fails after 3 attempts: NameError: name 'radius' is not defined. How" in last.text
    )
    assert "The Artist?" in last.text
    assert job.error and "radius" in job.error
    # the next turn builds on the last good iteration (none), not on a failed one
    m = manager(env, Scripted(good()))
    run_turn(m, "try again")
    assert store.iteration("demo", 4).parent is None


def test_svg_check_failure_counts_as_failure(env) -> None:
    _, store = env
    empty = "Nothing.\nSummary: empty\n```python\ndef generate(d):\n    pass\n```"
    job = run_turn(manager(env, Scripted(empty, good())), "draw")
    assert job.iterations == [1, 2]
    first = store.iteration("demo", 1)
    assert first.status == "error" and first.has_svg
    assert "plotter check" in (first.error or "")


def test_llm_error_is_recorded(env) -> None:
    _, store = env
    job = run_turn(manager(env, Scripted(LLMError("cannot reach the LLM server"))), "draw")
    assert job.state == "failed"
    assert "cannot reach" in (job.error or "")
    assert [m.role for m in store.conversation("demo")] == ["artist", "system"]


def test_one_turn_at_a_time_and_cancel(env) -> None:
    _, store = env
    gate = threading.Event()
    m = manager(env, Scripted(good(), gate=gate))
    m.start("demo", "first")
    with pytest.raises(DesignBusy):
        m.start("demo", "second")
    m.cancel("demo")
    gate.set()
    assert m.wait("demo", 10)
    job = m.job("demo")
    assert job is not None and job.state == "cancelled"
    assert store.conversation("demo")[-1].text == "Stopped by The Artist."


def test_layers_without_a_tool_are_reported(env) -> None:
    _, store = env
    two = "Two.\nSummary: two\n```python\ndef generate(d):\n    d.layer(2).line(1, 1, 9, 9)\n```"
    run_turn(manager(env, Scripted(two)), "draw")
    check = store.iteration("demo", 1).check
    assert check and check["ok"]
    assert check["warnings"] == [
        "layer 2 has no tool in the project (it is drawn in black, 0.5 mm)"
    ]


def test_fake_client_demo_flow(env) -> None:
    _, store = env
    m = manager(env, FakeClient(delay_s=0))
    run_turn(m, "a rose please")
    assert store.iteration("demo", 1).summary == "a rose curve with 7 petals"
    job = run_turn(m, "now break it with a spiral")
    assert job.iterations == [2, 3]
    assert store.iteration("demo", 2).status == "error"
    assert store.iteration("demo", 3).status == "ok"
    job = run_turn(m, "what next?")
    assert job.iterations == []
