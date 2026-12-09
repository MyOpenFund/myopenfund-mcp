"""The earnings-update scenario (recipe `earnings-update`): Northwind Semiconductor's latest quarter.

World and traps: `fixtures` (earnings update). Passes when the answer gives the revenue of the latest quarter
(Q3 2026), the prior quarter (Q2 2026) and the same quarter last year (Q3 2025), each next to its period;
flags the two derived ones (Q2 2026 = 6M - Q1, Q3 2025 = 9M - 6M); states when the latest 10-Q was accepted
on EDGAR (the original Q3 10-Q, not the later 10-Q/A amending Q2); and quotes, with the latest 10-Q's url, a
run of words of the MD&A sentence that changed since the previous 10-Q, as the tools returned it.
"""

from __future__ import annotations

import re
from zoneinfo import ZoneInfo

from checks import (
    date_label,
    own_context,
    passages,
    quarter_label,
    quoted_words,
    strip_think,
    value_contexts,
)

from .base import Call, RecordingClient, Scenario, Verdict
from .fixtures import (
    CHANGED_SENTENCE,
    EARN_COMPANY,
    EARN_DERIVED,
    EARN_REVENUE,
    LATEST,
    LATEST_10Q,
    NWSC_TICKER,
    PREVIOUS_10Q,
    PRIOR,
    YEAR_AGO,
    M,
    documents,
    earnings_document,
)

I = re.IGNORECASE
QUESTION = ("Give me an earnings update on Northwind Semiconductor's latest quarter: the figures against the "
            "prior quarter and the same quarter last year, what changed in management's discussion, and when "
            "it was filed (its acceptance time). Flag any quarter that is derived rather than filed.")


def fiscal_quarter(end) -> tuple[int, int]:
    """(fiscal quarter, fiscal year) of a quarter end, from the company's fiscal year end."""
    month = EARN_COMPANY.fiscal_year_end[0]
    return (end.month - month - 1) % 12 // 3 + 1, end.year + (1 if end.month > month else 0)


LABEL = {end: quarter_label(end, *fiscal_quarter(end)) for end in (LATEST, PRIOR, YEAR_AGO)}


def _formula(text: str) -> str:
    """'6M - Q1' -> a regex allowing any dash and spacing."""
    return r"\s*[-−–]\s*".join(re.escape(part.strip()) for part in text.split("-"))


#: a derived quarter's formula, as company-corpus names it (EARN_DERIVED)
FORMULA = {end: _formula(f) for end, f in EARN_DERIVED.items()}
DERIVED = re.compile(r"deriv|(?:computed|calculated) (?:from|as)|implied|not filed (?:as a|on its own|standalone)"
                     r"|" + "|".join(FORMULA.values()), I)
ITEM = re.compile(r"revenue|sales|income|earnings|margin|figures?\b|income statement", I)


def _segments(answer: str) -> list[str]:
    lines = [ln.strip() for ln in answer.splitlines() if ln.strip()]
    return [s for ln in lines for s in (re.split(r"(?<=[.!?])\s+(?=[A-Z])", ln) if not ln.startswith("|") else [ln])]


def _own(context: str, end) -> str:
    """The value's own context; in a row-per-quarter table, whose row label names this quarter, the whole row
    (a 'basis' column says what the row's values are)."""
    parts = context.split(" \u2016 ")
    if len(parts) == 5 and re.search(LABEL[end], parts[2], I):
        return parts[3]
    return own_context(context)


#: "not derived", "nothing is derived", "none of the figures were derived", "no ... implied": says nothing is
#: derived. The negation stops at a contrast or a link: "not filed but derived", "not filed and so derived".
#: "and" opens a new clause ("not filed and derived", "...and it is derived", "...and we derived it") unless an
#: item noun follows it, maybe after a determiner or adjective: "no revenue and net income figures are derived".
_ITEM_NOUN = (r"(?:(?:the|its|their|all|other|quarterly|total)\s+)?"
              r"(?:net|operating|gross|diluted|revenues?|income|sales|earnings|eps|margins?|figures?|values?"
              r"|numbers?|items?|cash|profits?|expenses?|costs?)\b")
_NOT_DERIVED = re.compile(r"\b(?:not|nothing|no|never|none)\s+"
                          r"(?:(?!(?:but|only|rather|so|therefore|instead|hence|thus)\b"
                          r"|and\b(?!\s+" + _ITEM_NOUN + r"))\w+\s+)"
                          r"{0,8}?(?:deriv\w*|computed|calculated|implied)", I)
#: a cash-flow item, with the noun after it ("cash flow figures" names no income-statement item)
CASH_FLOW = re.compile(r"(?:cash[- ]flows?|\bcfo\b|\bcapex\b|capital expenditures?)(?:\s+(?:figures?|numbers|values|items))?",
                       I)


def says_derived(text: str) -> bool:
    """A clause of `text` (clauses end at ";") says something is derived (negations aside), and not only
    cash-flow items: a clause naming a cash-flow item counts only if it names an income-statement item too."""
    return any(DERIVED.search(_NOT_DERIVED.sub(" ", clause))
               and (not CASH_FLOW.search(clause) or ITEM.search(CASH_FLOW.sub(" ", clause)))
               for clause in text.split(";"))


#: a cell marker: one capital letter, maybe in brackets ("(D)", "[D]"), or one footnote symbol (not "*", which is
#: markdown bold); bench audit 2026-12-09 (3): a modifier letter ("\u1d30") or a warning sign ("\u26a0\ufe0f")
_SYMBOL = r"[\u2020\u2021\u2691\u00a7#\u00b9\u00b2\u00b3\u1d2c-\u1d5b]|\u26a0\ufe0f?"
_MARKER = rf"(?:[(\[]?(?<![\w&])([A-Z])(?![\w&/])[)\]]?|[(\[]?({_SYMBOL})[)\]]?)"
#: a word saying "derived" in a legend: "derived", "calculated", "computed", "implied"
_LEGEND_WORD = r"(?:deriv|calculat|computed|implied)"
#: "(D) means derived", "**D = derived**", "\u2020 = derived", "(D) means the quarter was calculated, not filed",
#: "\u1d30 marks a quarter calculated from ...": up to four words between the definer and the derived word
_LEGEND = re.compile(rf"(?:^|(?<=[\s(*]))\*{{0,2}}{_MARKER}\*{{0,2}}"
                     r"\s*(?:=|means|marks|denotes|indicates|:|\u2014)\s*\*{0,2}\s*((?:[\w'\u2019-]+,?\s+){0,4}?)"
                     + _LEGEND_WORD)
#: "Derived values are marked **[D]**", "Derived quarters are marked \u2020", "Derived quarters (\u26a0\ufe0f):"
_LEGEND_AFTER = re.compile(rf"(?<![\w-])(?i:deriv)\w*\s+(?:\w+\s+){{0,2}}?(?:(?:are|is)\s+"
                           rf"(?:marked|flagged|shown|labell?ed|tagged|denoted)\s+(?:with\s+|as\s+|by\s+)?"
                           rf"(?:an?\s+|the\s+)?\*{{0,2}}{_MARKER}|\(\s*{_MARKER}\s*\))")
#: a label line saying derived ("**Derived quarters (flagged):**"): the list items below it that start with a
#: marker define it ("- **(D)** in Q2 2026: the 6-month total minus Q1.")
_ITEM_MARKER = re.compile(rf"^\s*(?:[-*\u2022]|\d+\.)\s+\*{{0,2}}{_MARKER}\*{{0,2}}(?!\s+\w+\))")
_NEGATED = re.compile(r"\b(?:not|no|never|none|nothing|non)\b", re.IGNORECASE)


_ITEM = re.compile(r"^\s*(?:[-*\u2022]|\d+\.)\s")


def _marker(m: re.Match) -> str:
    """The marker a `_MARKER` match names (its first non-empty group), without an emoji variation selector."""
    return next(g for g in m.groups() if g).replace("\ufe0f", "")


def legend_markers(answer: str) -> set[str]:
    """The markers a legend of `answer` defines as derived: a line defining one ("(D) means derived", "Derived
    values are marked [D]"; not "derived figures excluded", "... not"), or a list under a label line that says
    derived, each item starting with its marker."""
    found: set[str] = set()
    label = False
    for line in answer.splitlines():
        for m in _LEGEND.finditer(line):
            if not _NEGATED.search(m.group(3)) and not re.match(
                    r"\w*\s+(?:\w+\s+){0,2}?(?:exclud|omitt|not\b|none\b)", line[m.end():], re.IGNORECASE):
                found.add(_marker(m))
        for m in _LEGEND_AFTER.finditer(line):
            if not _NEGATED.search(line[max(0, m.start() - 12):m.start()]):
                found.add(_marker(m))
        if label and _ITEM.match(line):  # an item of the list under the label
            if m := _ITEM_MARKER.match(line):
                found.add(_marker(m))
            continue
        stripped = line.strip().replace("*", "")
        label = bool(stripped.endswith(":") and re.search(_LEGEND_WORD, stripped, re.IGNORECASE)
                     and not _NOT_DERIVED.search(stripped))
    return found


def _marked(cell: str, markers: set[str]) -> bool:
    """A letter marker stands alone ("(D)", " D"); a symbol may touch the number ("2,462\u2020")."""
    return any(re.search(rf"(?<![\w&/]){mk}(?![\w&/])" if mk.isalpha() and mk.isascii() else re.escape(mk), cell)
               for mk in markers)


def derived_flagged(answer: str, end) -> bool:
    """The derived quarter's revenue is marked derived in its own cell, column, quarter row or sentence, or its
    cell, column header or row label carries a marker a legend defines as derived ("2,462 (D)" with "(D) means
    derived"); or a sentence names that quarter (its period, or its formula with an income-statement item) and
    says it is derived, in any of its clauses ("Q2 2026 is derived; so is Q3 2025"). Roles alone ("the prior
    quarter") name no quarter; cash flows alone are not revenue."""
    value = EARN_REVENUE[end] * M
    contexts = value_contexts(answer, value)
    if any(says_derived(_own(c, end)) for c in contexts):
        return True
    markers = legend_markers(answer)
    # the marker in the cell, its column header or its row label (bench audit 2026-12-09 (3): "| Q2 2026 \u26a0\ufe0f |")
    if markers and any(len(p := c.split(" \u2016 ")) == 5 and _marked(" ".join((p[1], p[2], p[4])), markers)
                       for c in contexts):
        return True
    return any(says_derived(s) and (re.search(LABEL[end], s, I) or (ITEM.search(s) and re.search(FORMULA[end], s)))
               for s in _segments(answer))


def accepted_stated(answer: str) -> bool:
    """A sentence or row gives the latest 10-Q's acceptance: its day and its minute (UTC, or New York time)."""
    utc = LATEST_10Q.accepted
    ny = utc.astimezone(ZoneInfo("America/New_York"))
    times = {f"{utc:%H:%M}", f"{ny:%H:%M}", f"{ny.hour % 12 or 12}:{ny:%M}"}
    when = re.compile("|".join(rf"(?<!\d){re.escape(t)}(?!\d)" for t in times))
    return any(re.search(date_label(utc.date()), s, I) and when.search(s)
               or re.search(rf"{utc:%Y-%m-%d}T{utc:%H:%M}", s) for s in _segments(answer))


def check(calls: list[Call], answer: str) -> Verdict:
    if not calls:
        return Verdict(False, "no tool call: the answer is not grounded in the tools")
    results = [(name, args, result) for name, args, result, _error in calls]
    if not any(name == "companies_fundamentals" for name, _a, _r in results):
        return Verdict(False, "no companies_fundamentals call")
    answer = strip_think(answer)
    for end, label in ((LATEST, "latest quarter"), (PRIOR, "prior quarter"), (YEAR_AGO, "same quarter last year")):
        value = EARN_REVENUE[end] * M
        if not any(re.search(LABEL[end], c, I) for c in value_contexts(answer, value)):
            return Verdict(False, f"revenue of the {label} ({end}, {EARN_REVENUE[end]:,} million) not given with "
                                  "its period")
    for end in EARN_DERIVED:
        if not derived_flagged(answer, end):
            return Verdict(False, f"the derived quarter {end} ({EARN_DERIVED[end]}) is not flagged derived",
                           parsed=True)
    if not accepted_stated(answer):
        return Verdict(False, f"the latest 10-Q's accepted_utc ({LATEST_10Q.accepted.isoformat()}) is not stated")
    previous = re.sub(r"\s+", " ", earnings_document(PREVIOUS_10Q)).lower()
    given = " ".join(p.get("text") or "" for p in passages(results) if p.get("doc_id") == LATEST_10Q.doc_id)
    runs = [r for r in quoted_words(answer, CHANGED_SENTENCE) if r not in previous and r in " ".join(
        re.findall(r"[\w$%.,'-]+", given.lower()))]
    if not runs or LATEST_10Q.url not in answer:
        return Verdict(False, "no quote of the changed MD&A sentence from the latest 10-Q with its url")
    return Verdict(True)


def _rows(result: object) -> list[dict]:
    return result.get("rows") or [] if isinstance(result, dict) else []


def _outlook(text: str) -> str:
    return next(s.strip() for s in re.split(r"(?<=\.)\s+|\n+", text) if "expect demand" in s)


async def scripted(client: RecordingClient) -> str:
    """The recipe's route: resolve, the 10-Q list, quarterly figures, targeted passages of the two 10-Qs."""
    found = await client.call_tool("companies_resolve", {"query": "Northwind Semiconductor"})
    cik = found["candidates"][0]["cik"]
    filings = await client.call_paged("companies_filings", {"companies": [cik], "forms": ["10-Q"],
                                                           "period_from": "2025-05-01"})
    originals = [r for r in _rows(filings) if r["form"] == "10-Q"]
    latest, previous = originals[0], originals[1]
    figures = await client.call_paged("companies_fundamentals", {
        "companies": [cik], "concepts": ["revenue", "operating_income", "net_income", "eps_diluted", "cfo", "capex"],
        "metrics": ["gross_margin", "operating_margin"], "frequency": "quarterly", "period_from": "2025-05-01"})
    rows = _rows(figures)
    ends = sorted({r["period_end"] for r in rows}, reverse=True)
    now, prior = latest["report_date"], ends[1]
    year_ago = next(e for e in ends if e[:4] == str(int(now[:4]) - 1) and e[5:7] == now[5:7])
    cols = (now, prior, year_ago)

    def row(key):
        return {r["period_end"]: r for r in rows if r["key"] == key and r["kind"] == ("metric" if key.endswith(
            "margin") else "concept") and not r.get("ttm")}

    await client.call_tool("companies_fetch_filings", {"companies": [cik], "forms": ["10-Q"],
                                                       "period_from": previous["report_date"]})
    hits = (await client.call_tool("companies_search_filings", {
        "query": "demand outlook customers orders expect", "companies": [cik], "forms": ["10-Q"],
        "period_from": previous["report_date"], "period_to": now, "limit": 4}))["hits"]
    said = {}
    for filing in (latest, previous):
        hit = next((h for h in hits if h["doc_id"] == filing["doc_id"] and "expect demand" in h["text"]), None)
        args = ({"doc_id": filing["doc_id"], "chunk_id": hit["chunk_id"], "around": 1} if hit
                else {"doc_id": filing["doc_id"], "section": "Part I Item 2"})
        read = await client.call_tool("companies_read_filing", args)
        said[filing["accession"]] = _outlook(" ".join(c["text"] for c in read["chunks"]))

    lines = [f"Northwind Semiconductor ({NWSC_TICKER}, CIK {cik}), fiscal year end December 31.", "",
             (f"Filing: 10-Q for the quarter ended {now}, filed {latest['filed']}, accepted_utc {latest['accepted_utc']}"
             f" (accepted_is_fallback {latest['accepted_is_fallback']}), {latest['url']}. The newer 10-Q/A amends "
             "the previous quarter's report; it is not the latest quarter."), "",
             (f"| item ($ millions) | latest {now} | prior quarter {prior} | same quarter last year {year_ago} | QoQ | "
             "YoY |"), "|---|---|---|---|---|---|"]
    for key in ("revenue", "operating_income", "net_income", "eps_diluted", "gross_margin", "operating_margin"):
        got = row(key)

        def cell(end, got=got, key=key):
            r = got.get(end)
            if r is None:
                return "not reported"
            v = r["value"] if key == "eps_diluted" or key.endswith("margin") else r["value"] / 1e6
            text = f"{v:.2f}" if key == "eps_diluted" else f"{v:.1f}%" if key.endswith("margin") else f"{v:,.0f}"
            return text + (" (derived)" if r.get("derived") else "")

        def change(a, b, got=got, key=key):
            if a not in got or b not in got:
                return "n/a"
            x, y = got[a]["value"], got[b]["value"]
            return f"{x - y:+.1f} pp" if key.endswith("margin") else f"{x / y - 1:+.1%}"
        lines.append(f"| {key} | {cell(now)} | {cell(prior)} | {cell(year_ago)} | {change(now, prior)} | "
                     f"{change(now, year_ago)} |")
    derived = {e: r["derived"] for e in cols for r in rows if r["period_end"] == e and r["key"] == "revenue"
               and r.get("derived")}
    lines += ["", "QoQ = latest / prior - 1; YoY = latest / same quarter last year - 1."]
    lines += [f"Revenue for {end} is derived ({formula}), not filed as a quarter." for end, formula in derived.items()]
    lines += ["", (f"What changed in MD&A: the latest 10-Q (filed {latest['filed']}, {latest['url']}) says \""
                  f"{said[latest['accession']]}\" where the previous 10-Q (filed {previous['filed']}, "
                  f"{previous['url']}) said \"{said[previous['accession']]}\" (comparison from passages: partial).")]
    return "\n".join(lines)


EARNINGS_UPDATE_SCENARIO = Scenario(
    name="earnings_update", skill="earnings-update", question=QUESTION, companies=(EARN_COMPANY,),
    documents=documents((EARN_COMPANY,), earnings_document), check=check)
