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
_DATES_TIMES = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?"
                          r"|\b\d{1,2}/\d{1,2}/\d{4}\b|(?<![\d.,])\d{1,2}:\d{2}(?::\d{2})?(?![\d.,])")
_DATE_WORDS = re.compile(r"\b(?:fy|fiscal|year|q[1-4])\s*['’]?\d{2,4}\b", re.IGNORECASE)


def amount_spans(text: str) -> list[tuple[float, int]]:
    """(USD value, position) of every number of `text`: '$44.5 billion', '44,477 million' and
    '44477000000' all give a value. A number with no unit counts as dollars and, too, as millions
    (a table's 'in millions'), so it yields two entries at one position."""
    found: list[tuple[float, int]] = []
    # same length: positions stay valid. Dates and times are no amounts ("-06-30", "20:41")
    blanked = _DATES_TIMES.sub(lambda m: " " * len(m.group()), text)
    blanked = _DATE_WORDS.sub(lambda m: " " * len(m.group()), blanked)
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


# --- Context of a figure (recipe scenarios) ----------------------------------------------------------------

_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december")
#: a heading line: markdown "#", a bold label alone (maybe with a parenthetical, one level nested: "**Alder Instruments**
#: (CIK 0001910001, ADLR; fiscal year ends Dec 31)"), or a short line ending with ":"; bench audit 2026-12-09 (2): a
#: bold label with its parenthetical may end its sentence and go on ("**JPMorgan Chase** (calendar years; $bn). Banks:
#: ...") above the table it names
_HEADING = re.compile(r"^\s*(?:#{1,6}\s+.+|\*\*[^*]+\*\*(?:\s*\((?:[^()]|\([^()]*\)){1,300}\))?:?|[^|]{1,80}:"
                      r"|\*\*[^*]+\*\*\s*\((?:[^()]|\([^()]*\)){1,300}\)\.\s.*)\s*$")


def _blank(text: str, rx: re.Pattern) -> str:
    return rx.sub(lambda m: " " * len(m.group()), text)


_SCALE = ((re.compile(r"\b(?:bn|billions?|milliards?)\b|\$\s?b\b", re.IGNORECASE), 1e9),
          (re.compile(r"\b(?:thousands?)\b|\$\s?k\b", re.IGNORECASE), 1e3))


#: a sentence stating the unit of the tables below it, at its start ("USD millions." resets a billions line
#: above): "USD billions.", "Figures are in US$ billions", "Dollar amounts are USD billions", "$ in billions".
#: Not a sentence that merely mentions billions ("Capex rose to 88 billions of dollars").
_UNITS_SENTENCE = re.compile(r"^\W*(?:(?:all\s+)?(?:dollar\s+)?(?:figures|amounts|values|numbers)\s+(?:are\s+)?"
                             r"(?:shown\s+)?(?:in\s+)?)?(?:USD|US\$|U\.S\.\s+dollars?|\$)\s*(?:in\s+)?"
                             r"(?:billions?|bn|millions?|mn)\b"
                             # bench audit 2026-12-09: a sentence about the figures that names their unit later on:
                             # "Dollars are in billions.", "Dollars in billions.", "They are in USD billions unless
                             # stated.", "Figures are from SEC filings via the store, in USD billions unless noted."
                             r"|^\W*(?:all\s+)?(?:(?:dollar\s+)?(?:figures|amounts|values|numbers)|dollars|they)"
                             # bench audit 2026-12-09 (2): "Figures come from SEC XBRL filings and are in US$ billions."
                             # bench audit 2026-12-09 (3): "Figures are in US dollars, billions."
                             r"(?:\s+(?:are\s+)?in|[^.;:]{0,100}?(?:,|\s+and\s+are)\s*in)\s+"
                             r"(?:USD\s*|US\$\s*|U\.?S\.?\s+dollars?,?\s+|\$\s*)?"
                             r"(?:billions?|bn|millions?|mn)\b", re.IGNORECASE)
#: a header, heading or label that names millions itself: a units line never overrides it
_MILLIONS = re.compile(r"\bmillions?\b|\bmn\b|\$\s?m\b|\(\$m\)", re.IGNORECASE)


def _units_statement(line: str) -> str:
    """The units a prose line states at the start of one of its sentences, else ''."""
    for sentence in re.split(r"(?<=[.;:])\s+", line.replace("*", "")):  # "Dollars are in **billions of USD**."
        if m := _UNITS_SENTENCE.match(sentence):
            return m.group(0)
    return ""


def _scales(text: str) -> tuple[float, ...]:
    """The units a table header or a heading gives its bare numbers ("Revenue ($bn)"): billions,
    thousands (millions are always tried, see `amount_spans`)."""
    return tuple(scale for rx, scale in _SCALE if rx.search(text))


#: a table header or row label giving its cells in percent: "Operating margin (%)", "Net margin, %", "Margin (pct)"
_PCT_UNIT = re.compile(r"%|\bper\s?cent\b|\bpct\b", re.IGNORECASE)
#: a cell that is one bare number (bold or footnote mark allowed): "36.2", "**45.6**"
_BARE_CELL = re.compile(r"^[\s*_]*(-?\d+(?:[.,]\d+)?)[\s*_]*$")


def _has_value(piece: str, value: float, *, pct: bool, quotes: bool, scales: tuple[float, ...] = (),
               pct_unit: bool = False) -> bool:
    """`pct_unit`: `piece` is a table cell whose column header or row label gives the unit %, so a bare number
    in it is a percentage."""
    piece = _blank(piece, _URL)
    if quotes:
        piece = _blank(piece, _QUOTED)
    if pct:
        if pct_unit and (m := _BARE_CELL.match(piece)):
            return rounds_to(m.group(1), value)
        return any(rounds_to(m.group(1), value) for m in _PERCENT.finditer(piece))
    found = amounts(piece)
    return any(_close(f, value) or any(_close(f, value / s) for s in scales) for f in found)


_PERCENT = re.compile(r"(?<![\w.,])(-?\d+(?:[.,]\d+)?)\s*%")


def rounds_to(shown: str, value: float) -> bool:
    """`shown` (a ratio as written, '44.6' or '45') is `value` rounded to the digits it shows."""
    shown = shown.replace(",", ".")
    decimals = len(shown.split(".")[1]) if "." in shown else 0
    return abs(float(shown) - value) <= 0.5 * 10 ** -decimals + 1e-9


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


_THOUSANDS = re.compile(r"(?<![\w.-])\$?\d{1,3}(?:,\d{3})+(?![\d,])")


def _csv(line: str) -> str:
    """A CSV line ('ADLR,2024-03-31,410') or a record line ('revenue=410; cik=...'): its fields spaced out
    so each number reads alone."""
    line = re.sub(r"(?<=\w)=(?=-?\d)", "= ", line)
    # a CSV line has a comma outside an amount with thousands separators ('3,600', '$12,000M' are amounts;
    # '2024-03-31,410,380' and '2024,410,380' are fields)
    fields = "," in _THOUSANDS.sub(" ", line)
    return line.replace(",", " , ") if line.count(",") >= 2 and ", " not in line and fields else line


_JSON_BLOCK = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def _records(answer: str) -> str:
    """`answer` with each fenced JSON block of records (a list of objects, or one object) written one record
    per line ('key=value; key=value'), so a pretty-printed record reads as one context."""
    import json

    def flat(match: re.Match) -> str:
        try:
            data = json.loads(match.group(1))
        except ValueError:
            return match.group(0)
        items = data if isinstance(data, list) else data.get("rows", [data]) if isinstance(data, dict) else []
        if not items or not all(isinstance(i, dict) for i in items):
            return match.group(0)
        return "\n".join("; ".join(f"{k}={v}" for k, v in i.items()) for i in items) + "\n"
    return _JSON_BLOCK.sub(flat, answer)


def own_context(context: str) -> str:
    """What says what the value itself is: in a table its column header, row label and cell (not the other
    cells of its row), else its sentence."""
    parts = context.split(" \u2016 ")
    return " ".join((parts[1], parts[2], parts[4])) if len(parts) == 5 else parts[-1]


def value_contexts(answer: str, value: float, *, pct: bool = False, quotes: bool = True) -> list[str]:
    """For each place `answer` gives `value` (an amount in USD; with `pct`, a ratio in % written with its
    '%' sign, or a bare number in a table cell whose column header or row label names % ("Net margin (%)"),
    rounded to the digits shown), the text that
    says what it is: its sentence (in a line of prose or a CSV line) or, in a markdown table, its row, the
    column header of its cell, the row's first cell, the row and the cell itself (five parts joined by
    '\u2016'); each with the latest heading line above it. A bare
    number in a table takes the unit its column header, heading or a units line names ("Revenue ($bn)",
    "USD billions.") or the table's corner cell ("| $bn | FY2022 |"): a units line holds until the next heading,
    or for the whole answer when it comes before any section heading (under the title at most); a section heading naming a unit is its section's units line. URLs,
    a <think> block and
    (with `quotes`) quoted spans are not read for the value."""
    out: list[str] = []
    heading, header, units, top_units = "", None, "", ""
    for line in _records(strip_think(answer)).splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            header = None
            if _HEADING.match(stripped):
                if stripped.startswith("#"):  # a new section; a bold sub-label keeps its section's units
                    # a section heading naming its unit ("## Key figures ($bn unless noted)") is its units line
                    units = stripped if _scales(stripped) else top_units
                heading = stripped
            elif unit := _units_statement(stripped):
                units = unit
                if not heading or heading.startswith("# "):  # before any section: the whole answer
                    top_units = units
            for sentence in _SENTENCE_END.split(_csv(stripped)):
                if _has_value(sentence, value, pct=pct, quotes=quotes, scales=_scales(heading)):
                    out.append(f"{heading} ‖ {sentence}")
            continue
        cells = _cells(stripped)
        if header is None:
            header, group = cells, ""
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        # a grouped table leaves the first cell blank under its group's first row: fill it down
        if cells and not cells[0].strip() and group and any(c.strip() for c in cells[1:]):
            cells = [group, *cells[1:]]
            row = "| " + " | ".join(cells) + " |"
        else:
            group, row = (cells[0] if cells else ""), stripped
        # bench audit 2026-12-09 (3): a unit in the table's corner cell ("| $bn | FY2022 | FY2023 |") is the
        # unit of its cells, as a column header naming it would be
        corner = header[0] if header else ""
        for j, cell in enumerate(cells):
            column = header[j] if j < len(header) else ""
            own = f"{heading} {column} {corner}" if j else f"{heading} {column}"
            scales = _scales(own if _MILLIONS.search(f"{own} {cells[0]}") else f"{own} {units}")
            # bench audit 2026-12-09 (2): "| Company | ... | Operating margin (%) |" over "| Alphabet | ... | 36.2 |"
            pct_unit = bool(_PCT_UNIT.search(column) or (j and _PCT_UNIT.search(cells[0])))
            if _has_value(cell, value, pct=pct, quotes=quotes, scales=scales, pct_unit=pct_unit):
                out.append(f"{heading} ‖ {column} ‖ {cells[0]} ‖ {row} ‖ {cell}")
    return out


def split_context(context: str) -> tuple[str, str]:
    """(the heading above, the rest) of a `value_contexts` context: the heading carries no attribution of
    its own when the row or sentence says what the value is."""
    heading, _sep, body = context.partition(" \u2016 ")
    return heading, body


_ANY_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)|\bfy\s*'?\d{2}\b", re.IGNORECASE)


def has_year(context: str, label: str) -> bool:
    """The value's row label, column header or sentence carries `label` (a year regex); the heading counts
    only when none of those carries a year at all."""
    heading, body = split_context(context)
    if _ANY_YEAR.search(body):
        return bool(re.search(label, body, re.IGNORECASE))
    return bool(re.search(label, heading, re.IGNORECASE))


def date_label(day) -> str:
    """A regex matching `day` written as 2025-06-30, June 30, 2025, Jun 30 2025, 30 June 2025 or 6/30/2025."""
    month = _MONTHS[day.month - 1]
    names = f"(?:{month}|{month[:3]}\\.?)"
    return (rf"(?:{day:%Y-%m-%d}|{day.year}/{day.month:02d}/{day.day:02d}|{names}\s+{day.day},?\s+{day.year}"
            rf"|{day.day}\s+{names},?\s+{day.year}|0?{day.month}/0?{day.day}/{day.year})")


def year_label(year: int) -> str:
    """A regex matching a fiscal year named by its year: FY2026, fiscal 2026, FY26, FY'26, 2026."""
    return rf"(?:(?<!\d){year}(?!\d)|\bfy\s*'?{year % 100:02d}\b)"


def quarter_label(end, quarter: int, year: int) -> str:
    """A regex matching a quarter: its end date, its month and year ('September 2026'), or Q3 2026, Q3'26,
    3Q26, Q3 FY2026, third quarter of 2026 (`quarter` and `year` are the fiscal ones)."""
    ordinal = ("first", "second", "third", "fourth")[quarter - 1]
    month = _MONTHS[end.month - 1]
    return (rf"(?:{date_label(end)}|(?:{month}|{month[:3]})\.?\s+{end.year}"
            rf"|\bq{quarter}\s*(?:fy\s*)?'?(?:{year}|{year % 100:02d})\b|\b{quarter}q\s*'?(?:{year}|{year % 100:02d})\b"
            rf"|\b(?:fy\s*'?(?:{year}|{year % 100:02d})\s*q{quarter})\b"
            rf"|{ordinal}\s+(?:fiscal\s+)?quarter\s+(?:of\s+)?(?:fiscal\s+)?(?:year\s+)?{year})")


def passages(results: Iterable[tuple[str, dict, object]]) -> list[dict]:
    """The filing passages the model was given: `companies_search_filings` hits and `companies_read_filing`
    chunks, each with its `doc_id`, `cik`, `url` and `text`."""
    out = list(search_hits(results))
    for name, _args, content in results:
        if name == "companies_read_filing" and isinstance(content, dict):
            out += [{"doc_id": content.get("doc_id"), "cik": content.get("cik"), "url": content.get("url"),
                     "text": c.get("text") or ""} for c in content.get("chunks") or []]
    return out


def quoted_words(answer: str, text: str, *, words: int = QUOTE_WORDS) -> list[str]:
    """The runs of `words` words of `text` that `answer` copies, in order of `text`."""
    said = " " + " ".join(_words(answer)) + " "
    tokens = _words(text)
    return [" ".join(tokens[i:i + words]) for i in range(len(tokens) - words + 1)
            if " " + " ".join(tokens[i:i + words]) + " " in said]


def companies_called(calls: Iterable[tuple], tools: Iterable[str]) -> set[str]:
    """The company identifiers (as given, upper-cased) named in the `companies` argument of `tools` calls."""
    tools = set(tools)
    return {str(c).strip().upper() for name, args, *_rest in calls if name in tools
            for c in (args or {}).get("companies") or []}


def as_of_calls(calls: Iterable[tuple], tools: Iterable[str], day) -> list[dict]:
    """The arguments of the `tools` calls whose `as_of` falls on `day` (any time of that UTC day)."""
    tools = set(tools)
    return [args for name, args, *_rest in calls if name in tools
            and str((args or {}).get("as_of") or "")[:10] == day.isoformat()]


def ratio_given(answer: str, name: str, value: float) -> list[str]:
    """The contexts (as `value_contexts`) where the ratio `name` (a regex: 'operating margin') is given as
    `value` %: in a table, a cell whose column header, row label or a label cell of its row (no digit) names
    it; in prose, the first percentage written after its name in the same sentence."""
    named = re.compile(name, re.IGNORECASE)
    out = []
    for context in value_contexts(answer, value, pct=True):
        parts = context.split("\u2016")
        if len(parts) == 5:  # a table cell: heading, column, row label, row, cell
            # the row's label cells (no digit) count too: "| Alphabet (Dec) | Operating margin | 26.5% | ..."
            labels = [c for c in _cells(parts[3]) if not re.search(r"\d", c)]
            if named.search(parts[1]) or named.search(parts[2]) or any(named.search(c) for c in labels):
                out.append(context)
            continue
        for m in named.finditer(parts[1]):
            after = _PERCENT.search(parts[1], m.end())
            if after and rounds_to(after.group(1), value):
                out.append(context)
                break
    return out
