"""Parsing The Robot's reply: the text for The Artist, a summary line and the script."""

from __future__ import annotations

import re
from dataclasses import dataclass

_FENCE = re.compile(r"```[ \t]*([A-Za-z0-9_+-]*)[^\n]*\n(.*?)(?:```|\Z)", re.DOTALL)
_SUMMARY = re.compile(r"^[ \t>*_]*summary[*_]*\s*:[*_]*[ \t]*(.+?)[ \t*_]*$", re.I | re.M)
# The prompt line: up to the next blank line or "Summary:" line (it may wrap).
_PROMPT = re.compile(
    r"^[ \t>*_]*prompt[*_]*\s*:[*_]*[ \t]*(.+?)[ \t*_]*(?=\n[ \t]*\n|\n[ \t>*_]*summary|\Z)",
    re.I | re.M | re.S,
)
_THINK = re.compile(r"<think>.*?(?:</think>|\Z)", re.DOTALL)


@dataclass
class Reply:
    text: str  # what The Robot says, without code and summary line
    summary: str
    script: str | None  # the generator script, if the reply contains one
    prompt: str = ""  # a request that would make this iteration from scratch


def parse_reply(raw: str) -> Reply:
    raw = _THINK.sub("", raw)
    script = None
    blocks = list(_FENCE.finditer(raw))
    # The script: the last python (or untagged) block that defines generate(); else none.
    for match in reversed(blocks):
        language, body = match.group(1).lower(), match.group(2)
        if language in ("", "python", "py", "python3") and "def generate" in body:
            script = body.strip("\n") + "\n"
            break
    text = _FENCE.sub("", raw) if script is not None else raw
    prompt = ""
    found = _PROMPT.search(text)
    if found:
        prompt = " ".join(found.group(1).split()).strip("\"'“”")[:2000]
        text = text[: found.start()] + text[found.end() :]
    summary = ""
    found = _SUMMARY.search(text)
    if found:
        summary = found.group(1).strip()[:200]
        text = text[: found.start()] + text[found.end() :]
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if script is not None and not summary:
        summary = text.splitlines()[0][:120] if text else ""
    return Reply(text=text, summary=summary, script=script, prompt=prompt)
