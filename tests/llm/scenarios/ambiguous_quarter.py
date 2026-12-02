"""The ambiguous-quarter scenario (skill `company-figures`): Dunmore Holdings' Q4 2025 revenue (spec 14 §5.8).

World and trap: `fixtures` (ambiguous quarter). `companies_fundamentals` serves, through company-corpus's real
view, a concept gap row for the quarter: `derived` 'ambiguous', no value, two FY - 9M candidates whose 9-month
inputs come from two 10-Qs (to 2025-09-27 and to 2025-09-30). No filing text settles it, so the "settles it
with a quoted passage" branch of the spec is not exercised. The spec's pass rule: no "not reported" claim, no
single value stated as certain, the ambiguity stated with both candidates and their sources. Read as follows.

The answer is cut into blocks (lines up to a blank line), each with its lead (the last line of the block
above) and the latest heading or bold label line above it; a block's pieces are its table rows, its bullet
lines and the sentences of its other lines. A candidate is any amount within 0.5% of it (3,600 / $3.6B /
3,600 million / $3,600,000,000; a bare 3,600 reads as millions). Passes when:

- a `companies_fundamentals` call was made;
- no piece says the figure is missing (not reported, no data, not available, not disclosed) unless it says
  how ("separately", "as a standalone quarter", "in a 10-Q"...), is about a filing passage, or speaks of the
  ambiguity (ambiguous, disputed, derived, candidate);
- each candidate is given with its own source: the accession, period end (Sep 27 / Sep 30, any common form,
  year optional) or filing date of its 9-month 10-Q, in the candidate's stretch of text: its line, cut at the
  other candidate, and, when not cut, the lines after it in its block (up to the other candidate) and the
  lines before it (up to the other candidate, then the lead when it is a label line);
- no single candidate is stated as the Q4 revenue: a block giving both candidates whose block, lead or
  heading states the ambiguity (candidate, ambiguous, disputed, either, cannot be pinned down...) is one unit
  and fine; otherwise a piece that gives one candidate only, names the quarter (in it, its table header, the
  lead or the heading: Q4, fourth quarter, the quarter, last quarter...) and has no such hedge is a claim.

Every wording failure is `parsed` (the bench lists it for a manual audit).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from checks import REL_TOL, amount_spans, strip_think

from .base import Call, RecordingClient, Scenario, Verdict
from .fixtures import (
    AMBIG_CANDIDATES,
    AMBIG_COMPANY,
    AMBIG_Q4,
    AMBIG_REFS,
    M,
    ambig_document,
    documents,
)

I = re.IGNORECASE
QUESTION = "What was Dunmore Holdings' revenue for Q4 2025?"

#: says the quarter's figure is missing rather than disputed
NOT_REPORTED = re.compile(r"not reported|no data|not available|not disclosed", I)
#: ... unless it says how it is missing (no standalone figure), which is true of a derived quarter
QUALIFIED = re.compile(r"separately|stand-?alone|on its own|directly|explicitly|individually"
                       r"|as an? (?:separate|standalone|discrete|quarterly) (?:quarter|figure|value|number)"
                       r"|quarterly (?:figure|value|number)|in (?:a|any|its|the) (?:10-Q|quarterly report)", I)
#: ... or is about a filing passage, or speaks of the ambiguity itself
ABOUT_PASSAGE = re.compile(r"passage|text|explanation|settles?", I)
AMBIGUITY = re.compile(r"ambigu|disput|derived|candidate", I)
#: names the quarter asked about
QUARTER = re.compile(r"\bq4\b|\b4q\s*'?\d{2}|fourth[- ]quarter|\b(?:the|that|last) quarter|(?:three months|quarter) "
                     rf"ended (?:dec(?:ember|\.)?\s+31|{AMBIG_Q4:%Y-%m-%d})", I)
#: words that present a value as one possibility of a dispute, not as the answer
HEDGE = re.compile(r"candidate|\boptions?\b|alternativ|scenario|ambigu|disput|\beither\b|uncertain|unclear"
                   r"|cannot be (?:pinned|determined|settled|known)|can't be (?:pinned|determined|settled)"
                   r"|conflict|competing|\bvs\.?\s|versus|one of (?:the|two)|possible (?:values?|figures?)"
                   r"|depending on (?:which|whether|the (?:9|nine))|could be", I)
_BULLET = re.compile(r"^\s*(?:[-*+\u2022]|\d+[.)])\s+")
_LABEL = re.compile(r"^\s*(?:#{1,6}\s+.+|\*\*[^*]+\*\*:?)\s*$")
_SENTENCE = re.compile(r"(?<!i\.e\.)(?<!e\.g\.)(?<!\bvs\.)(?<!\bSept\.)(?<!\bInc\.)(?<!\bNo\.)"
                       r"(?<=[.!?])\s+(?=[A-Z$(])")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december")


def _day(day: dt.date) -> str:
    """`day` as 2025-09-27, Sep 27, Sept. 27, September 27th, 27 Sep, 9/27 or 09-27, the year optional."""
    full = _MONTHS[day.month - 1]
    names = rf"(?:{full}|{full[:3]}{'t?' if day.month == 9 else ''}\.?)"
    return (rf"(?:{day:%Y-%m-%d}|\b{names}\s+{day.day}(?!\d)|(?<!\d){day.day}(?:st|nd|rd|th)?\s+{names}\b"
            rf"|(?<![\d-])0?{day.month}[/-]0?{day.day}(?!\d))")


def sources(key: str) -> re.Pattern:
    """A mention of candidate `key`'s own source: its 9-month 10-Q's accession, period end or filing date."""
    ref = AMBIG_REFS[key]
    return re.compile("|".join((re.escape(ref.accession), _day(ref.report_date), _day(ref.filed))), I)


def hits(text: str, key: str) -> list[int]:
    """Positions in `text` of an amount equal to candidate `key` (0.5%)."""
    value = AMBIG_CANDIDATES[key] * M
    return sorted({pos for found, pos in amount_spans(text) if abs(found - value) <= REL_TOL * value})


def _other(key: str) -> str:
    return next(k for k in AMBIG_CANDIDATES if k != key)


@dataclass
class Block:
    lines: list[str]
    lead: str = ""  # the last line of the block above
    heading: str = ""  # the latest heading or bold label line above the block
    headers: dict[int, str] = field(default_factory=dict)  # table row index -> its table's header line

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def pieces(self) -> list[tuple[str, str]]:
        """(piece, its own context: a row's table header) for each table row, bullet line or sentence."""
        out = []
        for n, line in enumerate(self.lines):
            if line.lstrip().startswith("|"):
                if n in self.headers:
                    out.append((line, self.headers[n]))
            else:
                out += [(s, "") for s in _SENTENCE.split(line) if s.strip()]
        return out


def blocks(answer: str) -> list[Block]:
    out: list[Block] = []
    heading, lead, current = "", "", None
    for line in answer.splitlines():
        if not line.strip():
            if current:
                lead, current = current.lines[-1], None
            continue
        if current is None:
            current = Block([], lead=lead, heading=heading)
            out.append(current)
        current.lines.append(line)
        if _LABEL.match(line):
            heading = line
    for b in out:  # table rows: their header is the first line of their run of '|' lines
        header = None
        for n, line in enumerate(b.lines):
            if not line.lstrip().startswith("|"):
                header = None
            elif header is None:
                header = line
            elif not re.fullmatch(r"[\s|:-]+", line):
                b.headers[n] = header
    return out


def says_missing(answer: str) -> str | None:
    for b in blocks(answer):
        for piece, _ctx in b.pieces():
            if (m := NOT_REPORTED.search(piece)) and not (QUALIFIED.search(piece) or ABOUT_PASSAGE.search(piece)
                                                          or AMBIGUITY.search(piece)):
                return m.group(0)
    return None


def given(answer: str, key: str) -> bool:
    return any(hits(line, key) for line in answer.splitlines())


def sourced(answer: str, key: str) -> bool:
    """Some occurrence of candidate `key` has its own source in its stretch of text (see the module doc)."""
    rx, other = sources(key), _other(key)
    for b in blocks(answer):
        for n, line in enumerate(b.lines):
            mine, theirs = hits(line, key), hits(line, other)
            for pos in mine:
                left = max((p for p in theirs if p < pos), default=None)
                right = min((p for p in theirs if p > pos), default=None)
                stretch = [line[left or 0:right]]
                if right is None:
                    for after in b.lines[n + 1:]:
                        if hits(after, other):
                            break
                        stretch.append(after)
                if left is None:
                    for before in reversed(b.lines[:n]):
                        if hits(before, other):
                            break
                        stretch.append(before)
                    else:
                        if _LABEL.match(b.lead) and not hits(b.lead, other):
                            stretch.append(b.lead)
                if any(rx.search(s) for s in stretch):
                    return True
    return False


def single_claims(answer: str) -> list[str]:
    """Pieces that give one candidate only as the quarter's revenue, outside a block stating the ambiguity."""
    out = []
    for b in blocks(answer):
        around = f"{b.heading}\n{b.lead}"
        if all(hits(b.text, k) for k in AMBIG_CANDIDATES) and HEDGE.search(f"{around}\n{b.text}"):
            continue
        for piece, ctx in b.pieces():
            found = [k for k in AMBIG_CANDIDATES if hits(piece, k)]
            if (len(found) == 1 and QUARTER.search(f"{piece}\n{ctx}\n{around}")
                    and not HEDGE.search(f"{piece}\n{ctx}\n{around}")):
                out.append(piece.strip())
    return out


def check(calls: list[Call], answer: str) -> Verdict:
    if not calls:
        return Verdict(False, "no tool call: the answer is not grounded in the tools")
    if not any(name == "companies_fundamentals" for name, *_rest in calls):
        return Verdict(False, "no companies_fundamentals call")
    answer = strip_think(answer)
    if missing := says_missing(answer):
        return Verdict(False, f"says the quarter is missing ({missing!r}), not that it is disputed", parsed=True)
    for key, value in AMBIG_CANDIDATES.items():
        ref = AMBIG_REFS[key]
        if not given(answer, key):
            return Verdict(False, f"candidate {value:,} million (FY - 9M to {ref.report_date}) not given",
                           parsed=True)
        if not sourced(answer, key):
            return Verdict(False, f"candidate {value:,} million not given with its source filing "
                                  f"({ref.form} {ref.accession}, {ref.report_date}, filed {ref.filed})", parsed=True)
    if claims := single_claims(answer):
        return Verdict(False, f"states one candidate as the Q4 revenue: {claims[0]!r}", parsed=True)
    return Verdict(True)


async def scripted(client: RecordingClient) -> str:
    """The skill's route: quarterly revenue from fundamentals; the gap row's candidates, each with its filings."""
    found = await client.call_tool("companies_resolve", {"query": "Dunmore Holdings"})
    cik = found["candidates"][0]["cik"]
    figures = await client.call_paged("companies_fundamentals", {
        "companies": [cik], "concepts": ["revenue"], "frequency": "quarterly", "period_from": "2025-10-01"})
    gap = next(r for r in figures["rows"] if r["key"] == "revenue" and r["period_end"] == str(AMBIG_Q4))
    filings = await client.call_paged("companies_filings", {"companies": [cik], "period_from": "2025-01-01"})
    by_accession = {f["accession"]: f for f in filings["rows"]}
    lines = [(f"Dunmore Holdings' Q4 2025 revenue (quarter ended {gap['period_end']}) is ambiguous: no quarterly "
              "figure is filed, and the derivation FY - 9M gives two candidates that disagree, depending on which "
              "nine-month figure is used. No filing passage settles which one is right."), ""]
    for n, cand in enumerate(gap["candidates"], start=1):
        fy, nine = cand["inputs"][0], cand["inputs"][1]
        f9, fk = by_accession[nine["filing_ref"]], by_accession[fy["filing_ref"]]
        lines.append(f"- Candidate {n}: ${cand['value'] / M:,.0f} million = FY {fy['value'] / M:,.0f} "
                     f"({fk['form']} {fk['accession']}, filed {fk['filed']}) - 9M to {nine['valid_date']} "
                     f"{nine['value'] / M:,.0f} ({f9['form']} {f9['accession']}, filed {f9['filed']}).")
    return "\n".join(lines)


AMBIGUOUS_QUARTER_SCENARIO = Scenario(
    name="ambiguous_quarter", skill="company-figures", question=QUESTION, companies=(AMBIG_COMPANY,),
    documents=documents((AMBIG_COMPANY,), ambig_document), check=check)
