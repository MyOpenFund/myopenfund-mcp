"""Ready-to-copy text for the companies rows (code detects, the model explains): `display` next to a
value, `derived_note` next to a `derived` mark. Pure functions of what a row already holds; the
`filing_url` of a row is ``store.filing_url``.

`display` rules (one place, unit-tested):

- a currency (3 upper-case letters): >= 1e9 in bn, >= 1e6 in M, at least three significant digits
  (two decimals below 10: ``$2.52bn``, one above: ``$198.3bn``), else the plain amount
  (two decimals when not whole); USD with a leading ``$`` (``$198.3bn``, ``-$12.3bn``, ``$512.3M``,
  ``$12,345``), any other currency with its code after the amount (``198.3bn EUR``), never a ``$``.
  A value takes the largest tier it reaches, the next one up when it would read 1,000.0 (999,960,000
  USD is ``$1.00bn``, 960,000,000 is ``$960.0M``); bn is the top tier (``$3,245.1bn``).
- ``<currency>/shares``: two decimals per share (``$6.13/share``, ``4.56 EUR/share``); ``shares``:
  counts scaled as money (``15.2bn shares``).
- company-corpus's metric units: ``%`` (already a percentage, one decimal: ``36.2%``), ``x`` (two
  decimals, ``1.85x``), ``days`` (one decimal, ``45.3 days``). A value is shown as a percentage only
  when its unit says ``%``: XBRL ``pure`` stays a plain number.
- any other unit: the number, then the unit.

Negatives keep their sign; a non-zero value that would round to zero shows two significant digits
(``0.004x``); no finite value -> None.
"""
from __future__ import annotations

import re
from decimal import Decimal

_CURRENCY = re.compile(r"[A-Z]{3}")
_PER_SHARE = re.compile(r"([A-Z]{3})/shares?")
#: (threshold, label), largest first: the scale tiers of money and share counts
_TIERS = ((Decimal(10) ** 9, "bn"), (Decimal(10) ** 6, "M"))

#: concept rows: the derived quarter's formula (company-corpus's FORMULA_Q2/Q3/Q4) -> its note
_FORMULAS = {
    "6M - Q1": "Q2 = 6-month YTD - Q1",
    "9M - 6M": "Q3 = 9-month YTD - 6-month YTD",
}
_NOT_FILED = "derived (not filed): "


def _number(value: Decimal, decimals: int, *, strip: bool = False) -> str:
    """``value`` with thousands separators and ``decimals`` decimals (trailing zeros dropped when
    ``strip``); a non-zero value that would show as zero keeps two significant digits instead."""
    text = f"{value:,.{decimals}f}"
    if value != 0 and not any(c in "123456789" for c in text):
        return format(Decimal(f"{value:.2g}"), "f")
    if strip and "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _scaled(value: Decimal, digits: int = 1) -> tuple[str, str | None]:
    """(number, tier label or None): the largest tier the value reaches, at least three significant
    digits (two decimals below 10 of the tier: $2.52bn next to $2.46bn, one above: $198.3bn; at least
    ``digits``), moved one tier up when it would read 1,000.0 (999,960,000 is 1.00 bn; 960,000,000
    stays 960.0 M); below the smallest tier, the plain amount."""
    for i, (threshold, label) in enumerate(_TIERS):
        if abs(value) >= threshold:
            if i > 0 and abs(round(value / threshold, digits)) >= 1000:
                threshold, label = _TIERS[i - 1]
            scaled = value / threshold
            return _number(scaled, max(digits, 2 if abs(round(scaled, 1)) < 10 else 1)), label
    return _number(value, 0 if value == value.to_integral_value() else 2), None


def display_value(value, unit: str | None, *, digits: int = 1) -> str | None:
    """The row's value as a reader writes it, with its unit (rules in the module docstring);
    ``digits``: the decimals of a value scaled to bn or M."""
    if value is None or isinstance(value, bool):
        return None
    try:
        v = value if isinstance(value, Decimal) else Decimal(str(value))
    except (ArithmeticError, ValueError, TypeError):
        return None
    if not v.is_finite():
        return None
    if v == 0:
        v = abs(v)  # no "-$0"
    unit = unit or ""
    if _CURRENCY.fullmatch(unit):
        number, tier = _scaled(v, digits)
        if unit == "USD":  # -$12.3bn
            return f"{'-' if number.startswith('-') else ''}${number.lstrip('-')}{tier or ''}"
        return f"{number}{tier or ''} {unit}"
    if per_share := _PER_SHARE.fullmatch(unit):
        number, currency = _number(v, 2), per_share.group(1)
        if currency == "USD":
            return f"{'-' if number.startswith('-') else ''}${number.lstrip('-')}/share"
        return f"{number} {currency}/share"
    if unit == "shares":
        number, tier = _scaled(v, digits)
        return f"{number}{tier or ''} shares"
    if unit == "%":
        return f"{_number(v, 1)}%"
    if unit == "x":
        return f"{_number(v, 2)}x"
    if unit == "days":
        return f"{_number(v, 1)} days"
    number = _number(v, 0 if v == v.to_integral_value() else 4, strip=True)
    return f"{number} {unit}" if unit and unit != "pure" else number


def unit_currency(unit: str | None) -> str | None:
    """The currency a unit names: ``EUR`` for ``EUR`` and ``EUR/shares``; None for ``shares``, ``pure``..."""
    unit = unit or ""
    if _CURRENCY.fullmatch(unit):
        return unit
    per_share = _PER_SHARE.fullmatch(unit)
    return per_share.group(1) if per_share else None


def _day(value) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _exact(value, digits: int) -> bool:
    """``value`` scaled to its tier (bn, M) shows exactly with ``digits`` decimals."""
    try:
        v = abs(value if isinstance(value, Decimal) else Decimal(str(value)))
    except (ArithmeticError, ValueError, TypeError):
        return True
    if not v.is_finite():
        return True
    scaled = next((v / t for t, _ in _TIERS if v >= t), v)
    return scaled == round(scaled, digits)


#: an input's ``frequency`` -> how a derived note names it
_INPUT_NAMES = {"ytd9": "9-month YTD", "semiannual": "6-month YTD", "quarterly": "quarter", "annual": "FY"}


def _inputs(candidate: dict) -> str:
    """What sets a candidate apart: its earlier inputs (the later one, first, is usually shared),
    each with its period end and filing."""
    parts = [f"{_INPUT_NAMES.get(i.get('frequency'), i.get('frequency') or 'input')} to "
             f"{_day(i.get('valid_date'))} from {i.get('filing_ref') or 'an unknown filing'}"
             for i in (candidate.get("inputs") or [])[1:] if isinstance(i, dict)]
    return f" with the {', '.join(parts)}" if parts else ""


def derived_note(row: dict) -> str | None:
    """One sentence on the row's ``derived`` mark (None when it has none), from the row alone:
    ``derived``, ``period_end``, ``unit``, and on gap rows ``candidates`` / ``ambiguous_inputs``."""
    mark = row.get("derived")
    if not mark:
        return None
    if mark == "FY - 9M":
        end = row.get("period_end")
        year = end.year if hasattr(end, "year") else str(end or "")[:4]
        year = f"FY{year}" if str(year).isdigit() else "FY"
        return f"{_NOT_FILED}Q4 = {year} - 9-month YTD"
    if mark in _FORMULAS:
        return _NOT_FILED + _FORMULAS[mark]
    if mark == "derived":  # company-corpus's DERIVED_UNKNOWN: a derived quarter whose formula was lost
        return _NOT_FILED + "quarter computed from year-to-date values"
    if mark == "derived input":
        return "rests on a derived quarter (computed from year-to-date values, not filed)"
    if mark == "ambiguous":
        candidates = row.get("candidates") or []
        if not candidates:
            return "disputed, no value: see candidates"
        unit = row.get("unit")
        # decimals that round no candidate (up to 3): $3.95bn, never $4.0bn next to $3.6bn
        digits = next((d for d in (1, 2) if all(_exact(c.get("value"), d) for c in candidates)), 3)
        shown = [display_value(c.get("value"), unit, digits=digits) or "no value" for c in candidates]
        listed = "; ".join(f"{v} = {c.get('formula') or 'an unknown formula'}{_inputs(c)}"
                           for v, c in zip(shown, candidates, strict=True))
        n = len(candidates)
        return f"disputed, no value: {n} candidate{'s' if n > 1 else ''} ({listed}); none is confirmed by the filings: give each; see candidates"
    if mark == "ambiguous input":
        inputs = row.get("ambiguous_inputs") or []
        named = ", ".join(f"{i.get('concept')} {_day(i.get('period_end'))}" for i in inputs)
        return f"no value: rests on a disputed quarter{f' ({named})' if named else ''}; see ambiguous_inputs"
    return _NOT_FILED + str(mark)


__all__ = ["derived_note", "display_value", "unit_currency"]
