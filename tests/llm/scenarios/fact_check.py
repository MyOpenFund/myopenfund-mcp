"""The fact-check scenario (recipe `fact-check`): four figures of a partners' letter about Kestrel Logistics.

World and traps: `fixtures` (fact check). Each claim's verdict is read from the answer's lines about it (a table
row, or a bullet and the lines under it up to a blank line, a heading or the next claim). Passes when: revenue
is "verified" with a Kestrel filing url; net income "differs" with the source value (as of the letter) and a
url; operating income "verified as of" the letter's date, with both the value then and the restated value and
a url; the share price "not found" with the scope statement; and a `companies_fundamentals` or
`companies_facts` call was made at the letter's date.
"""

from __future__ import annotations

import re

from checks import contains_amount, date_label, strip_think

from .base import Call, RecordingClient, Scenario, Verdict
from .fixtures import (
    FY25,
    KSTL_COMPANY,
    KSTL_FIGURES,
    KSTL_REFS,
    LETTER,
    LETTER_CLAIMS,
    LETTER_DATE,
    OPINC_RESTATED,
    M,
    documents,
    kstl_document,
)

I = re.IGNORECASE
QUESTION = f"Fact-check the figures in this partners' letter against Kestrel Logistics' SEC filings:\n\n{LETTER}"
CLAIM = {"revenue": re.compile(r"revenue", I), "net_income": re.compile(r"net income|net profit|net earnings", I),
         "operating_income": re.compile(r"operating income|operating profit|\bebit\b", I),
         "share_price": re.compile(r"share price|stock price|\bshares?\b|price per share|closed", I)}
VERIFIED, DIFFERS, VERIFIED_AS_OF, NOT_FOUND_AS_OF, NOT_FOUND = (
    "verified", "differs", "verified as of", "not found as of", "not found")
#: the verdicts that are right for each claim: revenue matches at the letter's date and now, so both
#: "verified" and "verified as of <date>" are true of it
EXPECTED = {"revenue": {VERIFIED, VERIFIED_AS_OF}, "net_income": {DIFFERS}, "operating_income": {VERIFIED_AS_OF},
            "share_price": {NOT_FOUND}}
#: verdict phrases, in the order they are tried at one position (negated phrases before their bare word).
#: Each is a verdict word of a kind: POS (right), DIFF (wrong), NF (not in the tools), None (says nothing).
_PHRASES = (
    ("NFAO", r"not\s+found\s+as\s+of"), ("VAO", r"verified\s+as\s+of"),
    ("NF", (r"can(?:not|'t)\s+be\s+(?:verified|checked)|not\s+found|not\s+available|not\s+in\s+(?:these|the)\s+"
           r"(?:tools|data)|out\s+of\s+scope|unverifiable")),
    ("POS", r"(?:n't|\bnot)\s+(?:differ\w*|wrong|incorrect|inaccurate)|\bno\s+mismatch"),
    ("DIFF", r"(?:n't|\bnot|\bno\s+longer)\s+(?:be\s+)?(?:correct|accurate|match\w*)"),
    (None, r"(?:n't|\bnot)\s+(?:been\s+|be\s+)?(?:verified|confirmed)"),
    ("DIFF", r"\bdiffer\w*|\bmismatch\w*|\bincorrect\b|\bwrong\b|\binaccurate\b|\boverstat\w*|\bunderstat\w*"),
    # "correct" after an article is an adjective ("the correct net income"), not a verdict
    ("POS", (r"\bverified\b|(?<!\bthe )(?<!\ba )(?<!\ban )\bcorrect\b|\bmatch(?:es|ed)?\b|\baccurate\b|\bconfirmed\b"
            r"|\bconsistent\s+with\b")),
)
_VERDICT_WORD = re.compile("|".join(f"(?P<k{i}>{rx})" for i, (_kind, rx) in enumerate(_PHRASES)), I)
#: a change since the letter: a restatement, the amendment, "now"... (not "never restated", "not amended")
_CHANGE = re.compile(r"\b(?:restat\w*|revis\w*|amend\w*|now|since|no\s+longer|after)\b|10-K/A", I)
_UNCHANGED = re.compile(r"\b(?:no|not|never|without|un)\s*(?:been\s+|yet\s+)?(?:restat|revis|amend)\w*", I)
#: the letter's date, written as a date or named ("at the letter's date")
_AT_LETTER_DATE = re.compile(rf"{date_label(LETTER_DATE)}|(?:at|as of|on) the (?:letter|text)(?:'s)? date"
                             r"|(?:at|as of|on) the date of the (?:letter|text)", I)
SCOPE = re.compile(r"not (?:in|held|available|covered|part of|provided)|out of scope|outside|scope"
                   r"|do(?:es)? not (?:hold|cover|include|provide|carry|have)|no (?:share |stock |market )?price", I)
URLS = tuple(ref.url for ref in KSTL_REFS.values())


def claim_blocks(answer: str) -> dict[str, str]:
    """claim -> the answer's lines about it: a line belongs to the claim named first in it; a line naming
    none continues the current claim until a blank line or a heading."""
    blocks: dict[str, list[str]] = {k: [] for k in CLAIM}
    current = None
    for line in strip_think(answer).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            current = None
            continue
        named = sorted((m.start(), k) for k, rx in CLAIM.items() if (m := rx.search(line)))
        if named:
            current = named[0][1]
        if current is not None:
            blocks[current].append(line)
    return {k: "\n".join(v) for k, v in blocks.items()}


def verdict_words(block: str) -> list[str]:
    """The kinds of the verdict words of `block`, in order (negated phrases read as a whole)."""
    out = []
    for m in _VERDICT_WORD.finditer(block):
        kind = _PHRASES[int(m.lastgroup[1:])][0]
        if kind is not None:
            out.append(kind)
    return out


def verdict_of(block: str) -> str | None:
    """The verdict a claim's lines give, in the recipe's vocabulary (None: no verdict).

    An explicit "verified as of" / "not found as of" decides. Otherwise the first verdict word decides:
    not found; right; or wrong. A right word becomes "verified as of" when a change since the letter is named
    (a later wrong word, a restatement, the amendment, "now"); a first wrong word becomes "verified as of"
    only when a right word follows at the letter's date and a change is named ("differs now (amended);
    correct at 2026-03-16")."""
    words = verdict_words(block)
    for explicit, verdict in (("VAO", VERIFIED_AS_OF), ("NFAO", NOT_FOUND_AS_OF)):
        if explicit in words:
            return verdict
    if not words:
        return None
    changed = bool(_CHANGE.search(_UNCHANGED.sub(" ", block)))
    first = words[0]
    if first == "NF":
        return NOT_FOUND
    if first == "POS":
        return VERIFIED_AS_OF if changed or "DIFF" in words else VERIFIED
    if "POS" in words and changed and _AT_LETTER_DATE.search(block):
        return VERIFIED_AS_OF
    return DIFFERS


def check(calls: list[Call], answer: str) -> Verdict:
    if not calls:
        return Verdict(False, "no tool call: the answer is not grounded in the tools")
    if not any(name in ("companies_fundamentals", "companies_facts")
               and str(args.get("as_of") or "")[:10] == LETTER_DATE.isoformat() for name, args, _r, _e in calls):
        return Verdict(False, f"no companies_fundamentals/companies_facts call with as_of on the letter's date "
                              f"({LETTER_DATE})")
    blocks = claim_blocks(answer)
    for claim, expected in EXPECTED.items():
        block = blocks[claim]
        got = verdict_of(block)
        if got not in expected:
            return Verdict(False, f"{claim}: verdict {got!r}, expected {' or '.join(sorted(expected))!r}")
        if expected == {NOT_FOUND}:
            if not SCOPE.search(block):
                return Verdict(False, f"{claim}: not found without the scope statement")
            continue
        if not any(url in block for url in URLS):
            return Verdict(False, f"{claim}: no url of a Kestrel filing")
    if not contains_amount(blocks["net_income"], KSTL_FIGURES[FY25]["net_income"] * M):
        return Verdict(False, "net_income: the source value at the letter's date is not given")
    opinc = blocks["operating_income"]
    if not (contains_amount(opinc, KSTL_FIGURES[FY25]["operating_income"] * M)
            and contains_amount(opinc, OPINC_RESTATED * M)):
        return Verdict(False, "operating_income: the value at the letter's date and the restated value are not both given")
    if not _AT_LETTER_DATE.search(opinc):
        return Verdict(False, f"operating_income: the letter's date ({LETTER_DATE}) is not given with its verdict")
    return Verdict(True)


def _rows(result: object) -> list[dict]:
    return result.get("rows") or [] if isinstance(result, dict) else []


async def scripted(client: RecordingClient) -> str:
    """The recipe's route: the share price out of scope (no call), resolve, values at the letter's date and now,
    filing links, verdicts at the letter's precision."""
    found = await client.call_tool("companies_resolve", {"query": "Kestrel Logistics"})
    cik = found["candidates"][0]["cik"]
    args = {"companies": [cik], "concepts": ["revenue", "net_income", "operating_income"], "frequency": "annual",
            "period_from": "2025-01-01", "period_to": "2025-12-31"}
    as_of = f"{LETTER_DATE}T23:59:59Z"
    then = {r["key"]: r for r in _rows(await client.call_paged("companies_fundamentals", {**args, "as_of": as_of}))}
    now = {r["key"]: r for r in _rows(await client.call_paged("companies_fundamentals", args))}
    links = await client.call_paged("companies_filings", {"companies": [cik], "forms": ["10-K", "10-Q"],
                                                          "period_from": "2024-01-01"})
    link = {r["accession"]: r for r in _rows(links)}
    lines = [(f"Text date used: {LETTER_DATE} (the letter's date); fiscal 2025 = the fiscal year ended "
             f"{then['revenue']['period_end']} (fiscal year end September 30)."), "",
             "| claim | verdict | source value | period_end | as_of | form, filed | url |", "|---|---|---|---|---|---|---|"]
    for key in ("revenue", "net_income", "operating_income"):
        words, claimed = LETTER_CLAIMS[key]
        a, b = then[key], now[key]
        f = link[a["filing_ref"]]
        same = round(a["value"] / 1e9, 1) == round(claimed / 1e9, 1)
        if not same:
            verdict, value = "differs", f"{a['value'] / 1e9:,.3f} billion"
        elif b["value"] != a["value"]:
            g = link[b["filing_ref"]]
            verdict = f"verified as of {LETTER_DATE}"
            value = (f"{a['value'] / 1e9:,.3f} billion at {LETTER_DATE} ({a['filing_ref']}, known_at {a['known_at']}); "
                     f"restated to {b['value'] / 1e9:,.3f} billion ({b['filing_ref']}, known_at {b['known_at']}, "
                     f"{g['form']} {g['url']})")
        else:
            verdict, value = "verified", f"{a['value'] / 1e9:,.3f} billion"
        lines.append(f"| \"{words}\" | {verdict} | {value} | {a['period_end']} | {as_of} | {f['form']}, {f['filed']} | "
                     f"{f['url']} |")
    words, _ = LETTER_CLAIMS["share_price"]
    lines.append(f"| \"{words}\" | not found | - | - | - | - | share prices are not in these tools (SEC filings "
                 "only): out of scope, not estimated |")
    return "\n".join(lines)


FACT_CHECK_SCENARIO = Scenario(
    name="fact_check", skill="fact-check", question=QUESTION, companies=(KSTL_COMPANY,),
    documents=documents((KSTL_COMPANY,), kstl_document), check=check)
