"""Markdown for text the reports copy from repositories and action manifests.

Workflow names, action manifests, input descriptions and error messages are
written by other people. Inserted as-is, their newlines, indentation, URLs and
markup become report structure: a blank line ends a list, a leading ``#``
starts a heading, a bare URL or ``<repo>`` fails markdownlint (MD034, MD033).
The reports pass every such string through ``text`` or ``code``.
"""

from __future__ import annotations

import re

# Every ASCII punctuation character. CommonMark lets each one be backslash-escaped.
_PUNCTUATION = re.compile(r"([!-/:-@\[-`{-~])")
_BACKTICK_RUNS = re.compile(r"`+")


def _one_line(value: object) -> str:
    """Return ``value`` as a string with each whitespace run, newlines included, made one space."""
    return " ".join(str(value).split())


def text(value: object) -> str:
    """Return ``value`` as inline text that renders as written, on one line.

    Escaping every ASCII punctuation character leaves nothing that can open
    emphasis, a code span, a link, HTML, an entity or a block, and breaks the
    ``://``, ``www.`` and ``@`` that a bare URL or email address needs. The raw
    file is noisier for it (``Node\\.js``); the rendered text is unchanged.
    """
    return _PUNCTUATION.sub(r"\\\1", _one_line(value))


def code(value: object) -> str:
    """Return ``value`` as a code span on one line.

    The fence is one backtick longer than the longest run inside, so a backtick
    in the value cannot close the span early. A value that starts or ends with a
    backtick is padded with one space on each side, which CommonMark strips.
    """
    content = _one_line(value)
    fence = "`" * (max(map(len, _BACKTICK_RUNS.findall(content)), default=0) + 1)
    pad = " " if content[:1] == "`" or content[-1:] == "`" else ""
    return f"{fence}{pad}{content}{pad}{fence}"
