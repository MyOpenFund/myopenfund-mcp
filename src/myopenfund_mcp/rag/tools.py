"""The `rag` toolset: search the passages of the embedded corpus.

One call has ONE time budget (`rag_call_timeout_s`), its wait for a free slot included. At most
`rag_max_concurrency` searches run at once, in threads of the toolset's own: the calls in excess wait
in the event loop, and a hanging Qdrant takes no thread from the other toolsets. A call whose
budget ends answers `[rag_unavailable]`: `busy` when it never got a slot, `timeout` when its search
was still running. That search keeps its slot until it really ends (one request to Qdrant never
outlasts `rag_qdrant_timeout`), so abandoned threads cannot pile up.

The arguments a client gets wrong most often are checked here, before anything else, and refused
in the terms of the JSON the client must send.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Annotated, Any

import anyio
from fastmcp import FastMCP
from pydantic import Field, WithJsonSchema

from ..auth import tier_check
from ..config import Settings
from ..errors import INVALID_ARGUMENT, LIMIT_EXCEEDED, tool_error
from ..paging import cap_result, jsonable, result_chars
from .backend import RagBackend, unavailable

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
MAX_QUERY_CHARS = 2000  # longer queries are refused by schema validation (the model reads 512 tokens)
MAX_CODE_CHARS = 64
MAX_CODES = 50
MAX_DATE_CHARS = 40  # room for a malformed date to reach the coded error instead of the schema's
CODE_ARGUMENTS = ("source_codes", "doc_types", "languages")
DATE_ARGUMENTS = ("date_from", "date_to")

# Corpus-neutral on purpose: what the collection holds and what its codes mean is the deployment's to
# say, in MOF_RAG_DESCRIPTION_NOTES (appended below) -- the codes themselves are read from the collection.
SEARCH_DESCRIPTION = """Search the embedded documents by meaning and get the most relevant PASSAGES \
(text excerpts), best first. It returns source text only; it does not write an answer. Not for listing or \
counting documents, nor for data series: see server_info for other toolsets, if any.

Arguments:
- query (required): a question or topic in plain language.
- source_codes, doc_types, languages: JSON arrays of strings (an array even for a single code). Each \
string is an exact code listed in server_info (rag.source_codes, rag.doc_types, rag.languages): case \
matters. An unknown code is refused with the valid ones listed, never corrected.
- date_from, date_to: date bounds, "YYYY-MM-DD", both inclusive. With a bound set, {dates}; documents \
without a date are left out unless include_undated is true.
- limit: number of passages, from 1 to {max_limit}; omitted = {default_limit}.
Values of one array combine as OR, arguments as AND. Omit an argument to leave it \
unrestricted; never send an empty array.

Result: {{query, filters, count, hits}}. Each hit: rank, score (cosine, higher is closer), text, doc_id, \
title, date, date_precision, date_kind, source_code, doc_type, language, page, chunk_number, citation. \
`date_precision` (day, month, year or null) says how much of `date` is known: a month or a year is \
written as its first day. `date_kind` (such as publication or meeting, or null) says what the date marks. \
`page`, where the passage starts, is counted from 1 (null without pages). Quote `text` and cite each \
passage with its `citation`, a ready-made reference: title, then source and document-type codes and date \
in brackets, then the page, each part the document lacks left out. Hits may share a document. Pass on a hit's `warning`, if any."""

QUERY_DESCRIPTION = "What to look for, in plain language (a question or a topic). Required."
# No example value on purpose: a small model sends a placeholder as it is written.
SOURCE_CODES_DESCRIPTION = ("Sources to keep: JSON array of strings, each an exact code copied from "
                            "server_info's rag.source_codes; omitted = all")
DOC_TYPES_DESCRIPTION = ("Document types to keep: JSON array of strings, each an exact code copied from "
                         "server_info's rag.doc_types; omitted = all")
LANGUAGES_DESCRIPTION = ("Languages to keep: JSON array of strings, each an exact code copied from "
                         "server_info's rag.languages; omitted = all")
# What a date bound does with a document known only to the month or the year, per date filter mode.
# `auto` says what it does once the collection's intervals are indexed (until then it is `legacy`).
DATE_MATCHING = {
    "auto": "a document known only to the month or the year matches any range overlapping its period",
    "interval": "a document known only to the month or the year matches any range overlapping its period",
    "legacy": "a document known only to the month or the year is found only on its period's first day",
}
# In the arguments, not the tool description, which stays under its 1800 characters (README); so does the
# include_undated rule, which the description states only in its date sentence.
DATE_BOUND_SUBJECT = ("The bounds filter the document's own date, which may be a meeting or period date (see "
                      "date_kind), not when it was published: they select what a document is about, not what was "
                      "known as of a date.")
DATE_FROM_DESCRIPTION = "Earliest date, YYYY-MM-DD, inclusive. " + DATE_BOUND_SUBJECT
DATE_TO_DESCRIPTION = "Latest date, YYYY-MM-DD, inclusive. " + DATE_BOUND_SUBJECT
INCLUDE_UNDATED_DESCRIPTION = ("JSON boolean true or false (not a string). true: with date_from or date_to set, "
                               "also keep the documents without a date; default false; no effect without a "
                               "date bound")
LIMIT_DESCRIPTION = ("Number of passages; omitted = server default; a value above the server maximum is "
                     "refused, not lowered")

Code = Annotated[str, Field(max_length=MAX_CODE_CHARS)]
# Published as an array of strings and nothing else. A bare string (a frequent mistake of small models:
# "ecb" or '["ecb"]' for ["ecb"]) is still let through to the tool, which refuses it with a coded message
# saying what to write, instead of the framework's uncoded schema error.
Codes = Annotated[
    Annotated[list[Code], Field(max_length=MAX_CODES)] | Annotated[str, Field(max_length=MAX_QUERY_CHARS)],
    WithJsonSchema({"type": "array", "items": {"type": "string", "maxLength": MAX_CODE_CHARS},
                    "maxItems": MAX_CODES}),
]
Day = Annotated[str, Field(max_length=MAX_DATE_CHARS)]
# Published as a JSON boolean and nothing else, but anything is let through to the tool, which refuses a
# value that is not true or false (the string "true", 1) with a coded message, instead of the framework
# turning "false" into False, or "no" into a refusal without a code. null is the default, false.
Flag = Annotated[Any, WithJsonSchema({"type": "boolean", "description": INCLUDE_UNDATED_DESCRIPTION})]

_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# A stored date, possibly followed by a time: what a citation can shorten to its month or its year.
_STORED_DAY = re.compile(r"([0-9]{4})-([0-9]{2})-[0-9]{2}(?![0-9])")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
_CODE_IN_A_STRING = re.compile(r"""[^\s,\[\]'"]+""")
MAX_EXAMPLE_CODES = 3


def search_description(settings: Settings) -> str:
    """The tool's description: the limits of this deployment, then its notes on the collection."""
    text = SEARCH_DESCRIPTION.format(max_limit=settings.rag_max_limit, default_limit=settings.rag_default_limit,
                                     dates=DATE_MATCHING[settings.rag_date_filter_mode])
    notes = settings.rag_description_notes.strip()
    return f"{text}\n\nAbout this collection: {notes}" if notes else text


def _array_example(value: str) -> str:
    """The JSON array a client that sent the string `value` meant, as an example of what to write:
    '["ecb"]' for `ecb` as well as for the array already written as a string, `["ecb"]`."""
    codes = [code for code in _CODE_IN_A_STRING.findall(value) if len(code) <= MAX_CODE_CHARS]
    return json.dumps(codes[:MAX_EXAMPLE_CODES] or ["code"], ensure_ascii=False)


def _searchable(text: str) -> bool:
    """rag-engine's rule: at least one letter, number, symbol or punctuation mark."""
    return any(unicodedata.category(character)[0] in "LNSP" for character in text)


def check_arguments(query: str, codes: dict, dates: dict) -> None:
    """Refuse, in the client's terms (JSON, never Python), what rag-engine would refuse in its own."""
    if not query.strip():
        raise tool_error(INVALID_ARGUMENT, "query must be a non-blank string: a question or a topic")
    if not (_searchable(query) and _searchable(unicodedata.normalize("NFKD", query))):
        raise tool_error(INVALID_ARGUMENT, "query has no searchable character: it must hold at least one "
                                           "letter, number, symbol or punctuation mark")
    for name, value in codes.items():
        if value is None:
            continue
        if isinstance(value, str):
            raise tool_error(INVALID_ARGUMENT, f"{name} must be a JSON array of strings, e.g. "
                                               f"{_array_example(value)}; omit it for no restriction")
        if not value:
            raise tool_error(INVALID_ARGUMENT, f'{name} is an empty array, which could mean "match nothing" as '
                                               'well as "no restriction": omit the argument for no restriction')
        if not all(item.strip() for item in value):
            raise tool_error(INVALID_ARGUMENT, f"{name} must hold non-blank strings")
    days = {}
    for name, value in dates.items():
        if value is None:
            continue
        if _DATE.fullmatch(value) is None:
            raise tool_error(INVALID_ARGUMENT, f'{name} must be "YYYY-MM-DD", e.g. "2016-03-10"')
        try:
            days[name] = dt.date.fromisoformat(value)
        except ValueError:
            raise tool_error(INVALID_ARGUMENT, f"{name} is not a date of the calendar: "
                                               f"{json.dumps(value)}") from None
    if len(days) == 2 and days["date_from"] > days["date_to"]:
        raise tool_error(INVALID_ARGUMENT, f"date_from ({dates['date_from']}) is after date_to ({dates['date_to']})")


def check_flag(name: str, value) -> bool:
    """A JSON boolean: true or false, never guessed from a string or a number; null is the default."""
    if value is None:
        return False
    if type(value) is not bool:
        shown = json.dumps(value, ensure_ascii=False) if isinstance(value, (str, int, float)) else "a " + {
            list: "JSON array", dict: "JSON object"}.get(type(value), "value of another type")
        if len(shown) > 40:
            shown = shown[:37] + "..."
        raise tool_error(INVALID_ARGUMENT, f"{name} must be a JSON boolean, true or false without quotes, "
                                           f"not {shown}; omit it for false")
    return value


def human_page(page) -> int | None:
    """The page as a reader counts it: stored pages are counted from 0. None without a usable page."""
    return page + 1 if type(page) is int and page >= 0 else None


def cited_date(date, precision) -> str | None:
    """The date as a citation writes it: "July 2016" for a `month` precision, "2016" for a `year` one (the
    producers store the first day of the period), the stored date itself for `day`, for an unknown or
    unexpected precision, and for a date that does not start with YYYY-MM-DD. None without a date."""
    if not date:
        return None
    text = str(date)
    match = _STORED_DAY.match(text)
    if match is not None and precision == "year":
        return match.group(1)
    if match is not None and precision == "month" and 1 <= int(match.group(2)) <= 12:
        return f"{MONTHS[int(match.group(2)) - 1]} {match.group(1)}"
    return text


# What a reader of a text taken from an open dataset must know before quoting a figure: the standing note, of a text
# proven to be the dataset's (which is no proof that the dataset read the page right), and the warning of one that is not.
DATASET_NOTE = ("This text is identical to the open dataset's text, which is not the original page: a figure can be glued to "
                "its footnote number (450,000 with note 1 reads 450,0001). Check figures in the original document before "
                "using them.")
TEXT_WARNING = ("This text comes from an open dataset and is not proven identical to the original: a fraction or a "
                "footnote number may be glued to a figure. Check figures in the original document before using them.")


def citation(hit: dict) -> str:
    """`<title> (<source_code> <doc_type>, <date>), p. <page>`, each missing part left out; the date at its
    precision (`cited_date`). For a text taken from an open dataset, then ` [text: <credit>]`: the source code
    names the authority the document was filed with, not where this copy of its text comes from."""
    label = hit.get("title") or hit.get("doc_id") or "untitled document"
    origin = " ".join(str(part) for part in (hit.get("source_code"), hit.get("doc_type")) if part)
    date = cited_date(hit.get("date"), hit.get("date_precision"))
    details = ", ".join(str(part) for part in (origin, date) if part)
    page = human_page(hit.get("page"))
    credit = hit.get("markdown_source") and (hit.get("attribution") or hit["markdown_source"])
    return (f"{label}{f' ({details})' if details else ''}{f', p. {page}' if page is not None else ''}"
            f"{f' [text: {credit}]' if credit else ''}")


def text_origin(hit: dict) -> dict:
    """The keys of a hit whose text was taken from an open dataset; none for any other hit. ``exact``: identical to the
    dataset's text. A payload that does not say the text is exact is one that does not know: it gets the warning."""
    dataset = hit.get("markdown_source")
    if not dataset:
        return {}
    exact = hit.get("text_exact") is True
    return {"text_origin": {"dataset": dataset, "attribution": hit.get("attribution"), "exact": exact},
            "source_url": hit.get("source_url"), "warning": DATASET_NOTE if exact else TEXT_WARNING}


def shape_hit(rank: int, hit: dict) -> dict:
    """One hit as the client sees it. Never `point_id` (a 64-bit integer, which JSON clients in
    JavaScript cannot hold) nor the whole payload."""
    return {"rank": rank, "score": round(float(hit["score"]), 4), "text": hit.get("text"),
            "doc_id": hit.get("doc_id"), "title": hit.get("title"), "date": hit.get("date"),
            # Null when the payload has none: the normal case for a collection written before the producers
            # stated them.
            "date_precision": hit.get("date_precision"), "date_kind": hit.get("date_kind"),
            "source_code": hit.get("source_code"), "doc_type": hit.get("doc_type"),
            "language": hit.get("language"), "page": human_page(hit.get("page")),
            "chunk_number": hit.get("chunk_number"), "citation": citation(hit), **text_origin(hit)}


def _result(query: str, filters: dict, hits: list[dict]) -> dict:
    return {"query": query, "filters": filters, "count": len(hits), "hits": hits}


def capped(query: str, filters: dict, hits: list[dict], settings: Settings) -> dict:
    """The result, or `[result_too_large]` naming the largest limit that fits: refused, never cut."""
    payload = jsonable(_result(query, filters, hits))
    hint = "ask for a smaller limit"
    if result_chars(payload) > settings.max_result_chars:
        fits = next((n for n in range(len(hits) - 1, 0, -1)
                     if result_chars(_result(query, filters, payload["hits"][:n])) <= settings.max_result_chars), 0)
        hint = (f"ask again with limit={fits} or less" if fits else
                "even the first passage does not fit; narrow the query or ask the operator to raise the cap")
    return cap_result(payload, settings, hint=hint)


def build_rag_toolset(backend: RagBackend, settings: Settings, *, auth_enabled: bool) -> FastMCP:
    rag = FastMCP("rag", mask_error_details=True)
    read = tier_check("read", auth_enabled=auth_enabled)
    budget = settings.rag_call_timeout_s
    # The toolset's own threads, never more than the limit: a search that outlives its call (a hanging
    # Qdrant) keeps one until it ends, and the calls waiting for one wait in the event loop.
    workers = ThreadPoolExecutor(max_workers=settings.rag_max_concurrency, thread_name_prefix="mof-rag")

    @rag.tool(auth=read, annotations=READ_ONLY, description=search_description(settings))
    async def search(
        query: Annotated[str, Field(description=QUERY_DESCRIPTION, max_length=MAX_QUERY_CHARS)],
        source_codes: Annotated[Codes | None, Field(description=SOURCE_CODES_DESCRIPTION)] = None,
        doc_types: Annotated[Codes | None, Field(description=DOC_TYPES_DESCRIPTION)] = None,
        date_from: Annotated[Day | None, Field(description=DATE_FROM_DESCRIPTION)] = None,
        date_to: Annotated[Day | None, Field(description=DATE_TO_DESCRIPTION)] = None,
        include_undated: Flag = False,
        languages: Annotated[Codes | None, Field(description=LANGUAGES_DESCRIPTION)] = None,
        limit: Annotated[int | None, Field(description=LIMIT_DESCRIPTION)] = None,
    ) -> dict:
        maximum = settings.rag_max_limit
        wanted = settings.rag_default_limit if limit is None else limit
        if wanted < 1:
            raise tool_error(INVALID_ARGUMENT, f"limit must be an integer between 1 and {maximum}")
        if wanted > maximum:
            raise tool_error(LIMIT_EXCEEDED, f"limit {wanted} is above the maximum of {maximum}: "
                                             f"ask for at most {maximum} passages")
        codes = {"source_codes": source_codes, "doc_types": doc_types, "languages": languages}
        dates = {"date_from": date_from, "date_to": date_to}
        check_arguments(query, codes, dates)
        # Without a date bound it changes nothing: accepted, not refused (a small model sends it anyway).
        flags = {"include_undated": check_flag("include_undated", include_undated)}
        # The backend is blocking (model inference, HTTP to Qdrant): it runs off the event loop.
        job = workers.submit(partial(backend.search, query=query, filters={**codes, **dates, **flags},
                                     limit=wanted, max_limit=maximum, deadline=time.monotonic() + budget))
        with anyio.move_on_after(budget) as scope:
            applied, hits = await asyncio.wrap_future(job)
        if scope.cancelled_caught:
            # cancel() succeeds only for a search that has not started: it never will.
            raise unavailable("busy" if job.cancel() else "timeout")
        return capped(query, applied, [shape_hit(rank, hit) for rank, hit in enumerate(hits, start=1)], settings)

    return rag
