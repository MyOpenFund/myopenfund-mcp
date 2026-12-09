"""The ``as_of`` argument shared by every point-in-time tool (companies, datasets, market): one description,
one parsing. No extra needed: the market toolset imports it without the [companies] extra."""
from __future__ import annotations

import datetime as dt

AS_OF_DESCRIPTION = ("Point in time, ISO 8601 (UTC if no offset); only what was publicly known then "
                     "is returned; omitted = now")


def parse_as_of(value: dt.datetime | None) -> dt.datetime:
    """The as_of instant in UTC: None = now, naive = UTC, aware = converted."""
    if value is None:
        return dt.datetime.now(dt.UTC)
    return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)
