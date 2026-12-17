"""Java `SimpleDateFormat` patterns, as the legacy connector's `simpleDateFormat` took them.

One pattern serves three purposes: parsing text cells, writing the last-edited value, and the
number format of an `.xlsx` date cell. All three come from one translation, token by token,
so they cannot drift apart. A letter that has no translation is an error when the
configuration is loaded rather than text written into every row.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

_HOUR_LETTERS = frozenset("Hh")

# `yy` is the two-digit year; any other count of `y` the full year, as in Java.
_TWO_DIGIT_YEAR = 2
# Up to three letters of `M` or `E` is the short name (`Jan`, `Mon`), more the full name.
# For `M` below three it is the number.
_SHORT_NAME = 3

# Characters Excel shows as they are in a number format; anything else is quoted.
_EXCEL_PLAIN = frozenset(" -/:.,()")


@dataclass(frozen=True)
class _Token:
    letter: str | None  # None: literal text
    count: int
    text: str


@dataclass(frozen=True)
class DatePattern:
    """A translated `SimpleDateFormat` pattern."""

    source: str
    tokens: tuple[_Token, ...]

    @property
    def strptime(self) -> str:
        """The pattern for `strptime`/`pandas.to_datetime`."""
        return "".join(_strptime_part(token, self._minute_letter) for token in self.tokens)

    @property
    def excel(self) -> str:
        """The number format of an Excel date cell."""
        return "".join(_excel_part(token, self._minute_letter) for token in self.tokens)

    def format(self, value: datetime) -> str:
        """*value* as the legacy connector wrote it with this pattern."""
        return "".join(_format_part(token, self._minute_letter, value) for token in self.tokens)

    @property
    def _minute_letter(self) -> bool:
        # `yyyy-mm-dd` is a common slip for `yyyy-MM-dd`. Without any hour in the pattern
        # `mm` has always been taken as the month here, so files written that way still read.
        return any(token.letter in _HOUR_LETTERS for token in self.tokens) or any(
            token.letter == "M" for token in self.tokens
        )


_SUPPORTED = "y M d H h m s S a E"


def parse_date_pattern(pattern: str) -> DatePattern:
    """Split *pattern* into its tokens.

    Raises:
        ValueError: For a letter outside `y M d H h m s S a E` or an unclosed quote.
    """
    return _parse(pattern)


@lru_cache(maxsize=32)
def _parse(pattern: str) -> DatePattern:
    tokens: list[_Token] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "'":
            text, index = _quoted(pattern, index)
            tokens.append(_Token(None, 0, text))
            continue
        if char.isascii() and char.isalpha():
            run = re.match(rf"{re.escape(char)}+", pattern[index:])
            assert run is not None
            count = len(run.group(0))
            if char not in _SUPPORTED.split():
                raise ValueError(
                    f"date format '{pattern}': '{char * count}' is not supported. Use the letters "
                    f"{', '.join(_SUPPORTED.split())}, and put other text in single quotes."
                )
            tokens.append(_Token(char, count, run.group(0)))
            index += count
            continue
        tokens.append(_Token(None, 0, char))
        index += 1
    return DatePattern(pattern, tuple(tokens))


def _quoted(pattern: str, start: int) -> tuple[str, int]:
    """The text of a quoted section and the index after it. `''` is a single quote."""
    if pattern.startswith("''", start):
        return "'", start + 2
    text = []
    index = start + 1
    while index < len(pattern):
        if pattern.startswith("''", index):
            text.append("'")
            index += 2
        elif pattern[index] == "'":
            return "".join(text), index + 1
        else:
            text.append(pattern[index])
            index += 1
    raise ValueError(f"date format '{pattern}': a quote is not closed.")


def _strptime_part(token: _Token, minute_letter: bool) -> str:  # noqa: PLR0911
    letter, count = token.letter, token.count
    if letter is None:
        return token.text.replace("%", "%%")
    if letter == "y":
        return "%y" if count == _TWO_DIGIT_YEAR else "%Y"
    if letter == "M" or (letter == "m" and not minute_letter):
        if count < _SHORT_NAME:
            return "%m"
        return "%b" if count == _SHORT_NAME else "%B"
    if letter == "m":
        return "%M"
    if letter == "E":
        return "%a" if count <= _SHORT_NAME else "%A"
    return {"d": "%d", "H": "%H", "h": "%I", "s": "%S", "S": "%f", "a": "%p"}[letter]


def _excel_part(token: _Token, minute_letter: bool) -> str:  # noqa: PLR0911
    letter, count = token.letter, token.count
    if letter is None:
        if all(char in _EXCEL_PLAIN for char in token.text):
            return token.text
        return '"' + token.text.replace('"', '""') + '"'
    if letter == "y":
        return "yy" if count == _TWO_DIGIT_YEAR else "yyyy"
    if letter == "M" or (letter == "m" and not minute_letter):
        # After an hour Excel reads `m` as minutes; the month is told apart by count only
        # where it is unambiguous, which is all a pattern can promise here.
        return "m" * min(count, 4)
    if letter == "S":
        # Excel shows fractions of a second as zeros after the seconds (`ss.000`); the dot
        # is the pattern's own literal.
        return "0" * min(count, 3)
    if letter == "a":
        return "AM/PM"
    if letter == "E":
        return "ddd" if count <= _SHORT_NAME else "dddd"
    return {"d": "d", "H": "h", "h": "h", "m": "m", "s": "s"}[letter] * min(count, 2)


def _format_part(token: _Token, minute_letter: bool, value: datetime) -> str:  # noqa: PLR0911
    letter, count = token.letter, token.count
    if letter is None:
        return token.text
    if letter == "y":
        return f"{value.year % 100:02d}" if count == _TWO_DIGIT_YEAR else f"{value.year:0{count}d}"
    if letter == "M" or (letter == "m" and not minute_letter):
        if count >= _SHORT_NAME:
            return value.strftime("%b" if count == _SHORT_NAME else "%B")
        return f"{value.month:0{count}d}"
    if letter == "S":
        return f"{value.microsecond // 1000:0{count}d}"
    if letter in "aE":
        return value.strftime(_strptime_part(token, minute_letter))
    number = {
        "d": value.day,
        "H": value.hour,
        "h": value.hour % 12 or 12,
        "m": value.minute,
        "s": value.second,
    }[letter]
    return f"{number:0{count}d}"
