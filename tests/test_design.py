import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from axiom.config import ModelSettings, load_settings
from axiom.design import DesignBusy, DesignManager, parse_reply
from axiom.design.loop import CONTINUED, MAX_SCRIPT_CHARS, compare_layers
from axiom.design.prompts import system_prompt
from axiom.llm import Chunk, FakeClient, LLMCancelled, LLMError, LLMRefused, LLMTruncated
from axiom.plotter import Estimate
from axiom.plotter.models import model_info
from axiom.projects import (
    InvalidOperation,
    IterationNotFound,
    PageSize,
    ProjectCreate,
    ProjectStore,
    ProjectUpdate,
    Tool,
)
from axiom.sandbox import run_generator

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


def test_parse_reply_prompt_line_wraps_until_a_blank_line() -> None:
    reply = parse_reply(
        "Read 'offset' as inset.\nSummary: inset squares\n**Prompt:** A 5 by 5 grid of squares,\n"
        "36 mm pitch; inside each, a square 10% smaller.\n\n```python\n" + SCRIPT + "```"
    )
    assert (
        reply.prompt == "A 5 by 5 grid of squares, 36 mm pitch; inside each, a square 10% smaller."
    )
    assert (reply.summary, reply.text) == ("inset squares", "Read 'offset' as inset.")
    before = parse_reply('Prompt: "Two circles."\nSummary: two\n```python\n' + SCRIPT + "```")
    assert (before.prompt, before.summary) == ("Two circles.", "two")
    assert parse_reply("Summary: x\n```python\n" + SCRIPT + "```").prompt == ""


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

    def __init__(
        self,
        *replies: str | Exception,
        gate: threading.Event | None = None,
        on_chat: Callable[[int], None] | None = None,
    ) -> None:
        self.replies = list(replies)
        self.requests: list[list[dict]] = []
        self.settings: list[ModelSettings] = []
        self.gate = gate
        self.on_chat = on_chat  # called with the request's index, before it is answered

    def models(self) -> list[str]:
        return ["scripted-model"]

    def chat(self, messages, model, settings: ModelSettings, cancel=None) -> Iterator[Chunk]:
        self.requests.append(messages)
        self.settings.append(settings)
        if self.on_chat is not None:
            self.on_chat(len(self.requests) - 1)
        if self.gate is not None:
            self.gate.wait(5)
        if cancel is not None and cancel.is_set():
            raise LLMCancelled("cancelled")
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
    return f"Here it is.\nSummary: {summary}\nPrompt: Draw {summary}.\n```python\n{SCRIPT}```"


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
    assert iteration.prompt == "Draw a circle."
    assert iteration.model == "scripted-model"
    assert iteration.check and iteration.check["ok"]
    assert iteration.estimate == {"time_s": 10, "total_mm": 120, "pendown_mm": 100, "pen_lifts": 2}
    assert iteration.stats and iteration.stats["paths"] == 1
    assert store.iteration_file("demo", 1, "generator").read_text() == SCRIPT
    assert iteration.has_reasoning
    assert store.iteration_file("demo", 1, "reasoning").read_text() == "thinking"
    assert iteration.has_preview and iteration.preview_key  # rendered in the loop
    assert store.iteration_file("demo", 1, "preview").read_bytes().startswith(b"\x89PNG")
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
    assert not first.has_preview  # only working iterations get one in the loop
    assert "plotter check" in (first.error or "")


def test_llm_error_is_recorded(env) -> None:
    _, store = env
    job = run_turn(manager(env, Scripted(LLMError("cannot reach the LLM server"))), "draw")
    assert job.state == "failed"
    assert "cannot reach" in (job.error or "")
    assert [m.role for m in store.conversation("demo")] == ["artist", "system"]


def test_cut_off_answer_is_finished_from_its_notes(env) -> None:
    settings, store = env
    settings.llm.thinking_budget = 12_000
    phases: list[str] = []
    m: list[DesignManager] = []

    def note_phase(index: int) -> None:
        job = m[0].job("demo")
        assert job is not None
        phases.append(job.phase)

    client = Scripted(
        LLMTruncated("cut off at max_tokens (16000)", reasoning="long notes"),
        good(),
        on_chat=note_phase,
    )
    m.append(manager(env, client))
    job = run_turn(m[0], "draw a circle")
    assert job.state == "done", job.error
    assert job.iterations == [1] and job.attempt == 1  # finished the attempt, not a repair
    assert job.rescues == 1 and job.snapshot()["rescues"] == 1
    assert phases == ["thinking", "finishing"]
    # the follow-up carries the notes, with a short thinking budget
    assert client.requests[1][:-1] == client.requests[0]
    assert "<notes>\nlong notes\n</notes>" in client.requests[1][-1]["content"]
    assert [s.thinking_budget for s in client.settings] == [12_000, 512]
    # both parts of the reasoning are kept with the iteration
    reasoning = store.iteration_file("demo", 1, "reasoning").read_text()
    assert reasoning == "long notes" + CONTINUED + "thinking"
    conversation = store.conversation("demo")
    assert [x.role for x in conversation] == ["artist", "system", "robot"]
    assert "cut off at max tokens (16,000) while thinking" in conversation[1].text


def test_finishing_sends_a_short_budget_even_without_one(env) -> None:
    client = Scripted(LLMTruncated("cut off", reasoning="notes"), good())
    job = run_turn(manager(env, client), "draw")
    assert job.state == "done", job.error
    assert [s.thinking_budget for s in client.settings] == [None, 512]


def test_finishing_retries_without_the_budget_when_the_server_refuses_it(env) -> None:
    refused = LLMRefused("LLM server answered HTTP 400: unknown field thinking_budget", 400)
    client = Scripted(LLMTruncated("cut off", reasoning="notes"), refused, good())
    job = run_turn(manager(env, client), "draw")
    assert job.state == "done", job.error
    assert [s.thinking_budget for s in client.settings] == [None, 512, None]


def test_a_configured_budget_is_not_dropped_when_refused(env) -> None:
    settings, _ = env
    settings.llm.thinking_budget = 4_000
    refused = LLMRefused("LLM server answered HTTP 400: no", 400)
    client = Scripted(LLMTruncated("cut off", reasoning="notes"), refused, good())
    job = run_turn(manager(env, client), "draw")
    assert job.state == "failed" and "HTTP 400" in (job.error or "")
    assert len(client.settings) == 2


def test_cut_off_twice_fails(env) -> None:
    _, store = env
    cut = [LLMTruncated("cut off", reasoning=r) for r in "ab"]
    client = Scripted(*cut)
    job = run_turn(manager(env, client), "draw")
    assert job.state == "failed"
    assert "again when asked to finish from its notes" in (job.error or "")
    assert store.iterations("demo") == []


def test_cancel_while_finishing(env) -> None:
    _, store = env
    m: list[DesignManager] = []

    def cancel_second(index: int) -> None:
        if index == 1:
            m[0].cancel("demo")

    client = Scripted(LLMTruncated("cut off", reasoning="notes"), good(), on_chat=cancel_second)
    m.append(manager(env, client))
    job = run_turn(m[0], "draw")
    assert job.state == "cancelled"
    assert store.iterations("demo") == []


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


def test_a_follow_up_that_drops_a_layer_is_reported(env) -> None:
    _, store = env
    only_two = (
        "Two.\nSummary: two\n```python\ndef generate(d):\n    d.layer(2).line(1, 1, 9, 9)\n```"
    )
    run_turn(manager(env, Scripted(good(), only_two)), "a circle")
    run_turn(manager(env, Scripted(only_two)), "lines on layer 2")
    warnings = (store.iteration("demo", 2).check or {})["warnings"]
    assert "layer 1 of #1 is gone: this iteration does not draw it" in " ".join(warnings)


def script_reply(body: str, summary: str = "s") -> str:
    code = "from axiom.draw import *\n\ndef generate(d):\n" + body
    return f"Done.\nSummary: {summary}\n```python\n{code}```"


CIRCLE = "    d.circle(50, 50, 20)\n"
RED_LINE = "    d.layer(2).line(10, 10, 90, 90)\n"


def test_one_layer_request_keeps_the_other_layers_or_is_repaired(env) -> None:
    _, store = env
    store.update("demo", ProjectUpdate(tools=[Tool(layer=1), Tool(layer=2, color="#ff0000")]))
    run_turn(manager(env, Scripted(script_reply(CIRCLE))), "a circle")
    # layer 2 only: the first answer loses the circle on layer 1, the repair keeps it
    client = Scripted(script_reply(RED_LINE), script_reply(CIRCLE + RED_LINE))
    m = manager(env, client)
    job = m.start("demo", "a red diagonal", "latest", layer=2)
    assert m.wait("demo", 30)
    assert job.snapshot()["layer"] == 2
    assert job.iterations == [2, 3]
    failed, fixed = store.iteration("demo", 2), store.iteration("demo", 3)
    assert failed.status == "error"
    assert "The request is for layer 2 only, but layer 1 is gone" in (failed.error or "")
    assert "exactly as in #1" in (failed.error or "")
    assert fixed.status == "ok" and fixed.parent == 2
    turn = next(m["content"] for m in client.requests[0] if "Request:" in m["content"])
    assert "This request applies to layer 2 (pen, 0.5 mm, #ff0000) only." in turn
    assert "Keep every other layer exactly as iteration #1 draws it." in turn
    artist = [msg for msg in store.conversation("demo") if msg.role == "artist"][-1]
    assert artist.layer == 2
    # the next turn's history marks it
    run_turn(manager(env, later := Scripted(script_reply(CIRCLE + RED_LINE))), "again")
    assert any("[layer 2 only] a red diagonal" in m["content"] for m in later.requests[0])


def test_one_layer_request_needs_a_tool_for_that_layer(env) -> None:
    with pytest.raises(InvalidOperation):
        manager(env, Scripted()).start("demo", "x", "latest", layer=3)


def test_compare_layers() -> None:
    a, b, c = [(0, 0), (1, 1)], [(2, 2), (3, 3)], [(4, 4), (5, 5)]
    before = {1: [a, b], 2: [c]}
    assert compare_layers(before, {1: [a, b], 2: []}, 2) == []
    assert compare_layers(before, {1: [a, c], 2: [c]}, 2) == [
        "layer 1 changed: 1 of its 2 paths differ, 1 new"
    ]
    assert compare_layers(before, {2: [c], 3: [a]}, 2) == [
        "layer 1 is gone",
        "layer 3 was added (1 paths)",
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


def test_mentioned_iterations_are_sent_along_up_to_the_limit(env) -> None:
    replies = [good(f"version {i}") for i in range(1, 6)] + [good("combined")]
    client = Scripted(*replies)
    m = manager(env, client)
    for i in range(1, 6):
        run_turn(m, f"version {i}", parent=None)
    # A fresh start mentioning five iterations (and one that doesn't exist): at most three
    # are sent along (MAX_REFERENCED), the missing one is skipped.
    run_turn(m, "combine #1 #2 #3 #4 #5 and #99", parent=None)
    request = client.requests[-1][-1]["content"]
    sent = [n for n in range(1, 6) if f"Iteration #{n} (version {n})" in request]
    assert sent == [1, 2, 3]
    assert "#99 (" not in request


# --- hand edits -------------------------------------------------------------------------


def run_edit(m: DesignManager, script: str, base: int | None, summary: str = ""):
    job = m.start_edit("demo", script, base, summary)
    assert m.wait("demo", 30)
    return job


BIGGER = SCRIPT.replace("20)", "30)")


def test_hand_edit_makes_an_edited_iteration_with_notes(env) -> None:
    _, store = env
    m = manager(env, Scripted(good()))
    run_turn(m, "draw a circle")
    job = run_edit(m, BIGGER, 1, "  radius   30 ")
    assert (job.kind, job.state, job.error, job.iterations) == ("edit", "done", None, [2])
    edited = store.iteration("demo", 2)
    assert (edited.parent, edited.model, edited.edited, edited.status) == (1, None, True, "ok")
    assert edited.summary == "radius 30"
    assert edited.has_preview and not edited.has_reasoning
    assert edited.check and edited.check["ok"] and edited.estimate
    assert store.iteration_file("demo", 2, "generator").read_text() == BIGGER
    assert not store.iteration("demo", 1).edited  # The Robot's own iteration
    artist, note = store.conversation("demo")[-2:]
    assert (artist.role, artist.iteration, artist.text) == (
        "artist",
        1,
        "Edited the generator of #1 by hand: radius 30",
    )
    assert (note.role, note.iteration) == ("system", 2)
    assert note.text == "#2: The Artist's edited generator runs."
    assert edited.message == artist.id
    assert job.snapshot()["kind"] == "edit"


def test_hand_edit_from_scratch_gets_a_default_summary(env) -> None:
    _, store = env
    job = run_edit(manager(env, Scripted()), SCRIPT, None)
    assert job.iterations == [1]
    first = store.iteration("demo", 1)
    assert (first.parent, first.summary, first.edited) == (None, "Hand edit", True)
    assert store.conversation("demo")[0].text == "Edited a generator from scratch by hand."


def test_failing_hand_edit_is_kept_and_not_repaired(env) -> None:
    _, store = env
    client = Scripted(good())
    m = manager(env, client)
    run_turn(m, "draw a circle")
    broken = SCRIPT.replace("20)", "radius)")
    job = run_edit(m, broken, 1)
    assert job.state == "done" and job.iterations == [2]
    assert len(client.requests) == 1  # no LLM call: no repair
    failed = store.iteration("demo", 2)
    assert failed.status == "error" and failed.edited and failed.summary == "Hand edit of #1"
    assert "NameError" in (failed.error or "")
    assert job.error == (
        "#2: The Artist's edited generator fails: NameError: name 'radius' is not defined"
    )
    assert store.conversation("demo")[-1].text == job.error


def test_hand_edit_whose_svg_fails_the_check_fails(env) -> None:
    _, store = env
    job = run_edit(manager(env, Scripted()), "def generate(d):\n    pass\n", None)
    first = store.iteration("demo", 1)
    assert first.status == "error" and "plotter check" in (first.error or "")
    assert job.error and "fails" in job.error


def test_hand_edits_run_in_the_sandbox(env) -> None:
    _, store = env
    script = "def generate(d):\n    open('/etc/hosts').read()\n    d.circle(50, 50, 20)\n"
    run_edit(manager(env, Scripted()), script, None)
    assert "NameError" in (store.iteration("demo", 1).error or "")  # no open() at all
    script = "import os\n\ndef generate(d):\n    d.circle(50, 50, 20)\n"
    run_edit(manager(env, Scripted()), script, None)
    assert "import of 'os' is not allowed" in (store.iteration("demo", 2).error or "")


def test_hand_edit_and_request_share_the_one_job(env) -> None:
    gate = threading.Event()
    m = manager(env, Scripted(good(), gate=gate))
    m.start("demo", "first")
    with pytest.raises(DesignBusy, match="previous request"):
        m.start_edit("demo", SCRIPT, None)
    gate.set()
    assert m.wait("demo", 10)
    blocked = threading.Event()

    def slow_run(*args, **kwargs):
        blocked.wait(5)
        return run_generator(*args, **kwargs)

    m._run = slow_run
    m.start_edit("demo", SCRIPT, 1)
    with pytest.raises(DesignBusy, match="your edit"):
        m.start("demo", "second")
    blocked.set()
    assert m.wait("demo", 30)


def test_hand_edit_validation(env) -> None:
    m = manager(env, Scripted())
    with pytest.raises(IterationNotFound):
        m.start_edit("demo", SCRIPT, 3)
    with pytest.raises(InvalidOperation, match="empty"):
        m.start_edit("demo", "  \n", None)
    with pytest.raises(InvalidOperation, match="longer"):
        m.start_edit("demo", "#" * (MAX_SCRIPT_CHARS + 1), None)


def test_next_turn_builds_on_the_hand_edit(env) -> None:
    client = Scripted(good(), good("bigger still"))
    m = manager(env, client)
    run_turn(m, "draw a circle")
    run_edit(m, BIGGER, 1, "radius 30")
    run_turn(m, "add a square")
    sent = client.requests[1]
    assert "(the current iteration) Iteration #2 (radius 30)" in sent[-1]["content"]
    assert BIGGER.strip() in sent[-1]["content"]
    history = [x["content"] for x in sent[1:-1]]
    assert "Edited the generator of #1 by hand: radius 30" in history
    assert "(note from the app) #2: The Artist's edited generator runs." in history
    assert "keep The Artist's changes as written" in sent[0]["content"]
