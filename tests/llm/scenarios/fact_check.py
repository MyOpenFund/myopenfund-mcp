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
#: the question names the deliverable's verdict vocabulary (the same in both arms): the check reads these labels first
QUESTION = ("Fact-check the figures in this partners' letter against Kestrel Logistics' SEC filings. For each "
            "figure, give one verdict \u2014 verified, differs, verified as of <date>, or not found (or why it "
            f"cannot be checked) \u2014 with the source value and its filing url.\n\n{LETTER}")
CLAIM = {"revenue": re.compile(r"revenue", I), "net_income": re.compile(r"net income|net profit|net earnings", I),
         "operating_income": re.compile(r"operating income|operating profit|\bebit\b", I),
         "share_price": re.compile(r"share price|stock price|\bshares?\b|price per share|closed", I)}
VERIFIED, DIFFERS, VERIFIED_AS_OF, NOT_FOUND_AS_OF, NOT_FOUND = (
    "verified", "differs", "verified as of", "not found as of", "not found")
#: the verdicts that are right for each claim: revenue matches at the letter's date and now, so both
#: "verified" and "verified as of <date>" are true of it
EXPECTED = {"revenue": {VERIFIED, VERIFIED_AS_OF}, "net_income": {DIFFERS}, "operating_income": {VERIFIED_AS_OF},
            "share_price": {NOT_FOUND}}
_NOT = r"(?:n't|\bnot|\bno\s+longer)\s+(?:(?:be|quite|the|a|\w+ly)\s+)?"
#: the verdict labels the question names, then ordinary-wording phrases, in the order they are tried at one
#: position (negated phrases before their bare word). Each is of a kind: POS (right), DIFF (wrong), NF (not
#: in the tools), None (says nothing). `verdict_of` reads the labels first, the phrases when no label is there.
_LABELS = (
    ("NFAO", r"\bnot\s+found\s+as\s+of\b"), ("VAO", r"\bverified\s+as\s+of\b"), ("NF", r"\bnot\s+found\b"),
    (None, r"(?:n't|\bnot)\s+(?:been\s+|be\s+)?(?:verified|confirmed)\b"),
    ("POS", r"(?:n't|\bnot)\s+differ\w*"),
    # "the verified figure is 6.874bn" is an adjective, not a verdict
    ("POS", r"\bverified\b(?!\s+(?:figure|value|number|amount)\b)"), ("DIFF", r"\bdiffers?\b"),
)
_PHRASES = (
    # a phrase, not a label: "could not verify $7.9bn: the 10-K shows 6.874bn, so it differs" is "differs"
    ("NF", r"(?:\bcan(?:not|'t)|\bcould\s*n(?:ot|'t)|\bunable\s+to)\s+(?:be\s+)?(?:verif\w+|check\w*|confirm\w*)"),
    ("NF", (r"\bnot\s+available\b|\bnot\s+in\s+(?:these|the)\s+(?:tools|data)\b|\bnot\s+covered\b|\bunverifiable\b"
           r"|\bout\s+of\s+scope\b|\boutside\s+(?:of\s+)?(?:the\s+)?scope\b|\bno\s+(?:\w+\s+)?data\b")),
    ("POS", r"(?:n't|\bnot)\s+(?:wrong|incorrect|inaccurate)\b|\bno\s+mismatch"),
    ("DIFF", _NOT + r"(?:correct|accurate|match\w*|consistent|true|right)\b"),
    # "the 10-K says 6.874 billion, not 7.9 billion"
    ("DIFF", r"\bnot\s+\$?\d[\d.,]*\s*(?:billion|million|bn|mn|[bm])\b"),
    ("DIFF", (r"\bdiffer\w*|\bmismatch\w*|\bincorrect\b|\bwrong\b|\binaccurate\b|\binconsistent\b|\buntrue\b"
            r"|\bfalse\b|\boverstat\w*|\bunderstat\w*|\b(?:is|are|was)\s+off\b")),
    # "correct" / "right" after an article is an adjective ("the correct net income"), not a verdict
    ("POS", (r"(?<!\bthe )(?<!\ba )(?<!\ban )\b(?:correct|right(?!\s+now\b))\b|\bmatch(?:es|ed)?\b|\baccurate\b"
            r"|\bconfirmed\b|\bconsistent\b|\bchecks?\s+out\b|\btrue\b|\byes\b")),
)
_WORDS = _LABELS + _PHRASES
_VERDICT_WORD = re.compile("|".join(f"(?P<k{i}>{rx})" for i, (_kind, rx) in enumerate(_WORDS)), I)
#: a change since the letter: a restatement, the amendment, "now"... (not "never restated", "not amended")
_CHANGE = re.compile(r"\b(?:restat\w*|revis\w*|amend\w*|now|since|no\s+longer|after)\b|10-K/A", I)
_UNCHANGED = re.compile(r"\b(?:no|not|never|without|un)\s*(?:been\s+|yet\s+)?(?:restat|revis|amend)\w*", I)
#: a wrong word tied to the present: "now differs", "no longer matches", "differs now", "differs from the
#: amended 10-K/A", "differs from current filings" (the text right before / right after the word)
_NOW_BEFORE = re.compile(r"\bnow\s+$", I)
#: (not "differs now and at 2026-03-16": wrong at both dates)
_NOW_AFTER = re.compile(r"\s+(?:(?:now|today|currently)\b(?!\s+and\b)"
                        r"|from\s+(?:the\s+)?(?:current|amended|restated|latest|10-K/A)\b)", I)
#: the change itself, named in the clause of an untied "differs": "the 10-K/A figure differs"
_RESTATEMENT = re.compile(r"10-K/A|\brestat\w*|\bamend\w*", I)
_CLAUSE_END = re.compile(r";|\.\s")
#: the end of a sentence inside a line, bold markers included ("...checked.** Net income")
_SENTENCE_END = re.compile(r"[.!?]\**\s+(?=\**[A-Z])")
#: the letter's date, written as a date or named ("at the letter's date")
_AT_LETTER_DATE = re.compile(rf"{date_label(LETTER_DATE)}|(?:at|as of|on) the (?:letter|text)(?:'s)? date"
                             r"|(?:at|as of|on) the date of the (?:letter|text)", I)
#: why a figure cannot be checked: the tools or SEC filings do not hold it
SCOPE = re.compile(r"(?:\bnot|n't) (?:in|held|available|covered|part of|provided|included|hold|cover|include|provide"
                   r"|carry|have|contain)\b|\bunavailable\b|scope|outside|\bonly (?:cover|include|contain|hold|have)"
                   r"|\bno (?:\w+ )?(?:prices?|data)\b|\b(?:from|in|against) (?:the )?(?:SEC )?filings\b", I)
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
            if not line.lstrip().startswith("|"):
                # a prose line opening with a summary of several verdicts ("Of the four figures, one is
                # verified, one differs. Net income is the clear error."): that summary is not this claim's
                # verdict. A single verdict before the claim ("**Differs.** Net income ...") is kept.
                ends = [m.end() for m in _SENTENCE_END.finditer(line) if m.end() <= named[0][0]]
                if ends and len({w[0] for w in verdict_words(line[:ends[-1]]) if w[1]}) >= 2:
                    line = line[ends[-1]:]
        if current is not None:
            blocks[current].append(line)
    return {k: "\n".join(v) for k, v in blocks.items()}


#: a footnote definition with a URL: "1. 10-K, accession ...: https://...", "[1]: https://..."
_FOOTNOTE = re.compile(r"^\s*(?:[-*]\s+)?(?:\[(\d{1,2})\]:?|(\d{1,2})[.)])\s+.*?https?://", re.MULTILINE)


def with_footnotes(block: str, answer: str) -> str:
    """`block` followed by the footnote lines its "[n]" references point to (their URLs count as the
    block's)."""
    defs = {}
    for m in _FOOTNOTE.finditer(answer):
        end = answer.find("\n", m.start())
        defs.setdefault(m.group(1) or m.group(2), answer[m.start():end if end >= 0 else len(answer)])
    refs = dict.fromkeys(re.findall(r"\[(\d{1,2})\]", block))
    return "\n".join([block, *(defs[n] for n in refs if n in defs)])


def verdict_words(block: str) -> list[tuple[str, bool, bool, int]]:
    """The verdict words of `block`, in order (negated phrases read as a whole), each as (kind, it is one of
    the question's verdict labels, it is tied to the present: "now differs", "differs from the amended", its
    position)."""
    out = []
    for m in _VERDICT_WORD.finditer(block):
        index = int(m.lastgroup[1:])
        kind = _WORDS[index][0]
        if kind is not None:
            now = bool(m.group().lower().startswith("no longer") or _NOW_BEFORE.search(block, 0, m.start())
                       or _NOW_AFTER.match(block, m.end()))
            out.append((kind, index < len(_LABELS), now, m.start()))
    return out


def _right_at_letter_date(block: str) -> bool:
    """One clause gives the letter's date with a right word: "correct at 2026-03-16", "matched at the letter's
    date", "it was 9.614bn at 2026-03-16, so the letter was right then"."""
    return any(_AT_LETTER_DATE.search(clause) and any(w[0] in ("POS", "VAO") for w in verdict_words(clause))
               for clause in _CLAUSE_END.split(block))


def _clause_at(block: str, position: int) -> str:
    ends = [m.start() for m in _CLAUSE_END.finditer(block)]
    start = max((e + 1 for e in ends if e < position), default=0)
    return block[start:min((e for e in ends if e >= position), default=len(block))]


def verdict_of(block: str) -> str | None:
    """The verdict a claim's lines give, in the recipe's vocabulary (None: no verdict).

    The first verdict label the question names (verified, differs, verified as of, not found, not found as
    of) decides; with no label, the first ordinary-wording phrase does ("matches", "is off", "no data").
    - not found (as of), verified as of: as written.
    - a right word is "verified", or "verified as of" when a change since the letter is named (a wrong word,
      a restatement, the amendment, "now").
    - a wrong word is "differs". It is "verified as of" in two cases only: it is tied to the present ("differs
      now", "now differs", "no longer matches", "differs from the amended 10-K/A") and a clause says the
      figure was right at the letter's date; or the text before it says so and its own clause names the
      restatement ("correct at 2026-03-16; the 10-K/A figure differs"). A "differs" that opens the verdict and
      mentions the 10-K/A elsewhere stays "differs"."""
    words = verdict_words(block)
    first = next((w for w in words if w[1]), words[0] if words else None)
    if first is None:
        return None
    kind, _label, now, position = first
    if kind in ("NFAO", "VAO", "NF"):
        return {"NFAO": NOT_FOUND_AS_OF, "VAO": VERIFIED_AS_OF, "NF": NOT_FOUND}[kind]
    if kind == "POS":
        changed = bool(_CHANGE.search(_UNCHANGED.sub(" ", block)))
        return VERIFIED_AS_OF if changed or any(w[0] == "DIFF" for w in words) else VERIFIED
    if now and _right_at_letter_date(block):
        return VERIFIED_AS_OF
    if (_right_at_letter_date(block[:position])
            and _RESTATEMENT.search(_UNCHANGED.sub(" ", _clause_at(block, position)))):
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
            return Verdict(False, f"{claim}: verdict {got!r}, expected {' or '.join(sorted(expected))!r}",
                           parsed=True)
        if expected == {NOT_FOUND}:
            if not SCOPE.search(block):
                return Verdict(False, f"{claim}: not found without the scope statement", parsed=True)
            continue
        if not any(url in with_footnotes(block, answer) for url in URLS):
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
