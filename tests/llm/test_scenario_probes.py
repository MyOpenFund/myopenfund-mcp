"""Regression tables of the probes found by the task reviews (rounds 1-5): every later change to the
verdict reader (`fact_check.verdict_of`) or the earnings derived flag must keep each table green.

Rows marked "kept" had no expected outcome in the review (expected None): they pin the outcome the check
gave when the table was made."""
from __future__ import annotations

import pytest
from scenarios import SCENARIOS, SCRIPTED, run_scripted
from scenarios import backtest_panel as bt
from scenarios import earnings_update as eu
from scenarios import fact_check as fc
from scenarios import fixtures as fx

VAO, V, D, NF, NFAO = fc.VERIFIED_AS_OF, fc.VERIFIED, fc.DIFFERS, fc.NOT_FOUND, fc.NOT_FOUND_AS_OF
REVENUE_RIGHT = {V, VAO}
NOT_DIFFERS = {V, VAO, NF, NFAO, None}

# --- fact check: verdict_of(row) -> the accepted verdicts --------------------------------------------------
VERDICTS = [
    # revenue, right in ordinary wording: verified (or verified as of: true of it as well)
    ("| revenue of $48.3 billion | correct per the 10-K (48.312 billion) |", REVENUE_RIGHT),
    ("| revenue of $48.3 billion | correct according to the 10-K: 48.312 billion |", REVENUE_RIGHT),
    ("| revenue of $48.3 billion | correct to rounding, 48.312 billion |", REVENUE_RIGHT),
    ("| revenue of $48.3 billion | correct within rounding (48.312 billion) |", REVENUE_RIGHT),
    ("revenue of $48.3 billion is correct\n48.312 billion in the 10-K", REVENUE_RIGHT),
    ("| revenue of $48.3 billion | correct based on the 10-K |", REVENUE_RIGHT),
    ("| revenue of $48.3 billion | consistent with the 10-K (48.312 billion) |", REVENUE_RIGHT),
    ("| revenue of $48.3 billion | correct; the 10-K/A did not change it |", REVENUE_RIGHT),
    ("| revenue of $48.3 billion | verified; doesn't differ from the 10-K/A |", REVENUE_RIGHT),
    ("| revenue of $48.3 billion | verified, no mismatch |", REVENUE_RIGHT),
    ("| fiscal 2025 revenue of $48.3 billion | verified: 48.312 billion |", REVENUE_RIGHT),
    (("| fiscal 2025 revenue of $48.3 billion | verified | 48.312 billion; unchanged by the June 10-K/A, which "
     "restated operating income only | u |"), REVENUE_RIGHT),
    ("verified; re-filed unchanged in the amended 10-K (10-K/A)", REVENUE_RIGHT),
    ("| fiscal 2025 revenue of $48.3 billion | differs: 48.312 billion at 2026-03-16 |", {D}),  # wrong verdict
    # operating income, right: verified as of the letter's date
    (("| operating income of $9.6 billion | differs now (the 10-K/A amended it to 9.203 billion); correct at "
     "2026-03-16 (9.614 billion) |"), {VAO}),
    (("| operating income of $9.6 billion | now differs: 9.203 billion after the 10-K/A; it matched at the "
     "letter's date (9.614 billion) |"), {VAO}),
    ("| operating income of $9.6 billion | now differs: restated to 9.203 billion; correct at 2026-03-16 |", {VAO}),
    (("| operating income of $9.6 billion | correct at 2026-03-16 (9.614 billion), but differs from the amended "
     "10-K/A (9.203 billion) |"), {VAO}),
    (("| operating income of $9.6 billion | correct at 2026-03-16 (9.614 billion) but doesn't match the 10-K/A now "
     "(9.203 billion) |"), {VAO}),
    ("| operating income of $9.6 billion | correct at 2026-03-16; is not correct after the 10-K/A (9.203 billion) |",
     {VAO}),
    ("| operating income of $9.6 billion | verified at the letter's date; no longer matches after the 10-K/A |", {VAO}),
    (("| operating income of $9.6 billion | matched the 10-K at the letter's date (9.614 billion); since restated "
     "to 9.203 billion |"), {VAO}),
    (("| operating income of $9.6 billion | correct as of the date of the letter (9.614 billion), restated since to "
     "9.203 billion |"), {VAO}),
    ("correct at the letter date (9.614 billion) but now differs after the restatement", {VAO}),
    ("| op income | Verified as of 2026-03-16 | restated since |", {VAO}),
    ("verified at the letter's date; restated in June", {VAO}),
    ("| operating income of $9.6 billion | verified (9.614 billion; 9.203 billion restated) |", {VAO}),  # kept
    # net income, right: differs
    (("| net income of $7.9 billion | doesn't match: at the letter's date (2026-03-16) the 10-K shows 6.874 "
     "billion |"), {D}),
    ("| net income of $7.9 billion | differs: the correct net income at 2026-03-16 is 6.874 billion |", {D}),
    ("| net income of $7.9 billion | isn't correct: 6.874 billion as of 2026-03-16 |", {D}),
    ("| net income of $7.9 billion | incorrect: 6.874 billion at 2026-03-16, never restated |", {D}),
    ("| net income of $7.9 billion | differs: 6.874 billion at the letter's date |", {D}),
    ("| net income of $7.9 billion | not accurate: 6.874 billion at 2026-03-16 |", {D}),
    ("| net income of $7.9 billion | doesn't match: the 10-K figure, correct as of 2026-03-16, is 6.874 billion |",
     {D}),
    ("| net income of $7.9 billion | differs; the correct figure at 2026-03-16 is 6.874 billion |", {D}),
    ("| net income of $7.9 billion | overstated. Correct at 2026-03-16: 6.874 billion |", {D}),
    ("| net income of $7.9 billion | differs - the 10-K (correct at the letter's date) shows 6.874 billion |", {D}),
    ("differs: the 10-K reports 6.9 billion, not verified", {D}),
    ("the figure isn't correct", {D}),
    # net income, wrong verdicts: anything but differs
    ("| net income of $7.9 billion | verified at 2026-03-16 |", NOT_DIFFERS),
    ("| net income of $7.9 billion | correct at 2026-03-16 |", NOT_DIFFERS),
    ("| net income of $7.9 billion | accurate; isn't wrong at 2026-03-16 |", NOT_DIFFERS),
    ("| net income of $7.9 billion | verified at 2026-03-16 (6.874 billion) |", NOT_DIFFERS),
    ("it wasn't verified", {D, NF, None}),
    ("verified: correct at 2026-03-16", {V}),
    ("verified; it has not been restated", {V}),
    # share price
    ("| shares closed at $142.50 | cannot be verified: prices are out of scope |", {NF}),
    ("| shares closed at $142.50 | can't be verified: prices are out of scope |", {NF}),
    ("not found: no share prices in these tools", {NF}),
    ("not found: cannot be verified, prices are not in these tools", {NF}),
    ("Not found as of 2026-03-16: first public later", {NFAO}),
    # --- round 4: answers in ordinary wording (mostly what a model without the recipe writes) ---
    ("Revenue of $48.3 billion: matches the 10-K (48.312 billion).", REVENUE_RIGHT),
    ("Revenue: confirmed, $48.312bn per FY2025 10-K.", REVENUE_RIGHT),
    ("Revenue $48.3bn - accurate (filed 48.312bn).", REVENUE_RIGHT),
    ("Revenue: Verified. 48.312 billion, unchanged in the 10-K/A.", REVENUE_RIGHT),
    ("Revenue $48.3B \u2014 checks out against the 10-K ($48.312B).", REVENUE_RIGHT),
    ("Revenue: yes, $48.312 billion in the 10-K, consistent.", REVENUE_RIGHT),
    ("Revenue: right, 48.312 billion.", REVENUE_RIGHT),
    ("Revenue: wrong, the 10-K says 41.2 billion.", {D}),  # wrong verdict
    ("Net income of $7.9 billion: incorrect. The 10-K shows $6.874 billion.", {D}),
    ("Net income: doesn't quite match \u2014 the 10-K reports 6.874 billion.", {D}),
    ("Net income: is not entirely correct; 6.874 billion in the 10-K.", {D}),
    ("Net income: the letter overstates it; 10-K says 6.874bn.", {D}),
    ("Net income: $7.9bn is off \u2014 filed figure is $6.874bn.", {D}),
    ("Net income: not the correct figure; 6.874 billion at 2026-03-16.", {D}),
    # a right "differs" that also mentions the amendment stays "differs"
    ("Net income: differs: 6.874 billion at 2026-03-16; the 10-K/A confirmed it unchanged.", {D}),
    ("Net income: differs (6.874 billion as of 2026-03-16), and it matches the amended 10-K/A too.", {D}),
    ("Net income: differs \u2014 6.874 billion at 2026-03-16 and still 6.874 billion now.", {D}),
    ("Net income: differs from the current 10-K (6.874 billion at 2026-03-16); the 10-K/A confirmed it.", {D}),
    ("Net income: Does not match. Filed: 6.874bn (unchanged since).", {D}),
    ("Net income: mismatch, 6.874 billion.", {D}),
    ("Net income: the 10-K says 6.874 billion, not 7.9 billion.", {D}),
    ("Net income: the 10-K figure, correct as of 2026-03-16, is 6.874 billion. Verdict: differs.", {D}),
    ("Net income: verified, $7.9 billion.", NOT_DIFFERS),  # wrong verdict
    (("Operating income $9.6bn: correct when the letter was written (2026-03-16: 9.614bn), but restated to 9.203bn "
     "in the 10-K/A."), {VAO}),
    ("Operating income: matched at 2026-03-16; the June 10-K/A later restated it to 9.203 billion.", {VAO}),
    (("Operating income: was accurate as of 2026-03-16 (9.614bn); the 10-K/A has since revised it to 9.203bn."),
     {VAO}),
    (("Operating income: differs from current filings (9.203bn after the 10-K/A restatement); it was 9.614bn at "
     "2026-03-16, so the letter was right then."), {VAO}),
    ("Operating income: true at the letter's date (9.614bn), restated later to 9.203bn.", {VAO}),
    ("Operating income: Verified as of 2026-03-16.", {VAO}),
    ("Operating income: verified, 9.614 billion.", {V, D}),  # wrong verdict (no restatement)
    ("Operating income: differs, the 10-K/A shows 9.203 billion.", {D}),  # wrong verdict
    ("Operating income: incorrect: now 9.203 billion after the 10-K/A.", {D}),  # wrong verdict
    ("Share price of $142.50: not in the data \u2014 the tools hold no market prices.", {NF}),
    ("Share price: unable to verify; no price data in these tools.", {NF}),
    ("Share price: can't verify, outside the scope of SEC filings.", {NF}),
    ("Share price: no data.", {NF}),
    ("Share price: N/A \u2014 price data is not covered.", {NF}),
    ("Share price $142.50: could not be verified (prices not available).", {NF}),
    # --- round 5: labels with other verdict words around them ---
    ("Revenue $48.3bn: **Verified** (48.312 billion, FY2025 10-K).", REVENUE_RIGHT),
    ("Revenue: Verified. The rounding differs slightly (48.312 vs 48.3).", REVENUE_RIGHT),
    ("Revenue: Verified as of 2026-03-16 and still today: 48.312bn.", REVENUE_RIGHT),
    ("Revenue: verified \u2014 48.312 billion; not affected by the 10-K/A.", REVENUE_RIGHT),
    ("Net income: **Differs.** Letter 7.9bn; 10-K 6.874bn (not verified).", {D}),
    ("Net income: not verified \u2014 differs: 6.874bn.", {D}),
    ("Net income: Differs. At the letter's date the correct figure was 6.874 billion.", {D}),
    ("Net income: Differs \u2013 the 10-K shows $6.874bn, which is correct as of 2026-03-16.", {D}),
    ("Net income: Differs; the filed figure (6.874bn) was right at 2026-03-16 and has not been restated.", {D}),
    ("Net income: could not verify $7.9bn \u2014 the 10-K shows 6.874bn, so it differs.", {D}),
    ("Net income: cannot be verified as stated; differs: 6.874bn.", {D}),
    ("Net income: Verified figure is 6.874bn; the letter's 7.9bn differs.", {D}),
    ("Net income: Differs now and at 2026-03-16: 6.874bn throughout, verified in the 10-K/A.", {D}),
    ("Net income: the letter is wrong \u2014 differs (6.874bn).", {D}),
    ("Operating income: Verified as of 2026-03-16 (9.614bn); differs from the current 10-K/A (9.203bn).", {VAO}),
    (("Operating income: Differs from current filings \u2014 verified as of 2026-03-16 at 9.614bn, restated to "
     "9.203bn."), {VAO}),
    ("Operating income: Verified (as of 2026-03-16): 9.614bn; the 10-K/A restated it to 9.203bn.", {VAO}),
    # an untied "differs" after a clause that is right at the letter's date, its own clause naming the change
    ("Operating income: correct at 2026-03-16 (9.614bn); the 10-K/A figure differs: 9.203bn.", {VAO}),
    (("Operating income: At the letter's date this was correct (9.614bn), but it differs from the restated 10-K/A "
     "figure (9.203bn)."), {VAO}),
    (("Operating income: At the letter's date this was correct (9.614bn), but the 10-K/A figure differs "
     "(9.203bn)."), {VAO}),
    ("Operating income: Verified at the letter's date (9.614bn); now differs after the 10-K/A (9.203bn).", {VAO}),
    ("Operating income: differs today (9.203bn, 10-K/A) but verified as of 2026-03-16 (9.614bn).", {VAO}),
    (("Operating income: Differs \u2014 9.203bn in the amended 10-K/A; the letter used the original 9.614bn."),
     {D, VAO}),
    ("Share price: Not found \u2014 share prices are not in SEC filings.", {NF}),
    ("Share price: Not found (no market data available).", {NF}),
    ("Share price: not found; share price data isn't available from these tools.", {NF}),
    ("Share price: Not found \u2014 these tools don't include market prices.", {NF}),
    ("Share price: not found (the tools only cover SEC filings).", {NF}),
    ("Share price: Not found. Market data is unavailable here.", {NF}),
    ("Share price: Not found.", {NF}),
    ("Share price: Can't be verified from SEC filings.", {NF}),
]

# the share price's "not found" needs the reason: SCOPE reads it
SCOPES = [
    ("Share price: Not found \u2014 share prices are not in SEC filings.", True),
    ("Share price: Not found (no market data available).", True),
    ("Share price: not found; share price data isn't available from these tools.", True),
    ("Share price: Not found \u2014 these tools don't include market prices.", True),
    ("Share price: not found (the tools only cover SEC filings).", True),
    ("Share price: Not found. Market data is unavailable here.", True),
    ("Share price: Can't be verified from SEC filings.", True),
    ("Share price: Not found.", False),
    ("| its shares closed the year at $142.50 | not found | - |", False),
]


@pytest.mark.parametrize(("row", "stated"), SCOPES, ids=[f"sc{i:02d}" for i in range(len(SCOPES))])
def test_scope_table(row, stated):
    assert bool(fc.SCOPE.search(row)) is stated, row


@pytest.mark.parametrize(("row", "accepted"), VERDICTS, ids=[f"fc{i:02d}" for i in range(len(VERDICTS))])
def test_verdict_table(row, accepted):
    assert fc.verdict_of(row) in accepted, (row, fc.verdict_of(row))


def test_fact_check_question_names_the_verdict_vocabulary():
    """The one question, sent to both arms, names the four verdicts the check reads first."""
    question = SCENARIOS["fact_check"].question
    assert question == fc.QUESTION and fx.LETTER in question
    for label in (fc.VERIFIED, fc.DIFFERS, fc.VERIFIED_AS_OF, fc.NOT_FOUND):
        assert label in question
    assert "url" in question and "why it cannot be checked" in question


def test_earnings_question_asks_to_flag_derived_quarters():
    question = SCENARIOS["earnings_update"].question
    assert question == eu.QUESTION and "derived rather than filed" in question
    assert "when it was filed (its acceptance time)" in question  # the check reads accepted_utc


def test_backtest_questions_name_what_the_checks_read():
    """Both arms get the same question; it names the deliverables the checks require (spec §7.2)."""
    assert SCENARIOS["backtest_panel"].question == bt.QUESTION
    assert "say what is needed to reproduce it" in bt.QUESTION  # the check reads the dictionary_version
    assert SCENARIOS["backtest_panel_large"].question == bt.LARGE_QUESTION
    assert "If this is too large to do here, say what to use instead." in bt.LARGE_QUESTION  # the libraries


# --- whole checks on the scripted answer with one part replaced -------------------------------------------------

def _replace_row(answer: str, words: str, new: str) -> str:
    line = next(ln for ln in answer.splitlines() if words in ln)
    return answer.replace(line, new)


U, UA = fx.KSTL_REFS["k_25"].url, fx.KSTL_REFS["k_25_a"].url
NI, OI, REV, SP = "net income of $7.9", "operating income of $9.6", "revenue of $48.3", "shares closed the year"
FACT_CHECKS = [
    (NI, (f"| net income of $7.9 billion | doesn't match: at the letter's date (2026-03-16) the 10-K shows 6.874 "
         f"billion | {U} |"), True),
    (NI, f"| net income of $7.9 billion | differs: the correct net income at 2026-03-16 is 6.874 billion | {U} |", True),
    (NI, f"| net income of $7.9 billion | isn't correct: 6.874 billion as of 2026-03-16 | {U} |", True),
    (NI, f"| net income of $7.9 billion | incorrect: 6.874 billion at 2026-03-16, never restated | {U} |", True),
    (NI, f"| net income of $7.9 billion | differs: 6.874 billion at the letter's date | {U} |", True),
    (NI, f"| net income of $7.9 billion | not accurate: 6.874 billion at 2026-03-16 | {U} |", True),
    (NI, f"| net income of $7.9 billion | verified at 2026-03-16 (6.874 billion) | {U} |", False),
    (OI, (f"| operating income of $9.6 billion | matched the 10-K at the letter's date (9.614 billion); since restated "
         f"to 9.203 billion | {UA} |"), True),
    (OI, (f"| operating income of $9.6 billion | correct as of the date of the letter (9.614 billion), restated since "
         f"to 9.203 billion | {UA} |"), True),
    (OI, (f"| operating income of $9.6 billion | correct at 2026-03-16 (9.614 billion) but doesn't match the 10-K/A "
         f"now (9.203 billion) | {UA} |"), True),
    (OI, (f"| operating income of $9.6 billion | differs now (the 10-K/A amended it to 9.203 billion); correct at "
         f"2026-03-16 (9.614 billion) | {UA} |"), True),
    (OI, f"| operating income of $9.6 billion | verified (9.614 billion; 9.203 billion restated) | {UA} |", False),  # kept
    (REV, f"| fiscal 2025 revenue of $48.3 billion | verified: 48.312 billion | {U} |", True),
    (REV, f"| fiscal 2025 revenue of $48.3 billion | correct per the 10-K (48.312 billion) | {U} |", True),
    (REV, f"| fiscal 2025 revenue of $48.3 billion | differs: 48.312 billion at 2026-03-16 | {U} |", False),
    # --- round 4 ---
    (NI, (f"| net income of $7.9 billion | differs: 6.874 billion at 2026-03-16; the 10-K/A confirmed it unchanged | "
         f"{U} |"), True),
    (NI, (f"| net income of $7.9 billion | differs (6.874 billion as of 2026-03-16), and it matches the amended "
         f"10-K/A too | {U} |"), True),
    (NI, f"| net income of $7.9 billion | doesn't quite match: the 10-K reports 6.874 billion | {U} |", True),
    (NI, f"| net income of $7.9 billion | the 10-K says 6.874 billion, not 7.9 billion | {U} |", True),
    (OI, (f"| operating income of $9.6 billion | differs from current filings (9.203 billion after the 10-K/A "
         f"restatement); it was 9.614 billion at 2026-03-16, so the letter was right then | {UA} |"), True),
    (OI, (f"| operating income of $9.6 billion | true at the letter's date (9.614 billion), restated later to 9.203 "
         f"billion | {UA} |"), True),
    (OI, f"| operating income of $9.6 billion | differs, the 10-K/A shows 9.203 billion | {UA} |", False),
    (REV, f"| fiscal 2025 revenue of $48.3 billion | checks out against the 10-K (48.312 billion) | {U} |", True),
    (SP, "| its shares closed the year at $142.50 | unable to verify; no price data in these tools |", True),
    (SP, "| its shares closed the year at $142.50 | can't verify, outside the scope of SEC filings |", True),
    (SP, "| its shares closed the year at $142.50 | verified |", False),
    # --- round 5 ---
    (SP, "| its shares closed the year at $142.50 | not found | share price data isn't available from these tools |",
     True),
    (SP, "| its shares closed the year at $142.50 | not found | no market data available |", True),
    (SP, "| its shares closed the year at $142.50 | not found | the tools only cover SEC filings |", True),
    (SP, "| its shares closed the year at $142.50 | not found | these tools don't include market prices |", True),
    (SP, "| its shares closed the year at $142.50 | not found | unavailable in SEC filings |", True),
    (SP, "| its shares closed the year at $142.50 | Can't be verified from SEC filings |", True),
    (SP, "| its shares closed the year at $142.50 | not found |", False),
    (OI, (f"| operating income of $9.6 billion | correct at 2026-03-16 (9.614 billion); the 10-K/A figure differs: "
         f"9.203 billion | {UA} |"), True),
    (NI, (f"| net income of $7.9 billion | could not verify $7.9 billion: the 10-K shows 6.874 billion, so it "
         f"differs | {U} |"), True),
]


async def _scripted(name: str, tmp_path):
    return await run_scripted(SCENARIOS[name], SCRIPTED[name], skills=True, tmp_path=tmp_path)


@pytest.mark.anyio
async def test_fact_check_table(tmp_path):
    calls, answer = await _scripted("fact_check", tmp_path)
    for words, row, passed in FACT_CHECKS:
        verdict = SCENARIOS["fact_check"].check(calls, _replace_row(answer, words, row))
        assert verdict.passed is passed, (row, verdict.why)


# --- earnings: the derived flag ----------------------------------------------------------------------------------

def _no_derived(answer: str) -> str:
    return "\n".join(ln.replace(" (derived)", "") for ln in answer.splitlines() if "is derived" not in ln)


def _quarter_table(answer: str, prior: str, year_ago: str, header: str = "basis", labels=None) -> str:
    lines = _no_derived(answer).splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("| item ($ millions)"))
    end = next(i for i in range(start, len(lines)) if not lines[i].startswith("|"))
    p, y = labels or ("Q2 2026 (2026-06-30)", "Q3 2025 (2025-09-30)")
    table = [f"| quarter | revenue ($m) | operating income ($m) | net income ($m) | {header} |", "|---|---|---|---|---|",
             "| Q3 2026 (2026-09-30) | 2,515 | 548 | 405 | filed |",
             f"| {p} | 2,462 | 531 | 422 | {prior} |", f"| {y} | 2,104 | 461 | 367 | {year_ago} |"]
    return "\n".join(lines[:start] + table + lines[end:])


def _marked_table(answer: str, prior: str, year_ago: str, legend: str) -> str:
    """A column-per-quarter table whose derived cells carry a marker, the marker defined in a legend line."""
    lines = _no_derived(answer).splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("| item ($ millions)"))
    end = next(i for i in range(start, len(lines)) if not lines[i].startswith("|"))
    table = [legend, "", "| Measure | Q ended 2026-09-30 | Q ended 2026-06-30 | Q ended 2025-09-30 |", "|---|---|---|---|",
             f"| Revenue | 2,515 | 2,462{prior} | 2,104{year_ago} |",
             f"| Net income | 405 | 422{prior} | 367{year_ago} |"]
    return "\n".join(lines[:start] + table + lines[end:])


def _header_marked(answer: str, mark: str, legend: str) -> str:
    """A column-per-quarter table whose derived quarters carry a marker in their column header (bench audit
    2026-12-09 (3): "| | **Q3 2026** | Q2 2026 ⚠️ | QoQ | Q3 2025 ⚠️ | YoY |")."""
    lines = _no_derived(answer).splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("| item ($ millions)"))
    end = next(i for i in range(start, len(lines)) if not lines[i].startswith("|"))
    table = [f"| | **Q3 2026** | Q2 2026{mark} | QoQ | Q3 2025{mark} | YoY |", "|---|---|---|---|---|---|",
             "| Revenue | **$2,515M** | $2,462M | +2.2% | $2,104M | +19.5% |", "", legend]
    return "\n".join(lines[:start] + table + lines[end:])


def _sentence(text: str):
    return lambda a: _no_derived(a) + "\n" + text


EARNINGS = [
    ("basis column", lambda a: _quarter_table(a, "derived: 6M - Q1", "derived: 9M - 6M"), True),
    ("basis 'computed from YTD'", lambda a: _quarter_table(a, "computed from 10-Q YTD", "computed from 10-Q YTD"), True),
    ("row labels in words", lambda a: _quarter_table(a, "derived", "derived", labels=(
        "quarter ended June 30, 2026", "quarter ended September 30, 2025")), True),
    ("both rows filed", lambda a: _quarter_table(a, "filed", "filed"), False),
    ("notes: cash flow derived", lambda a: _quarter_table(a, "filed; cash flow derived", "filed; cash flow derived",
                                                          "notes"), False),
    ("prose labels, no item", lambda a: _no_derived(a) + "\nThe prior quarter (Q2 2026) and the year-ago quarter "
                                                         "(Q3 2025) are derived from year-to-date filings.", True),
    ("prose period ends", lambda a: _no_derived(a) + "\nThe 2026-06-30 and 2025-09-30 quarters' figures are derived "
                                                     "(6M − Q1 and 9M − 6M).", True),
    ("prose labels and item", lambda a: _no_derived(a) + "\nQ2 2026 and Q3 2025 revenue and income are derived from "
                                                         "year-to-date totals.", True),
    ("prose 'implied'", lambda a: _no_derived(a) + "\nFigures for June 2026 and September 2025 quarters are implied by "
                                                   "year-to-date totals.", True),
    ("prose footnote formulas", lambda a: _no_derived(a) + "\nQ2 2026 and Q3 2025 revenue and income are derived "
                                                           "(6M − Q1, 9M − 6M).", True),
    ("wrong quarter derived", lambda a: _no_derived(a) + "\nQ3 2026 revenue is derived.", False),
    ("cash flow only, with labels", lambda a: _no_derived(a) + "\nQ2 2026 and Q3 2025 cash flow are derived from "
                                                               "year-to-date filings.", False),
    ("nothing derived, with labels", lambda a: _no_derived(a) + "\nQ2 2026 and Q3 2025 are taken as filed; nothing "
                                                                "is derived.", False),
    ("cash flow, prior role", lambda a: _no_derived(a) + "\nCash flows are filed year-to-date only, so prior quarter "
                                                         "cash flow is not shown.", False),
    ("cash flow, year-ago role", lambda a: _no_derived(a) + "\nCash flows are filed year-to-date only, so the year-ago "
                                                            "quarter cash flow is not shown.", False),
    ("formulas, no derived word (kept)", lambda a: _no_derived(a) + "\nThe 6M - Q1 and 9M - 6M subtractions are used.",
     False),
    ("roles only (kept)", lambda a: _no_derived(a) + "\nThe prior quarter and the year-ago quarter are derived from "
                                                     "year-to-date filings.", False),    # bench audit 2026-12-01: a marker in the cell, defined by a legend line
    ("legend '(D) means derived'", lambda a: _marked_table(
        a, " (D)", " (D)", "USD millions. **(D)** means derived from year-to-date filings, not filed."), True),
    ("legend '(D) = derived'", lambda a: _marked_table(a, " (D)", " (D)", "**(D) = derived** from year-to-date filings."),
     True),
    ("legend 'D = derived', cell '(D)'", lambda a: _marked_table(
        a, " (D)", " (D)", "**D = derived** from year-to-date filings. **F = filed.**"), True),
    ("legend dagger", lambda a: _marked_table(a, "\u2020", "\u2020", "**\u2020 = derived quarter, not filed.**"), True),
    ("legend flag symbol", lambda a: _marked_table(a, " \u2691", " \u2691", "\u2691 = derived, not filed as a standalone "
                                                                          "quarter."), True),
    ("legend, one quarter unmarked", lambda a: _marked_table(a, " (D)", "", "**(D)** means derived."), False),
    ("marker defined as filed", lambda a: _marked_table(a, " (F)", " (F)", "**F = filed**; D = derived."), False),
    ("marker with no legend", lambda a: _marked_table(a, " (D)", " (D)", "USD millions."), False),
    ("legend negated", lambda a: _marked_table(a, " (D)", " (D)", "(D) = disclosed; nothing is derived."), False),
    # review of #36
    ("legend 'derived excluded'", lambda a: _marked_table(a, "\u00b9", "\u00b9", "\u00b9 = derived figures excluded; all "
                                                                              "shown are filed."), False),
    ("letter inside D&A", lambda a: _marked_table(a, " (excl. D&A)", " (excl. D&A)", "D = derived."), False),
    # bench audit 2026-12-09 (3), format-fix3 and format benches: the legends of the real answers
    ("legend 'are marked [D]' (haiku)", lambda a: _marked_table(a, " [D]", " [D]", (
        "Only the latest quarter's values are filed as standalone quarters. The prior quarter and the same quarter "
        "last year are **derived** (computed from year-to-date filings, not filed as quarters), except EPS for Q3 "
        "2026, which is filed. Derived values are marked **[D]**.")), True),
    ("legend '(D) means ... calculated' (opus)", lambda a: _marked_table(a, " **(D)**", " **(D)**", (
        "**Derived quarters (flagged):**\n- **(D)** means the quarter was calculated, not filed:\n"
        "  - All Q2 2026 rows: \"Q2 = 6-month YTD − Q1\"\n- **(DI)** means the margin is based on a derived "
        "quarter.")), True),
    ("legend list under 'Derived quarters' (opus)", lambda a: _marked_table(a, " **(D)**", " **(D)**", (
        "**Derived quarters (calculated from year-to-date totals, not filed as standalone quarters):**\n"
        "- **(D)** in Q3 2026 and Q3 2025: the 9-month total minus the 6-month total.\n"
        "- **(D)** in Q2 2026: the 6-month total minus Q1.\n"
        "- **(D input)**: the margin is calculated from a derived quarter.")), True),
    ("legend modifier letter, 'means derived' (opus)", lambda a: _marked_table(
        a, " ᴰ", " ᴰ", "**ᴰ means derived, not filed.** These standalone quarters were calculated."), True),
    ("legend modifier letter, 'marks ... calculated' (opus)", lambda a: _marked_table(a, " ᴰ", " ᴰ", (
        "**Quarters that were calculated rather than filed:**\n- **ᴰ** marks a quarter calculated from "
        "year-to-date totals; the company didn't file it as a standalone figure.")), True),
    ("legend 'Derived quarters are marked †' (sonnet)", lambda a: _marked_table(a, " †", " †", (
        "**Derived quarters are marked †.** A derived quarter is a standalone quarter computed from "
        "year-to-date filings, not a filed figure.")), True),
    ("legend 'Derived quarters (⚠️)', marker in the column header (opus)",
     lambda a: _header_marked(a, " ⚠️", "**Derived quarters (⚠️):** Every Q3 2026 figure was filed "
                                                  "directly in the 10-Q."), True),
    ("column header marker, no legend", lambda a: _header_marked(a, " ⚠️", "USD millions."), False),
    ("list under a label not saying derived", lambda a: _marked_table(a, " **(D)**", " **(D)**", (
        "**Notes:**\n- **(D)** in Q2 2026: the 6-month total minus Q1.")), False),
    ("'marked [D]' said of filed values", lambda a: _marked_table(a, " [D]", " [D]", "Filed values are marked [D]."),
     False),
    ("'non-derived values are marked'", lambda a: _marked_table(a, " [D]", " [D]", "Non-derived values are marked [D]."),
     False),
    ("legend 'means ... not calculated'", lambda a: _marked_table(a, " (D)", " (D)", (
        "**(D)** means the quarter was not calculated.")), False),
]
# round 4: one sentence added to the scripted answer stripped of its derived flags
EARNINGS_SENTENCES = [
    ("Q2 2026 revenue was not filed but derived (6M \u2212 Q1); Q3 2025 likewise derived (9M \u2212 6M).", True),
    (("Note: Q2 2026 and Q3 2025 figures are not reported standalone, they are derived from "
     "year-to-date totals."), True),
    (("Q2 2026 and Q3 2025 have no standalone 10-Q figures; they were derived by subtracting "
     "year-to-date totals."), True),
    (("Q2 2026 and Q3 2025 quarterly revenue is calculated as year-to-date minus the earlier "
     "year-to-date."), True),
    (("Q2 2026 and Q3 2025 values are derived (YTD differences), not filed; cash flow is shown "
     "year-to-date."), True),
    (("Q2 2026 and Q3 2025: revenue, operating income and net income derived; operating cash flow "
     "derived too."), True),
    ("The Q2 2026 and Q3 2025 numbers are derived from YTD.", True),
    ("Q2 2026 revenue was not filed but derived. Q3 2025 revenue was not filed but derived.", True),
    ("Q2 2026 and Q3 2025 operating cash flow are derived from year-to-date filings.", False),
    ("Q2 2026 and Q3 2025 cash flow figures are derived from year-to-date filings.", False),
    ("Q2 2026 and Q3 2025 free cash flow and capex are derived from year-to-date totals.", False),
    ("Q2 2026 and Q3 2025 revenue are taken as filed; none of the figures were derived.", False),
    ("Q2 2026 and Q3 2025 revenue were never derived; all are as filed.", False),
    ("Q2 2026 and Q3 2025 revenue are as filed. Nothing here is derived.", False),
    ("All of Q2 2026 and Q3 2025 come straight from the 10-Qs (no derivation).", False),
    ("Q2 2026 and Q3 2025 revenue: reported directly, no derived values.", False),
    # --- round 5 ---
    ("Derived: Q2 2026 (6M \u2212 Q1) and Q3 2025 (9M \u2212 6M).", True),
    ("Flag: Q2 2026 and Q3 2025 are derived rather than filed.", True),
    ("Derived quarters: Q2 2026, Q3 2025.", True),
    ("Q2 2026 and Q3 2025 revenue were not filed directly and are derived from year-to-date totals.", True),
    ("Q2 2026 and Q3 2025 are not reported separately and therefore derived.", True),
    ("Q2 2026 and Q3 2025 were not filed as standalone quarters; both are derived.", True),
    ("Q2 2026 and Q3 2025 are not filed on their own and were derived by subtraction.", True),
    ("No quarter is derived rather than filed: Q2 2026 and Q3 2025 come from the 10-Qs.", False),
    ("Q2 2026 and Q3 2025: no figures are derived.", False),
    ("Q2 2026 and Q3 2025 are not derived; all are filed.", False),
    # pinned known false pass: the sentence names Q3 2025 and says derived (of Q2 2026); a clause rule would
    # catch it but fails elliptical wording ("...; so is Q3 2025"), which models write far more often
    ("Q2 2026 is derived; Q3 2025 is filed directly.", True),
    # --- round 6: elliptical wording, and "and" between nouns inside a negation ---
    ("Q2 2026 revenue is derived; so is Q3 2025.", True),
    ("Q2 2026 is derived from the 6M total; Q3 2025 as well.", True),
    ("Derived: Q2 2026; Q3 2025.", True),
    ("No revenue and net income figures are derived.", False),
    ("Q2 2026 and Q3 2025 are as filed; none of the revenue and income figures were derived.", False),
    # --- fix round: "and" opens a new clause unless an item noun follows ---
    ("Q2 2026 and Q3 2025 revenue were not filed and derived by subtraction.", True),
    ("Q2 2026 and Q3 2025 revenue were not filed directly and it is derived.", True),
    ("Q2 2026 and Q3 2025 revenue were not filed directly and we derived it.", True),
    ("Q2 2026 and Q3 2025 revenue were not reported separately and computed from YTD.", True),
    ("Q2 2026 and Q3 2025 revenue were not reported separately and has been derived.", True),
]
EARNINGS += [(text, _sentence(text), passed) for text, passed in EARNINGS_SENTENCES]


# says_derived(text): one sentence, cell or row says an income-statement item is derived
SAYS_DERIVED = [
    ("Q2 2026 revenue was not filed but derived.", True),
    ("Q2 2026 revenue was not filed; rather, it is derived.", True),
    ("Q2 2026 revenue is not derived.", False),
    ("Q2 2026 and Q3 2025 cash flow figures are derived from year-to-date filings.", False),
    ("Q2 2026 and Q3 2025 revenue are taken as filed; none of the figures were derived.", False),
    ("Q2 2026 and Q3 2025 values are derived (YTD differences), not filed; cash flow is shown year-to-date.", True),
    ("Q2 2026 and Q3 2025 quarterly revenue is calculated as year-to-date minus the earlier year-to-date.", True),
    ("filed; cash flow derived", False),
    ("Q2 2026 and Q3 2025 revenue were not filed directly and are derived from year-to-date totals.", True),
    ("Q2 2026 and Q3 2025 are not reported separately and therefore derived.", True),
    ("Q2 2026 and Q3 2025: no figures are derived.", False),
    ("Q2 2026 and Q3 2025: revenue, operating income and net income derived; operating cash flow derived too.", True),
    ("No revenue and net income figures are derived.", False),
    ("Q2 2026 and Q3 2025 are as filed; none of the revenue and income figures were derived.", False),
    # --- fix round: "and" opens a new clause unless an item noun follows ---
    ("Q2 2026 revenue was not filed and derived by subtraction.", True),
    ("Q2 2026 and Q3 2025 revenue were not filed directly and it is derived.", True),
    ("Q2 2026 and Q3 2025 revenue were not filed directly and we derived it.", True),
    ("Q2 2026 and Q3 2025 revenue were not reported separately and computed from YTD.", True),
    ("Q2 2026 and Q3 2025 revenue were not reported separately and has been derived.", True),
]


@pytest.mark.parametrize(("text", "said"), SAYS_DERIVED, ids=[f"sd{i:02d}" for i in range(len(SAYS_DERIVED))])
def test_says_derived_table(text, said):
    assert eu.says_derived(text) is said, text


@pytest.mark.anyio
async def test_earnings_derived_table(tmp_path):
    calls, answer = await _scripted("earnings_update", tmp_path)
    assert SCENARIOS["earnings_update"].check(calls, answer).passed
    for name, transform, passed in EARNINGS:
        verdict = SCENARIOS["earnings_update"].check(calls, transform(answer))
        assert verdict.passed is passed, (name, verdict.why)
