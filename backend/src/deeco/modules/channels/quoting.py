"""Quoted reply history in an email: the earlier messages a reply repeats under its new text.

One set of rules for two uses: what the AI reads (`llm.build_input`, US-03) and what staff
see in the conversation (`RequestRead.messages[].body_new`, the reply without the history).
The message itself is always stored whole.
"""

import re

# Lines that start quoted reply history: "On Mon, ... wrote:", "Vào ... đã viết:", Outlook
# and Gmail separators. Everything from the first one on is cut. Gmail wraps a long
# "On ... <address>" line, so "wrote:" may be on the next line.
_QUOTE_START = re.compile(
    r"^\s*(?:On .{0,200}wrote:|On .{0,200}\r?\n.{0,120}wrote:|Vào .{0,200}(?:đã viết|viết):"
    r"|Vào .{0,200}\r?\n.{0,120}(?:đã viết|viết):|-{2,}\s*Original Message\s*-{2,}"
    r"|-{2,}\s*Forwarded message\s*-{2,}|_{10,}|From:\s.+|Từ:\s.+)\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def quoted_part_removed(text: str) -> str | None:
    """The text without its quoted history, or none when it quotes nothing. Line endings
    and trailing spaces do not count as a difference (Gmail sends CRLF line endings)."""
    fresh = strip_quoted(text)
    return None if fresh == _normalized(text) else fresh


def _normalized(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def strip_quoted(text: str) -> str:
    """Cut quoted reply history: from the first reply header on, and `>` lines.

    A forwarded email keeps its forwarded part: there the history is the request.
    """
    match = _QUOTE_START.search(text)
    if match and not re.match(r"\s*-{2,}\s*Forwarded", match.group(0), re.IGNORECASE):
        text = text[: match.start()]
    lines = [line for line in text.splitlines() if not line.lstrip().startswith(">")]
    return "\n".join(lines).strip()
