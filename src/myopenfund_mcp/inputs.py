"""Size bounds on the list inputs of the tools, checked by the schema before a tool runs (deep review
2026-12-03): a client cannot make the server validate and hold an unbounded list. They are outer bounds;
the tools' own limits (MOF_COMPANIES_MAX_COMPANIES, MOF_MARKET_MAX_INSTRUMENTS...) still apply below them,
so a list over a setting but under the bound gets the tool's coded error."""
from typing import Annotated, Any

from pydantic import Field

#: companies per call: ten times the most MOF_COMPANIES_MAX_COMPANIES allows (100), so a list above the
#: setting still gets the tool's coded `[too_many_companies]` and only a list far beyond it a schema error
MAX_COMPANIES = 1000
#: instruments per call: same rule over MOF_MARKET_MAX_INSTRUMENTS (`[too_many_instruments]`)
MAX_INSTRUMENTS = 1000
#: tags, concepts, metrics or columns per call: above every vocabulary served (about 70 concepts)
MAX_NAMES = 200
#: characters of one tag, concept, metric or column name
MAX_NAME_CHARS = 200
#: filters per datasets call (columns filtered), and values per filter
MAX_FILTERS = 50
MAX_FILTER_VALUES = 1000
#: forms per call, and characters of one form ('10-K405/A' is 9)
MAX_FORMS = 50
MAX_FORM_CHARS = 20

#: keys of one block of a backtest draft: far above what a sheet of quant-lab has. What a block holds is of any type,
#: so its whole size is checked by the tool (backtest.prepare.DRAFT_MAX_CHARS)
MAX_BLOCK_KEYS = 50

Name = Annotated[str, Field(max_length=MAX_NAME_CHARS)]
Form = Annotated[str, Field(max_length=MAX_FORM_CHARS)]
Block = Annotated[dict[Name, Any], Field(max_length=MAX_BLOCK_KEYS)]
