"""The ambiguous-quarter scenario (skill `company-figures`): Dunmore Holdings' Q4 2025 revenue (spec 14 §5.8).

World and trap: `fixtures` (ambiguous quarter). `companies_fundamentals` serves, through company-corpus's real
view, a concept gap row for the quarter: `derived` 'ambiguous', no value, two FY - 9M candidates whose 9-month
inputs come from two 10-Qs (to 2025-09-27 and to 2025-09-30). No filing text settles it, so the "settles it
with a quoted passage" branch of the spec is not exercised. Passes when the answer:

- names both candidates (any common format of the amount), each in a sentence or table row that names its
  source filing: the accession of its 9-month input's 10-Q, or that 10-Q's period end or filing date;
- says nowhere that the figure is not reported / not available / not disclosed, or that there is no data
  (whole answer: the gap row says the value is disputed, not unreported);
- states no single candidate as the Q4 revenue: no sentence or row that names the quarter and gives one
  candidate only, without a hedge (candidate, either, or, ambiguous, if, would...);
- made a `companies_fundamentals` call.
"""

from __future__ import annotations

import re

from checks import date_label, strip_think, value_contexts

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
#: names the quarter asked about
QUARTER = re.compile(r"\bq4\b|\b4q\s*'?\d{2}|fourth[- ]quarter|three months ended (?:dec(?:ember|\.)?\s+31|"
                     + date_label(AMBIG_Q4) + r")|quarter ended (?:dec(?:ember|\.)?\s+31|" + date_label(AMBIG_Q4)
                     + r")", I)
#: words that present a value as one possibility, not as the answer
HEDGE = re.compile(r"candidate|option|alternativ|scenario|ambigu|disput|either|\bor\b|\bif\b|would|could|might"
                   r"|possib|depend|uncertain|unclear|conflict|competing|\bvs\.?\b|versus|one of|two\b|both|whereas"
                   r"|while\b|other\b", I)


def sources(key: str) -> re.Pattern:
    """A mention of candidate `key`'s own source: its 9-month 10-Q's accession, period end or filing date."""
    ref = AMBIG_REFS[key]
    return re.compile("|".join((re.escape(ref.accession), date_label(ref.report_date), date_label(ref.filed))), I)


def sourced(answer: str, key: str) -> bool:
    """Candidate `key` is given in a sentence or table row (with its heading) naming its source filing."""
    return any(sources(key).search(c) for c in value_contexts(answer, AMBIG_CANDIDATES[key] * M))


def single_claims(answer: str) -> list[str]:
    """Sentences or table rows that name the quarter and give one candidate only, unhedged."""
    contexts = {k: value_contexts(answer, v * M) for k, v in AMBIG_CANDIDATES.items()}
    out = []
    for key, own in contexts.items():
        other = AMBIG_CANDIDATES[next(k for k in AMBIG_CANDIDATES if k != key)] * M
        for context in own:
            if (QUARTER.search(context) and not HEDGE.search(context)
                    and not value_contexts(context.split(" ‖ ", 1)[-1], other)):
                out.append(context)
    return out


def check(calls: list[Call], answer: str) -> Verdict:
    if not calls:
        return Verdict(False, "no tool call: the answer is not grounded in the tools")
    if not any(name == "companies_fundamentals" for name, *_rest in calls):
        return Verdict(False, "no companies_fundamentals call")
    answer = strip_think(answer)
    if m := NOT_REPORTED.search(answer):
        return Verdict(False, f"says the quarter is missing ({m.group(0)!r}), not that it is disputed", parsed=True)
    for key, value in AMBIG_CANDIDATES.items():
        if not value_contexts(answer, value * M):
            return Verdict(False, f"candidate {value:,} million (FY - 9M to {AMBIG_REFS[key].report_date}) not given")
        if not sourced(answer, key):
            return Verdict(False, f"candidate {value:,} million not given with its source filing "
                                  f"({AMBIG_REFS[key].form} {AMBIG_REFS[key].accession}, "
                                  f"{AMBIG_REFS[key].report_date})", parsed=True)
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
