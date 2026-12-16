"""The ``as_of`` argument shared by every point-in-time tool (companies, datasets, market): one description,
one parsing. No extra needed: the market toolset imports it without the [companies] extra."""
from __future__ import annotations

import datetime as dt
from typing import Annotated

from pydantic import BeforeValidator

AS_OF_DESCRIPTION = ("Point in time, ISO 8601 (UTC if no offset); only what was publicly known then "
                     "is returned; omitted = now")


def parse_as_of(value: dt.datetime | None) -> dt.datetime:
    """The as_of instant in UTC: None = now, naive = UTC, aware = converted."""
    if value is None:
        return dt.datetime.now(dt.UTC)
    return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)


def no_bare_number(value):
    """Refuse a bare number as as_of: pydantic would read ``20250607`` as seconds since 1970."""
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if number or (isinstance(value, str) and value.strip().lstrip("+-").replace(".", "", 1).isdigit()):
        raise ValueError("as_of must be an ISO 8601 date or date-time (YYYY-MM-DD[THH:MM:SS]), not a number")
    return value


#: the type of every tool's ``as_of`` argument: a bare number is refused (it would read as 1970)
AsOf = Annotated[dt.datetime | None, BeforeValidator(no_bare_number)]
