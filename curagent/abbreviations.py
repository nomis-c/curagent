"""Schwartz & Hearst abbreviations: long form (SF)."""

import re

_PARENS = re.compile(r"\(([^)]+)\)")


def find_abbreviations(text: str) -> dict[str, str]:
    """Return {short form: long form} in the order the definitions appear."""
    found: dict[str, str] = {}
    for match in _PARENS.finditer(text or ""):
        short = match.group(1).strip()
        if not _valid_short(short) or short in found:
            continue
        long = _long_form(text[: match.start()], short)
        if long:
            found[short] = long
    return found


def _valid_short(short: str) -> bool:
    if not 2 <= len(short) <= 10 or any(char.isspace() for char in short):
        return False
    if not short[0].isalpha():
        return False
    return sum(char.isalpha() for char in short) >= 2


def _long_form(before: str, short: str) -> str | None:
    words = before.rstrip().split()
    if not words:
        return None
    window = min(len(short) + 5, len(short) * 2)
    candidate = " ".join(words[-window:])
    start = _match_start(short, candidate)
    if start is None:
        return None
    form = candidate[start:].strip(" \t,;:.")
    if len(form.replace(" ", "")) <= len(short):
        return None
    return form or None


def _match_start(short: str, long: str) -> int | None:
    """Index in `long` where `short` matches, walking backward.

    The first character of the short form must land on a word boundary.
    """
    short_index = len(short) - 1
    long_index = len(long) - 1
    while short_index >= 0:
        char = short[short_index]
        if not char.isalnum():
            short_index -= 1
            continue
        char = char.lower()
        while long_index >= 0 and long[long_index].lower() != char:
            long_index -= 1
        if long_index < 0:
            return None
        short_index -= 1
        long_index -= 1
    start = long_index + 1
    if start >= len(long):
        return None
    if start > 0 and long[start - 1].isalnum():
        return None
    return start
