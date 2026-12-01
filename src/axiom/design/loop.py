"""The design loop: one turn of The Artist and The Robot, run as a background job.

A turn: store The Artist's message, ask the LLM (streamed), and if the reply has a script,
run it in the sandbox, check the SVG, estimate the plot and store it as a new iteration.
When the script fails or its SVG fails the check, the error goes back to the LLM for up to
``design.max_repairs`` more attempts; every attempt is kept as an iteration. After that,
The Robot reports the problem and waits for The Artist.

A hand edit (`DesignManager.start_edit`) is a job too: The Artist's script is run, checked
and stored like The Robot's, as a new iteration marked `edited`, without the LLM and
without repairs. The conversation records it, so the next turn builds on the edited script.

One job per project at a time (a request or an edit). Jobs live in memory; everything worth
keeping is in the project store, so a restart only loses a turn that was still running.
"""

from __future__ import annotations

import itertools
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from axiom.config import ModelSettings, Settings
from axiom.design import prompts
from axiom.design.reply import parse_reply
from axiom.llm import (
    ChatMessage,
    LLMCancelled,
    LLMClient,
    LLMError,
    LLMRefused,
    LLMTruncated,
    close_client,
    create_client,
    resolve_model,
)
from axiom.plotter.base import Estimate
from axiom.plotter.models import ModelInfo, model_info
from axiom.preview import preview_key, read_strokes, render_preview
from axiom.projects import (
    InvalidOperation,
    Iteration,
    Message,
    Project,
    ProjectError,
    ProjectStore,
)
from axiom.sandbox import GeneratorResult, run_generator
from axiom.svg_check import check_svg

logger = logging.getLogger(__name__)

JobState = Literal["running", "done", "failed", "cancelled"]
# "finishing": the answer was cut off at max tokens, and the model was asked to write it
# from its notes so far (see DesignManager._ask).
Phase = Literal[
    "starting",
    "thinking",
    "finishing",
    "writing",
    "running",
    "checking",
    "estimating",
    "rendering",
    "done",
]
Parent = int | Literal["latest"] | None
JobKind = Literal["request", "edit"]

MAX_REFERENCED = 3  # other iterations "#n" mentioned in a request that are sent along
REASONING_TAIL = 4000  # reasoning sent with live snapshots
MAX_REASONING_CHARS = 2_000_000  # reasoning stored with an iteration
MAX_SCRIPT_CHARS = 200_000  # a hand-edited generator script
FINISH_THINKING_BUDGET = 512  # thinking allowed when writing a cut-off answer from the notes
CONTINUED = "\n\n[cut off at the limit; continued from these notes]\n\n"


class DesignBusy(Exception):
    pass


@dataclass
class DesignJob:
    id: str
    slug: str
    request: str
    kind: JobKind = "request"  # an LLM request, or a hand edit of a generator
    model: str | None = None
    layer: int | None = None  # the one layer the request applies to; None: all layers
    state: JobState = "running"
    phase: Phase = "starting"
    attempt: int = 0
    max_attempts: int = 1
    rescues: int = 0  # answers cut off at max tokens and then written from the notes
    started: float = field(default_factory=time.time)
    finished: float | None = None
    reply: str = ""  # current attempt's reply so far (streamed)
    reasoning: str = ""  # tail of the current attempt's reasoning output
    iterations: list[int] = field(default_factory=list)
    messages: list[int] = field(default_factory=list)
    error: str | None = None
    version: int = 0
    cancel: threading.Event = field(default_factory=threading.Event)

    def snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "slug": self.slug,
            "request": self.request,
            "kind": self.kind,
            "model": self.model,
            "layer": self.layer,
            "state": self.state,
            "phase": self.phase,
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "rescues": self.rescues,
            "started": self.started,
            "finished": self.finished,
            "elapsed_s": round((self.finished or time.time()) - self.started, 1),
            "reply": self.reply,
            "reasoning": self.reasoning[-REASONING_TAIL:],
            "iterations": list(self.iterations),
            "messages": list(self.messages),
            "error": self.error,
            "version": self.version,
        }


class DesignManager:
    def __init__(
        self,
        store: ProjectStore,
        settings: Callable[[], Settings],
        estimate: Callable[[str], Estimate] | None = None,
        client_factory: Callable[[Settings], LLMClient] | None = None,
        run: Callable[..., GeneratorResult] = run_generator,
    ) -> None:
        self.store = store
        self._settings = settings
        self._estimate = estimate
        self._client_factory = client_factory or (lambda s: create_client(s.llm))
        self._run = run
        self._jobs: dict[str, DesignJob] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()  # guards the jobs; event streams poll their snapshots
        self._ids = itertools.count(1)

    # --- public -------------------------------------------------------------------------

    def start(
        self,
        slug: str,
        text: str,
        parent: Parent = "latest",
        model: str | None = None,
        layer: int | None = None,
    ) -> DesignJob:
        project = self.store.get(slug)  # 404 before anything else
        if parent not in ("latest", None):
            self.store.iteration(slug, parent)  # type: ignore[arg-type]
        if layer is not None and layer not in {t.layer for t in project.tools}:
            raise InvalidOperation(f"layer {layer} has no tool in the project")
        settings = self._settings()
        return self._launch(
            DesignJob(
                id="",
                slug=slug,
                request=text,
                model=model,
                layer=layer,
                max_attempts=1 + settings.design.max_repairs,
            ),
            lambda job: self._turn(job, project, parent, settings),
            settings,
        )

    def start_edit(self, slug: str, script: str, base: int | None, summary: str = "") -> DesignJob:
        """Run a generator script The Artist wrote or edited, as a new iteration on `base`
        (None: a script from scratch). No LLM, no repairs: a failing script is stored as a
        failed iteration, and the job ends with its error."""
        project = self.store.get(slug)
        if base is not None:
            self.store.iteration(slug, base)
        if not script.strip():
            raise InvalidOperation("the script is empty")
        if len(script) > MAX_SCRIPT_CHARS:
            raise InvalidOperation(f"the script is longer than {MAX_SCRIPT_CHARS} characters")
        settings = self._settings()
        summary = " ".join(summary.split())[:200]
        return self._launch(
            DesignJob(id="", slug=slug, request=summary, kind="edit", phase="running"),
            lambda job: self._edit_turn(job, project, script, base, summary, settings),
            settings,
        )

    def _launch(
        self, job: DesignJob, turn: Callable[[DesignJob], None], settings: Settings
    ) -> DesignJob:
        """Register the job (one running job per project) and run `turn` in a thread."""
        slug = job.slug
        with self._lock:
            current = self._jobs.get(slug)
            if current is not None and current.state == "running":
                what = "your edit" if current.kind == "edit" else "the previous request"
                raise DesignBusy(f"{slug}: The Robot is still working on {what}")
            job.id = f"d{next(self._ids)}"
            self._jobs[slug] = job
            thread = threading.Thread(
                target=self._run_job,
                args=(job, turn, settings),
                name=f"design-{slug}",
                daemon=True,
            )
            self._threads[slug] = thread
        thread.start()
        return job

    def job(self, slug: str) -> DesignJob | None:
        with self._lock:
            return self._jobs.get(slug)

    def snapshot(self, slug: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(slug)
            return job.snapshot() if job else None

    def cancel(self, slug: str) -> DesignJob | None:
        with self._lock:
            job = self._jobs.get(slug)
            if job is not None and job.state == "running":
                job.cancel.set()
            return job

    def wait(self, slug: str, timeout: float | None = None) -> bool:
        thread = self._threads.get(slug)
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    # --- job ----------------------------------------------------------------------------

    def _update(self, job: DesignJob, **changes: Any) -> None:
        with self._lock:
            for key, value in changes.items():
                setattr(job, key, value)
            job.version += 1

    def _append(self, job: DesignJob, reply: str = "", reasoning: str = "") -> None:
        with self._lock:
            job.reply += reply
            job.reasoning = (job.reasoning + reasoning)[-REASONING_TAIL * 2 :]
            job.version += 1

    def _run_job(
        self, job: DesignJob, turn: Callable[[DesignJob], None], settings: Settings
    ) -> None:
        try:
            turn(job)
            self._update(job, state="done", phase="done", finished=time.time())
        except LLMCancelled:
            self._system(job, f"Stopped by {settings.persona.artist_name}.")
            self._update(job, state="cancelled", phase="done", finished=time.time())
        except LLMError as exc:
            self._system(job, f"LLM error: {exc}")
            self._update(job, state="failed", phase="done", error=str(exc), finished=time.time())
        except Exception as exc:
            logger.exception("design job %s failed", job.id)
            self._system(job, f"Internal error: {exc}")
            self._update(job, state="failed", phase="done", error=str(exc), finished=time.time())

    def _system(self, job: DesignJob, text: str) -> None:
        try:
            message = self.store.add_message(job.slug, "system", text)
            self._update(job, messages=[*job.messages, message.id])
        except Exception:
            logger.exception("cannot store system message for %s", job.slug)

    def _turn(self, job: DesignJob, project: Project, parent: Parent, settings: Settings) -> None:
        client = self._client_factory(settings)
        try:
            self._turn_with(client, job, project, parent, settings)
        finally:
            close_client(client)  # one client per turn: its connections go with it

    def _turn_with(
        self,
        client: LLMClient,
        job: DesignJob,
        project: Project,
        parent: Parent,
        settings: Settings,
    ) -> None:
        persona, design = settings.persona, settings.design
        model = resolve_model(client, settings.llm, job.model)
        self._update(job, model=model)
        model_settings = settings.llm.for_model(model)
        machine = model_info(settings.plotter.model)

        history = self.store.conversation(job.slug)[-design.history_messages :]
        if parent == "latest":
            parent = self._latest_ok(job.slug)
        artist = self.store.add_message(
            job.slug, "artist", job.request, iteration=parent, layer=job.layer
        )
        self._update(job, messages=[*job.messages, artist.id])

        messages: list[ChatMessage] = [
            {"role": "system", "content": prompts.system_prompt(project, persona, design, machine)},
            *_history(history),
            {
                "role": "user",
                "content": prompts.turn_message(
                    persona.artist_name,
                    self._context(job.slug, parent, job.request),
                    job.request,
                    prompts.layer_note(project, job.layer, parent) if job.layer else "",
                ),
            },
        ]

        base = parent
        iteration: Iteration | None = None
        error: str | None = None
        for attempt in range(1, job.max_attempts + 1):
            if job.cancel.is_set():
                raise LLMCancelled("cancelled")
            self._update(job, attempt=attempt, phase="thinking", reply="", reasoning="")
            raw, reasoning = self._ask(
                job, client, messages, model, model_settings, robot=persona.robot_name
            )
            reply = parse_reply(raw)
            if reply.script is None:
                message = self.store.add_message(
                    job.slug, "robot", reply.text or raw.strip() or "(no answer)", model=model
                )
                self._update(job, messages=[*job.messages, message.id])
                return
            iteration, error = self._make_iteration(
                job,
                project,
                reply.script,
                machine,
                parent=base,
                message=artist.id,
                summary=reply.summary,
                prompt=reply.prompt,
                reasoning=reasoning,
                model=model,
                keep_from=parent,
            )
            text = reply.text or reply.summary or f"Iteration #{iteration.number}."
            message = self.store.add_message(
                job.slug, "robot", text, iteration=iteration.number, model=model
            )
            self._update(
                job,
                iterations=[*job.iterations, iteration.number],
                messages=[*job.messages, message.id],
            )
            if error is None:
                return
            if attempt == job.max_attempts:
                break
            messages += [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": prompts.repair_message(iteration.number, error)},
            ]
            base = iteration.number
        # Out of attempts: report and wait for The Artist.
        assert iteration is not None
        last_line = ((error or "").strip().splitlines() or ["unknown error"])[-1].rstrip()
        tries = "1 attempt" if job.max_attempts == 1 else f"{job.max_attempts} attempts"
        stop = "" if last_line.endswith((".", "!", "?")) else "."
        message = self.store.add_message(
            job.slug,
            "robot",
            f"Iteration #{iteration.number} still fails after {tries}: {last_line}{stop} "
            f"How should {persona.robot_name} continue, {persona.artist_name}?",
            iteration=iteration.number,
            model=model,
        )
        self._update(job, messages=[*job.messages, message.id], error=last_line)

    def _ask(
        self,
        job: DesignJob,
        client: LLMClient,
        messages: list[ChatMessage],
        model: str,
        model_settings: ModelSettings,
        robot: str = "The Robot",
    ) -> tuple[str, str]:
        """One LLM answer, streamed into the job; returns (answer, reasoning).

        An answer cut off at max tokens (usually: all of it went to thinking) is rescued once:
        the model gets its notes so far and is asked to write the answer now, with a small
        thinking budget when one is configured (the server then supports it). The reasoning
        of both requests is kept. Not a repair attempt: it finishes the same attempt.
        """
        try:
            return self._stream(job, client, messages, model, model_settings)
        except LLMTruncated as cut:
            if job.cancel.is_set():
                raise LLMCancelled("cancelled") from cut
            self._system(
                job,
                f"{robot}'s answer was cut off at max tokens "
                f"({model_settings.max_tokens:,}) while "
                + ("writing" if cut.content.strip() else "thinking")
                + f"; {robot} was asked to write it from its notes so far.",
            )
            self._update(job, phase="finishing", reply="", rescues=job.rescues + 1)
            # A short thinking budget, also when none is configured: asked to stop thinking,
            # models think again anyway (Qwen did, until cut off a second time). A server that
            # refuses the field gets the request once more without it.
            budget = model_settings.thinking_budget
            short = min(
                FINISH_THINKING_BUDGET, budget if budget is not None else FINISH_THINKING_BUDGET
            )
            finish = model_settings.model_copy(update={"thinking_budget": short})
            follow_up: list[ChatMessage] = [
                *messages,
                {"role": "user", "content": prompts.finish_message(cut.reasoning, cut.content)},
            ]
            try:
                try:
                    raw, more = self._stream(job, client, follow_up, model, finish)
                except LLMRefused:
                    if budget is not None:
                        raise  # configured by hand, so the server should know it
                    raw, more = self._stream(job, client, follow_up, model, model_settings)
            except LLMTruncated as again:
                raise LLMTruncated(
                    f"{again} (and again when asked to finish from its notes)"
                ) from again
            return raw, (cut.reasoning + CONTINUED + more)[:MAX_REASONING_CHARS]

    def _stream(
        self,
        job: DesignJob,
        client: LLMClient,
        messages: list[ChatMessage],
        model: str,
        model_settings: ModelSettings,
    ) -> tuple[str, str]:
        """One streamed request; returns (answer, reasoning)."""
        parts: list[str] = []
        thinking: list[str] = []
        for chunk in client.chat(messages, model, model_settings, cancel=job.cancel):
            if chunk.reasoning:
                thinking.append(chunk.reasoning)
            if chunk.content:
                parts.append(chunk.content)
                if job.phase != "writing":
                    self._update(job, phase="writing")
            self._append(job, chunk.content, chunk.reasoning)
        return "".join(parts), "".join(thinking)[:MAX_REASONING_CHARS]

    def _edit_turn(
        self,
        job: DesignJob,
        project: Project,
        script: str,
        base: int | None,
        summary: str,
        settings: Settings,
    ) -> None:
        """A hand edit: the Artist's note, the run as an iteration, and the app's note on
        the result (both notes go to the LLM with the history of later turns)."""
        artist = settings.persona.artist_name
        what = f"the generator of #{base}" if base is not None else "a generator from scratch"
        note = f"Edited {what} by hand" + (f": {summary}" if summary else ".")
        message = self.store.add_message(job.slug, "artist", note, iteration=base)
        self._update(job, messages=[*job.messages, message.id])
        iteration, error = self._make_iteration(
            job,
            project,
            script,
            model_info(settings.plotter.model),
            parent=base,
            message=message.id,
            summary=summary or (f"Hand edit of #{base}" if base is not None else "Hand edit"),
            edited=True,
        )
        if error is None:
            result = f"#{iteration.number}: {artist}'s edited generator runs."
        else:
            last = (error.strip().splitlines() or ["unknown error"])[-1].rstrip()
            result = f"#{iteration.number}: {artist}'s edited generator fails: {last}"
        done = self.store.add_message(job.slug, "system", result, iteration=iteration.number)
        self._update(
            job,
            iterations=[*job.iterations, iteration.number],
            messages=[*job.messages, done.id],
            error=None if error is None else result,
        )

    def _make_iteration(
        self,
        job: DesignJob,
        project: Project,
        script: str,
        machine: ModelInfo,
        *,
        parent: int | None,
        message: int,
        summary: str = "",
        prompt: str = "",
        reasoning: str = "",
        model: str | None = None,
        keep_from: int | None = None,
        edited: bool = False,
    ) -> tuple[Iteration, str | None]:
        """Run the script and store the result as an iteration; returns it and its error.

        For a one-layer request, every other layer must be exactly as in `keep_from` (the
        iteration the turn builds on); otherwise the iteration fails and is repaired."""
        design = self._settings().design
        self._update(job, phase="running")
        result = self._run(
            script,
            project.size.width_mm,
            project.size.height_mm,
            [t.model_dump(mode="json") for t in project.tools],
            timeout_s=design.generator_timeout_s,
            memory_mb=design.generator_memory_mb,
            os_sandbox=design.os_sandbox,
        )
        error = result.error if not result.ok else None
        check = estimate = None
        if result.ok and result.svg is not None:
            self._update(job, phase="checking")
            checked = check_svg(result.svg, machine)
            check = checked.to_dict()
            check["warnings"] = [
                *checked.warnings,
                *_layer_warnings(result.stats, project),
                *self._dropped_layers(job.slug, parent, result.stats),
            ]
            if not checked.ok:
                error = "The SVG fails the plotter check: " + "; ".join(checked.errors)
            elif job.layer is not None and (
                changes := self._other_layer_changes(job.slug, keep_from, result.svg, job.layer)
            ):
                error = _layer_error(job.layer, keep_from, changes)
            elif self._estimate is not None:
                self._update(job, phase="estimating")
                estimate = _estimate_dict(self._estimate, result.svg, job.slug)
        preview = None
        if error is None and result.svg is not None:
            self._update(job, phase="rendering")
            preview = _render(result.svg, project, job.slug)
        stats = dict(result.stats) if result.stats else None
        if result.log.strip():
            stats = {**(stats or {}), "log": result.log[-2000:]}
        iteration = self.store.add_iteration(
            job.slug,
            generator=script,
            svg=result.svg,
            parent=parent,
            summary=summary,
            prompt=prompt,
            message=message,
            error=error,
            check=check,
            estimate=estimate,
            preview_png=preview,
            preview_key=preview_key(project) if preview else None,
            reasoning=reasoning.strip() or None,
            model=model,
            stats=stats,
            edited=edited,
        )
        return iteration, error

    def _other_layer_changes(
        self, slug: str, keep_from: int | None, svg: str, layer: int
    ) -> list[str]:
        before: dict[int, list[Any]] = {}
        if keep_from is not None and self.store.iteration(slug, keep_from).has_svg:
            before = layer_paths(self.store.iteration_file(slug, keep_from, "svg").read_text())
        return compare_layers(before, layer_paths(svg), layer)

    def _dropped_layers(self, slug: str, parent: int | None, stats: dict[str, Any]) -> list[str]:
        """Layers the iteration it builds on drew, and this one does not."""
        if parent is None:
            return []
        before = _drawn_layers(self.store.iteration(slug, parent).stats or {})
        missing = sorted(before - _drawn_layers(stats))
        return [
            f"layer {n} of #{parent} is gone: this iteration does not draw it "
            f"(ask to keep it, or to remove it on purpose)"
            for n in missing
        ]

    # --- context ------------------------------------------------------------------------

    def _latest_ok(self, slug: str) -> int | None:
        ok = [i.number for i in self.store.iterations(slug) if i.status == "ok"]
        return ok[-1] if ok else None

    def _context(self, slug: str, parent: int | None, request: str) -> list[str]:
        """The working iteration's script, plus other iterations the request mentions."""
        numbers = [parent] if parent is not None else []
        mentioned = 0
        for found in re.findall(r"#(\d+)", request):
            n = int(found)
            if n not in numbers and mentioned < MAX_REFERENCED:
                numbers.append(n)
                mentioned += 1
        parts = []
        for n in numbers:
            try:
                iteration = self.store.iteration(slug, n)
                script = self.store.iteration_file(slug, n, "generator").read_text()
            except (ProjectError, OSError):  # mentioned but not there (or no script): skip
                continue
            note = ""
            if iteration.status == "error" and iteration.error:
                note = f"It failed: {iteration.error.strip().splitlines()[-1]}"
            elif iteration.check and iteration.check.get("warnings"):
                note = "Check warnings: " + "; ".join(iteration.check["warnings"])
            label = "the current iteration" if n == parent else "mentioned"
            parts.append(
                f"({label}) " + prompts.iteration_context(n, iteration.summary, script, note)
            )
        if parent is None and self.store.iterations(slug):
            parts.insert(0, "Start a new design (not based on an earlier iteration).")
        return parts


def layer_paths(svg: str) -> dict[int, list[Any]]:
    """Each layer's paths (as point lists), in drawing order."""
    layers: dict[int, list[Any]] = {}
    for stroke in read_strokes(svg)[2]:
        layers.setdefault(stroke.layer, []).append(stroke.points)
    return layers


def compare_layers(
    before: dict[int, list[Any]], after: dict[int, list[Any]], layer: int
) -> list[str]:
    """What changed outside `layer`: one line per changed, missing or added layer."""
    changes = []
    for n in sorted((set(before) | set(after)) - {layer}):
        old, new = before.get(n, []), after.get(n, [])
        if old == new:
            continue
        if not new:
            changes.append(f"layer {n} is gone")
        elif not old:
            changes.append(f"layer {n} was added ({len(new)} paths)")
        else:
            remaining = list(new)
            kept = 0
            for path in old:
                if path in remaining:
                    remaining.remove(path)
                    kept += 1
            changes.append(
                f"layer {n} changed: {len(old) - kept} of its {len(old)} paths differ"
                + (f", {len(new) - kept} new" if len(new) > kept else "")
            )
    return changes


def _layer_error(layer: int, keep_from: int | None, changes: list[str]) -> str:
    source = f"as in #{keep_from}" if keep_from is not None else "empty"
    return (
        f"The request is for layer {layer} only, but " + "; ".join(changes) + ". "
        f"Keep every other layer exactly {source}: the same code, the same random values."
    )


def _drawn_layers(stats: dict[str, Any]) -> set[int]:
    return {int(layer["layer"]) for layer in stats.get("layers", []) if layer.get("paths")}


def _layer_warnings(stats: dict[str, Any], project: Project) -> list[str]:
    tools = {t.layer for t in project.tools}
    used = [int(layer["layer"]) for layer in stats.get("layers", []) if layer.get("paths")]
    return [
        f"layer {n} has no tool in the project (it is drawn in black, 0.5 mm)"
        for n in used
        if n not in tools
    ]


def _history(messages: list[Message]) -> list[ChatMessage]:
    out: list[ChatMessage] = []
    for message in messages:
        text = message.text
        if message.iteration is not None and message.role == "robot":
            text = f"[iteration #{message.iteration}] {text}"
        if message.role == "artist":
            if message.layer is not None:
                text = f"[layer {message.layer} only] {text}"
            out.append({"role": "user", "content": text})
        elif message.role == "robot":
            out.append({"role": "assistant", "content": text})
        else:
            out.append({"role": "user", "content": f"(note from the app) {text}"})
    return out


def _render(svg: str, project: Project, slug: str) -> bytes | None:
    """The preview; a failing render never fails the iteration (it is retried on view)."""
    try:
        return render_preview(svg, project)
    except Exception:
        logger.exception("preview failed for %s", slug)
        return None


def _estimate_dict(
    estimate: Callable[[str], Estimate], svg: str, slug: str
) -> dict[str, Any] | None:
    try:
        est = estimate(svg)
    except Exception:
        logger.exception("estimate failed for %s", slug)
        return None
    return {
        "time_s": round(est.time_s, 1),
        "total_mm": round(est.total_mm, 1),
        "pendown_mm": round(est.pendown_mm, 1),
        "pen_lifts": est.pen_lifts,
    }
