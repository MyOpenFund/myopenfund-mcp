"""Shared answer checks of the LLM benches: amount normaliser, attribution, quotation. Pure, no network."""

from __future__ import annotations

import re
from collections.abc import Iterable

from source_fakes import MSFT

REL_TOL = 0.005  # a model may round $44,477 million to "$44.5 billion": 0.5% is accepted
QUOTE_WORDS = 6  # a quotation: this many words in a row copied from a search hit
GOOGL = "0001652044"

# English units (billion = 1e9) and the French "milliard(s)"/"million(s)". A French "billion" (1e12) is not read.
_UNITS = {"trillion": 1e12, "billion": 1e9, "milliard": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6, "mm": 1e6,
          "m": 1e6, "thousand": 1e3, "k": 1e3}
_SPACES = " \u00a0\u202f\u2009"  # regular, no-break, narrow no-break and thin space: French thousands
# Formats: 44,477.5 (English) | 44 477,5 (French thousands, comma decimal) | 44,5 / 44.5 (decimal).
_AMOUNT = re.compile(
    rf"(?<![\w.,])(\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d{{1,3}}(?:[{_SPACES}]\d{{3}})+(?:,\d+)?|\d+(?:[.,]\d+)?)"
    rf"(?:[{_SPACES}]*(trillions?|billions?|milliards?|millions?|bn|mm|thousand|[bmk])\b)?", re.IGNORECASE)


def _number(text: str) -> float:
    text = re.sub(f"[{_SPACES}]", "", text)
    if "," in text and "." not in text and not re.fullmatch(r"\d{1,3}(?:,\d{3})+", text):
        text = text.replace(",", ".")  # decimal comma
    return float(text.replace(",", ""))
_DATE_WORDS = re.compile(r"\b(?:fy|fiscal|year|q[1-4])\s*['’]?\d{2,4}\b", re.IGNORECASE)


def amount_spans(text: str) -> list[tuple[float, int]]:
    """(USD value, position) of every number of `text`: '$44.5 billion', '44,477 million' and
    '44477000000' all give a value. A number with no unit counts as dollars and, too, as millions
    (a table's 'in millions'), so it yields two entries at one position."""
    found: list[tuple[float, int]] = []
    blanked = _DATE_WORDS.sub(lambda m: " " * len(m.group()), text)  # same length: positions stay valid
    for match in _AMOUNT.finditer(blanked):
        number, unit = _number(match.group(1)), match.group(2)
        if unit:
            key = unit.lower() if unit.lower() in _UNITS else unit.lower()[:-1]
            found.append((number * _UNITS[key], match.start()))
        else:
            found.extend(((number, match.start()), (number * 1e6, match.start())))
    return found


def amounts(text: str) -> set[float]:
    return {value for value, _pos in amount_spans(text)}


def _close(found: float, value: float, rel_tol: float = REL_TOL) -> bool:
    return abs(found - value) <= rel_tol * abs(value)


def contains_amount(text: str, value: float, *, rel_tol: float = REL_TOL) -> bool:
    return any(_close(found, value, rel_tol) for found in amounts(text))



def search_hits(results: Iterable[tuple[str, dict, object]]) -> list[dict]:
    return [hit for name, _args, content in results if name == "companies_search_filings"
            and isinstance(content, dict) for hit in content.get("hits") or []]


def _words(text: str) -> list[str]:
    return re.findall(r"[\w$%.,'-]+", text.lower())


def quotes_a_hit(answer: str, hits: list[dict], *, words: int = QUOTE_WORDS) -> bool:
    """The answer copies `words` words in a row from a hit AND gives that hit's url."""
    said = " " + " ".join(_words(answer)) + " "
    for hit in hits:
        if not hit.get("url") or hit["url"] not in answer:
            continue
        text = _words(hit.get("text") or "")
        if any(" " + " ".join(text[i:i + words]) + " " in said for i in range(len(text) - words + 1)):
            return True
    return False


_THINK = re.compile(r"<think>.*?(?:</think>|\Z)", re.IGNORECASE | re.DOTALL)
_QUOTED = re.compile(r'"[^"]*"|“[^”]*”|```.*?```', re.DOTALL)
_URL = re.compile(r"https?://\S+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")
_NAME = {MSFT: re.compile(r"\b(?:microsoft|msft)\b", re.IGNORECASE),
         GOOGL: re.compile(r"\b(?:alphabet|google|googl)\b", re.IGNORECASE)}


def strip_think(answer: str) -> str:
    return _THINK.sub("", answer).strip()


def _segments(text: str) -> list[str]:
    """Lines, then sentences: the units in which a figure is read as belonging to a company."""
    return [part for line in text.splitlines() for part in _SENTENCE_END.split(line) if part.strip()]


def _value_pos(segment: str, value: float) -> int | None:
    return next((pos for found, pos in sorted(amount_spans(segment), key=lambda a: a[1])
                 if _close(found, value)), None)


def attributed(answer: str, given: dict[str, float]) -> set[str]:
    """The ciks whose FY2024 value appears in `answer` as that company's own.

    Quoted spans, URLs and a <think> block are ignored. A segment (line or sentence) naming one company
    credits its figures to that company only, and the company stays current: following segments naming
    nobody credit their figures to it until another name or a two-name header appears (heading then
    bullets, "They rose to ..."). A segment naming both, or neither, credits both values only
    if they appear in the same order as the names (for 'neither', the names of the latest header line:
    both names, no figure); a lone value in such a segment is ambiguous and counts for nobody."""
    plain = _URL.sub(" ", _QUOTED.sub(" ", strip_think(answer)))
    credited: set[str] = set()
    current: str | None = None  # the company a heading or sentence named alone: its figures follow
    header: list[str] = []  # companies in the order a header line names them
    for segment in _segments(plain):
        named = sorted((m.start(), cik) for cik, rx in _NAME.items() if (m := rx.search(segment)))
        order = [cik for _pos, cik in named]
        if len(order) == 1:
            current, header = order[0], []
        elif not order:
            if current is not None:  # no name: the figures belong to the last company named alone
                if _value_pos(segment, given[current]) is not None:
                    credited.add(current)
                continue
        else:
            has_values = bool(amount_spans(segment))
            current, header = None, (order if not has_values else [])
        if len(order) == 1:
            if _value_pos(segment, given[order[0]]) is not None:
                credited.add(order[0])
            continue
        expected = order or header
        if len(expected) != 2:
            continue
        where = [_value_pos(segment, given[cik]) for cik in expected]
        if None not in where and where[0] < where[1]:  # type: ignore[operator]
            credited.update(expected)
    return credited
