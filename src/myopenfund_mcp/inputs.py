"""Size bounds on the list inputs of the tools, checked by the schema before a tool runs (deep review
2026-12-03): a client cannot make the server validate and hold an unbounded list. They are outer bounds;
the tools' own limits (MOF_COMPANIES_MAX_COMPANIES, MOF_MARKET_MAX_INSTRUMENTS...) still apply below them,
so the companies and instruments bounds are the most those settings allow."""
from typing import Annotated

from pydantic import Field

#: companies per call: the most MOF_COMPANIES_MAX_COMPANIES allows (config.py)
MAX_COMPANIES = 100
#: instruments per call: the most MOF_MARKET_MAX_INSTRUMENTS allows (config.py)
MAX_INSTRUMENTS = 100
#: tags, concepts, metrics or columns per call: above every vocabulary served (about 70 concepts)
MAX_NAMES = 200
#: characters of one tag, concept, metric or column name
MAX_NAME_CHARS = 200
#: forms per call, and characters of one form ('10-K405/A' is 9)
MAX_FORMS = 50
MAX_FORM_CHARS = 20

Name = Annotated[str, Field(max_length=MAX_NAME_CHARS)]
Form = Annotated[str, Field(max_length=MAX_FORM_CHARS)]
