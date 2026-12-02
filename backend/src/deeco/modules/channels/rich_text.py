"""DC-71: the light markup customer emails are written in, and its plain and HTML forms.

Replies and templates are written as plain text with a few marks:

- an empty line between paragraphs;
- `- ` at the start of a line for a list item;
- `**bold**` for the main point (free space or not, the monthly total, the first month, the
  end of a hold) and `*italic*` for a note (the release warning, the AI notice).

`to_plain` drops the marks for the text/plain part; `to_html` builds the text/html part, so
the mail client shows the formatting and the paragraphs fill the window. A line broken in the
middle of a sentence (it ends in a letter or a digit and the next line is not a list item) is
joined to the next one in both forms; the sign-off ("Kind regards,\\nBeBee Parking") keeps its
line break because the first line ends in a comma.
"""

import html
import re

_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_ITALIC = re.compile(r"(?<![*\w])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![*\w])")
_PARAGRAPHS = re.compile(r"\n[ \t]*\n+")
_ITEM = "- "


def _lines(paragraph: str) -> list[str]:
    """The paragraph's lines, with a line broken mid-sentence joined to the next."""
    joined: list[str] = []
    for line in (raw.strip() for raw in paragraph.split("\n")):
        if not line:
            continue
        previous = joined[-1] if joined else None
        if (
            previous is not None
            and not line.startswith(_ITEM)
            and (previous[-1].isalnum() or previous.endswith("**"))
            and not previous.startswith(_ITEM)
        ):
            joined[-1] = f"{previous} {line}"
        else:
            joined.append(line)
    return joined


def paragraphs(text: str) -> list[list[str]]:
    """The text as paragraphs of lines (mid-sentence breaks joined)."""
    blocks = (_lines(p) for p in _PARAGRAPHS.split(text.replace("\r\n", "\n").strip()))
    return [block for block in blocks if block]


def strip_marks(text: str) -> str:
    return _ITALIC.sub(r"\1", _BOLD.sub(r"\1", text))


def to_plain(text: str) -> str:
    """The text/plain form: marks dropped, mid-sentence breaks joined."""
    return "\n\n".join("\n".join(strip_marks(line) for line in block) for block in paragraphs(text))


def _inline(line: str) -> str:
    escaped = html.escape(line, quote=False)
    return _ITALIC.sub(r"<em>\1</em>", _BOLD.sub(r"<strong>\1</strong>", escaped))


def to_html(text: str) -> str:
    """The text/html form: a paragraph per block, `- ` lines as a list, bold and italic."""
    parts: list[str] = []
    for block in paragraphs(text):
        lines: list[str] = []
        items: list[str] = []
        for line in block:
            if line.startswith(_ITEM):
                items.append(f"<li>{_inline(line[len(_ITEM) :])}</li>")
                continue
            if items:
                lines.append(f'<ul style="margin:4px 0">{"".join(items)}</ul>')
                items = []
            lines.append(_inline(line))
        if items:
            lines.append(f'<ul style="margin:4px 0">{"".join(items)}</ul>')
        body = ""
        for piece in lines:
            if body and not body.endswith("</ul>") and not piece.startswith("<ul"):
                body += "<br>"
            body += piece
        # A <div>, not a <p>: a paragraph may hold a list.
        parts.append(f'<div style="margin:0 0 14px">{body}</div>')
    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.5;'
        f'color:#1f2328">{"".join(parts)}</div>'
    )
