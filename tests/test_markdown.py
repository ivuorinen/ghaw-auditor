"""Tests for the Markdown written for copied text."""

from ghaw_auditor.markdown import code, text


def test_text_puts_every_whitespace_run_on_one_line() -> None:
    """Newlines, blank lines, tabs and trailing spaces become single spaces.

    A blank line in a description ended the list item it was written into, a
    tab tripped markdownlint MD010 and a trailing space MD009.
    """
    assert text("one\n\n\ttwo  \nthree ") == "one two three"


def test_text_escapes_every_ascii_punctuation_character() -> None:
    """Nothing left in the text can open markup, HTML, a block or a bare URL."""
    assert text("# Use <b>x</b> at https://e.com") == r"\# Use \<b\>x\<\/b\> at https\:\/\/e\.com"
    assert text("a\\b `c` *d* [e](f) a@b.c www.x.y") == r"a\\b \`c\` \*d\* \[e\]\(f\) a\@b\.c www\.x\.y"


def test_text_leaves_letters_digits_and_non_ascii_alone() -> None:
    """Only ASCII punctuation is escaped."""
    assert text("Café 2 ünïcode") == "Café 2 ünïcode"


def test_code_fence_is_longer_than_any_backtick_run_inside() -> None:
    """A backtick in the value cannot close the span; one at either end is padded."""
    assert code("v1") == "`v1`"
    assert code("a`b") == "``a`b``"
    assert code("a``b`") == "``` a``b` ```"
    assert code("{'k': 'x\ny'}") == "`{'k': 'x y'}`"
