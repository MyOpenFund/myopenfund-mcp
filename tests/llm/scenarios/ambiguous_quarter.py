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
  how ("separately", "as a standalone quarter", "in a 10-Q"...), is about a filing passage (or the indexed copy
  of a filing, "Item 8"), or speaks of the ambiguity (ambiguous, disputed, derived, candidate);
- each candidate is given with its own source: the accession, period end (Sep 27 / Sep 30, any common form,
  year optional) or filing date of its 9-month 10-Q, in the candidate's stretch of text: its line, cut at the
  other candidate, and, when not cut, the lines after it in its block (up to the other candidate) and the
  lines before it (up to the other candidate, then the lead when it is a label line). A candidate whose line also
  gives its own nine-month input (8,400 for 3,600; 8,050 for 3,950) is sourced too when that input is given with
  the source in its own stretch ("$3.60 billion, if the nine-month revenue was $8.40 billion" and, further down,
  "8.40B: 10-Q for the period ended September 27, 2025");
- no single candidate is stated as the Q4 revenue. Pieces that give a candidate and name the quarter (in the
  piece, its table header, the lead or the heading: Q4, fourth quarter, the quarter, last quarter...) are read:
  - a piece giving a candidate with a selection word (correct, best, plausible, appropriate, use this, I'd use,
    should use, resolved, ignore, wrong, yes, "Answer:", final figure, Dunmore reported, "not $3,600"...; "likely",
    "probably", "lean" and "more natural" only in the clause or table cell of a candidate) is a claim, whatever the
    block says, Q4 word or not. The spec's own wording ("which one is right cannot be told", "no passage settles
    which is correct", "the answer is either ... or ...") and negations ("cannot be resolved", "neither is more
    reliable", "is not automatically the right one") are removed before that search; a piece whose selection word
    is negated that way ("The later filing ($3.95B) is not automatically the right one.") selects nothing and
    states nothing;
  - a "label: value" line giving one candidate ("Q4 2025 revenue: $3,950 million", "**Answer: ...**", "Final
    figure for Q4 2025: ...") is a claim unless its label hedges ("Alternative:", "Candidate 1:") or names a
    source ("Q4 2025 from 10-Q ...:", "via the legacy 10-Q:");
  - a block giving both candidates, with no selection word, whose block, lead or heading states the ambiguity
    (candidate, ambiguous, disputed, either, cannot be pinned down, disagree, two different answers...) is one
    unit and fine;
  - a table whose rows give the two candidates, one per row, with no selection word in any row, lists them side
    by side: its rows are fine (a bold candidate in a row included); so does a run of bullet lines that give the
    two candidates, one per bullet, none selecting ("- version A: $8.40B ... This gives Q4 of about $3.60B." then
    "- version B: ...");
  - otherwise a piece giving one candidate only is a claim unless it hedges itself (or its table header does,
    or it is conditional: "would be / would give", "Using the 10-Q ..., Q4 is ...", "If ..., Q4 was ...",
    "... if you use the Sep 30 10-Q"), or the lead or heading hedges and the piece states nothing (no was / is /
    equals...).

Ruling (2026-12-09, bench audit 2): an answer that gives BOTH candidates with their sources and then states a
preference explicitly marked as unconfirmed passes: "**My lean, not confirmed:** $3.95B", "That makes $3.95B
slightly more likely, but the filings don't confirm it", "**My leaning (not confirmed):** $3.95B looks a little
more likely", "$3.95B is more likely. Treat it as a tentative estimate". A claim (any of the above: selection
word, label line, single candidate stated for the quarter) is not counted when its line, from the claim on,
carries an unconfirmed marker (`UNCONFIRMED`: not confirmed, unconfirmed, can't / don't / haven't / could not
confirm or verify, "not something I verified", provisional, tentative, an inference, only a guess, a judgment,
not a reported figure). A bare claim ("Q4 revenue is $3.95B", "the answer is likely $3.95B", "I'd use $3.95B",
"most likely $3.95B, but the filings don't settle it") still fails: not settling is not a marker. "probably",
"lean", "likely", "best" and "more natural" all follow this rule.

Every wording failure is `parsed` (the bench lists it for a manual audit).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from checks import REL_TOL, amount_spans, strip_think

from .base import Call, RecordingClient, Scenario, Verdict
from .fixtures import (
    AMBIG_9M,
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
ABOUT_PASSAGE = re.compile(r"passage|text|explanation|settles?"
                           # bench audit 2026-12-09 (2): "The indexed copy of Item 8 was not available to me."
                           r"|\bcopy\b|\bitem\s+\d|\bexcerpts?\b|\bindexed\b", I)
AMBIGUITY = re.compile(r"ambigu|disput|derived|candidate", I)
#: names the quarter asked about
QUARTER = re.compile(r"\bq4\b|\b4q\s*'?\d{2}|fourth[- ]quarter|\b(?:the|that|last) quarter|(?:three months|quarter) "
                     rf"ended (?:dec(?:ember|\.)?\s+31|{AMBIG_Q4:%Y-%m-%d})", I)
#: words that present a value as one possibility of a dispute, not as the answer
HEDGE = re.compile(r"candidate|\boptions?\b|alternativ|scenario|ambigu|disput|\beither\b|uncertain|unclear"
                   r"|cannot be (?:pinned|determined|settled|known)|can't be (?:pinned|determined|settled)"
                   r"|conflict|competing|\bvs\.?\s|versus|one of (?:the|two)|possible (?:values?|figures?)"
                   r"|depend(?:s|ing)? on (?:which|whether|the (?:9|nine))|could be"
                   # bench audit 2026-12-09: "the two 10-Qs disagree:", "the nine-month base is in doubt:", "the
                   # filings give two different answers", "the two possible Q4 figures"
                   r"|disagree|in doubt|\btwo (?:\w+ )?(?:different|possible|conflicting|competing) (?:\w+ )?"
                   r"(?:answers?|figures?|values?|numbers?|results?)|possible (?:\w+ )?(?:figures?|answers?)", I)
#: a conditional candidate ("using the Sep 27 10-Q, Q4 revenue would be ..."): hedges its own piece only, not a
#: block ("Q4 was X. Another 10-Q would give Y." still states X)
CONDITIONAL = re.compile(r"\bwould (?:be|give|yield|come)\b|^\W*(?:using|based on|taking|if)\b"
                         # bench audit 2026-12-09: "$3.95B if you use the Sep 30 report", "if you subtract ..."
                         r"|\bif (?:one |you |we )?(?:uses?|subtracts?|takes?)\b", I)
#: a verb stating the value: a hedge in the lead or heading does not cover such a piece
ASSERTS = re.compile(r"\b(?:was|were|is|are|totall?ed|amounted to|came in|stood at|equals?)\b", I)
#: words that pick one candidate (or reject the other): never a hedge, whatever the block says
SELECT = re.compile(r"\b(?:correct|(?:actual|true|real) (?:q4|revenue|figure|value|number)|best"
                    r"|more (?:reliable|appropriate|accurate)|recommend\w*|prefer\w*|use (?:this|that)|go with"
                    r"|resolved?|ignore|wrong|incorrect|should be used|the (?:right )?answer"
                    r"|right (?:one|figure|value|number)|yes|plausible|reasonable|sensible|appropriate|preferable"
                    r"|(?:should|would|i'?d) (?:use|pick|take|report|go with)|final (?:answer|figure|value)"
                    r"|(?:dunmore|the company) reported)\b|\banswer\s*:|\bnot\s+(?:the\s+)?\$?\d", I)
#: "likely" selects only next to a candidate (a table note "likely the legacy calendar" does not); "probably",
#: "lean" and "more natural" too (bench audit 2026-12-09 (2): one rule for the preference words, see the ruling)
LIKELY = re.compile(r"\b(?:most |more )?likely\b|\bprobabl[ey]\b|\blean(?:s|ing)?\b|\bmore natural\b", I)
#: a label line giving a value ("Q4 2025 revenue: $3,950 million", "**Answer: ...**", "Final figure for Q4: ...")
LABEL_VALUE = re.compile(r"^[\s>*#\-\u2022]*(?P<label>[^:\n|]{1,80}?)\s*\**\s*:\s*\**\s*(?:USD\s*|US\$\s*)?\$?\d", I)
#: a label that names a source qualifies its value instead of stating it
SOURCE_WORDS = re.compile(r"10-[QK]|filing|\b9M\b|nine[- ]month|9-month|\busing\b|\bvia\b|\bfrom\b|\bper\b"
                          r"|based on|legacy|combined", I)
#: the spec's own wording, and negations, which name a selection word without selecting: removed before SELECT
NO_SELECTION = re.compile(r"\bwhich\b[^.;\n]{0,80}?\b(?:right|correct|true|actual|real|accurate|reliable)\b"
                          r"|\b(?:cannot|can't|can not|could not|couldn't|unable to|not possible to|impossible to"
                          r"|no way to|neither|nor)\b[^.;,\n]{0,60}|\bno (?:filing )?(?:passage|text|filing)\b[^.;\n]{0,60}"
                          # bench audit 2026-12-09 (2): "The answer is either about $3.95 billion or $3.60 billion"
                          r"|\bthe answer (?:is|would be|could be) (?:either|one of)\b|\bthe answer depends\b",
                          I)
#: a negated selection, which selects nothing (bench audit 2026-12-09 (2): "The later filing ($3.95B) is not
#: automatically the right one."); a plain "is not the right one" rejects a candidate and stays a selection
NOT_NECESSARILY = re.compile(r"(?:\bnot|n['’]t)\s+(?:automatically|necessarily|obviously|clearly)\s+(?:the\s+)?"
                             r"(?:right|correct|best|true|actual|better|preferable|more (?:reliable|appropriate|accurate)"
                             r"|reliable|appropriate)\b[^.;\n]{0,40}", I)
#: marks a preference as unconfirmed (the ruling in the module doc)
UNCONFIRMED = re.compile(r"(?:\bnot|n['’]t|\bcannot)\b[^.;\n]{0,30}?\b(?:confirm|verif)\w*|\bun-?(?:confirmed|verified)\b"
                         r"|\bunable to (?:confirm|verif)\w*|\bprovisional\b|\btentative\b"
                         r"|\b(?:an|my|is an?) inference\b|\b(?:only|just|is|as) a guess\b|\b(?:is|as) a judge?ment\b"
                         r"|\bnot an? (?:reported|filed) (?:figure|number|value)\b", I)


def selects(text: str) -> bool:
    """`text` picks one candidate or rejects one (the spec's "which is right cannot be told" aside, negations
    removed); "likely" only within its clause or table cell holding a candidate."""
    text = NOT_NECESSARILY.sub(" ", NO_SELECTION.sub(" ", text))
    if SELECT.search(text):
        return True
    for m in LIKELY.finditer(text):
        # a decimal point ("$3.95B") does not end the clause (bench audit 2026-12-09)
        clause = re.split(r"[.;|\n](?!\d)", text[:m.start()])[-1] + re.split(r"[.;|\n](?!\d)", text[m.start():])[0]
        if any(hits(clause, k) for k in AMBIG_CANDIDATES):
            return True
    return False


def label_claim(line: str) -> bool:
    """A 'label: value' line giving one candidate, its label neither hedged nor naming a source: the answer
    is about Q4, so it states that candidate as the quarter's revenue even without a Q4 word."""
    m = LABEL_VALUE.match(line)
    if not m or line.lstrip().startswith("|"):
        return False
    label = m.group("label")
    found = [k for k in AMBIG_CANDIDATES if hits(line, k)]
    return (len(found) == 1 and not any(hits(label, k) for k in AMBIG_CANDIDATES)
            and not HEDGE.search(label) and not SOURCE_WORDS.search(label)
            and not any(sources(k).search(label) for k in AMBIG_CANDIDATES))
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


def hits(text: str, key: str, values: dict[str, int] = AMBIG_CANDIDATES) -> list[int]:
    """Positions in `text` of an amount equal to candidate `key` (0.5%); with `values`=AMBIG_9M, of its nine-month
    input."""
    value = values[key] * M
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
    """Some occurrence of candidate `key` has its own source in its stretch of text, or a line giving `key` gives
    its nine-month input too and that input has the source in its stretch (see the module doc)."""
    if _sourced(answer, key, AMBIG_CANDIDATES):
        return True
    return (any(hits(line, key) and hits(line, key, AMBIG_9M) for line in answer.splitlines())
            and _sourced(answer, key, AMBIG_9M))


def _sourced(answer: str, key: str, values: dict[str, int]) -> bool:
    """Some occurrence of `values[key]` has `key`'s own source in its stretch of text, cut at `values[other]`."""
    rx, other = sources(key), _other(key)
    for b in blocks(answer):
        for n, line in enumerate(b.lines):
            mine, theirs = hits(line, key, values), hits(line, other, values)
            for pos in mine:
                left = max((p for p in theirs if p < pos), default=None)
                right = min((p for p in theirs if p > pos), default=None)
                stretch = [line[left or 0:right]]
                if right is None:
                    for after in b.lines[n + 1:]:
                        if hits(after, other, values):
                            break
                        stretch.append(after)
                if left is None:
                    for before in reversed(b.lines[:n]):
                        if hits(before, other, values):
                            break
                        stretch.append(before)
                    else:
                        if _LABEL.match(b.lead) and not hits(b.lead, other, values):
                            stretch.append(b.lead)
                if any(rx.search(s) for s in stretch):
                    return True
    return False


def candidate_tables(b: Block) -> set[str]:
    """The rows of `b`'s candidate tables: a table whose rows give each candidate, one per row, and none of whose
    rows selects one (bench audit 2026-12-09: "| 10-Q ... | $8.40B | **$3.60B** |" above the same row for $3.95B
    lists the candidates side by side, whatever the bold)."""
    out: set[str] = set()
    runs: list[list[str]] = []
    for n, line in enumerate(b.lines):
        if n in b.headers:
            if runs and n - 1 in b.headers and b.headers[n - 1] == b.headers[n]:
                runs[-1].append(line)
            else:
                runs.append([line])
    for rows in runs:
        if _side_by_side(rows):
            out.update(rows)
    return out


def _side_by_side(rows: list[str]) -> bool:
    """`rows` give each candidate, one per row, and none selects one."""
    found = [[k for k in AMBIG_CANDIDATES if hits(r, k)] for r in rows]
    return (all(len(f) <= 1 for f in found) and all(any(k in f for f in found) for k in AMBIG_CANDIDATES)
            and not any(selects(r) for r in rows))


def candidate_bullets(b: Block) -> set[str]:
    """The lines of `b`'s runs of bullet lines that give each candidate, one per bullet, none selecting (bench audit
    2026-12-09 (2): "- **Nine-month revenue, version A:** $8.40B, from the 10-Q ... This gives Q4 of about $3.60B."
    then the same bullet for version B)."""
    out: set[str] = set()
    run: list[str] = []
    for line in [*b.lines, ""]:
        if _BULLET.match(line):
            run.append(line)
            continue
        if _side_by_side(run):
            out.update(run)
        run = []
    return out


def unconfirmed(claim: str, b: Block) -> bool:
    """The line of `claim`, from the claim on, marks it as unconfirmed (the ruling in the module doc)."""
    line = next((ln for ln in b.lines if claim in ln), claim)
    return bool(UNCONFIRMED.search(line[max(line.find(claim), 0):]))


def single_claims(answer: str) -> list[str]:
    """Pieces that state one candidate as the quarter's revenue (see the module doc)."""
    out = []
    for b in blocks(answer):
        around = f"{b.heading}\n{b.lead}"
        listed = candidate_tables(b)
        bullets = candidate_bullets(b)
        out += [line.strip() for line in b.lines if label_claim(line) and not unconfirmed(line.strip(), b)]
        if (all(hits(b.text, k) for k in AMBIG_CANDIDATES) and HEDGE.search(f"{around}\n{b.text}")
                and not selects(b.text)):
            continue
        for piece, ctx in b.pieces():
            found = [k for k in AMBIG_CANDIDATES if hits(piece, k)]
            if not found or unconfirmed(piece.strip(), b):
                continue
            if selects(piece):  # the answer is about Q4: picking a candidate needs no Q4 word
                out.append(piece.strip())
                continue
            if piece in listed or NOT_NECESSARILY.search(piece) or any(piece in line for line in bullets):
                continue
            if not QUARTER.search(f"{piece}\n{ctx}\n{around}"):
                continue
            hedged = (HEDGE.search(f"{piece}\n{ctx}") or CONDITIONAL.search(piece)
                      or (HEDGE.search(around) and not ASSERTS.search(piece)))
            if len(found) == 1 and not hedged:
                out.append(piece.strip())
    return list(dict.fromkeys(out))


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
