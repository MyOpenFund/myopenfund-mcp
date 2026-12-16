"""One log line per tool call and per resource read: who, what, how long, how it ended. Never tool arguments
(they may hold data); a resource line names its URI (the resource's identifier, e.g. a doc_id)."""
import logging
import time

from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware

log = logging.getLogger("myopenfund_mcp.audit")
#: characters of the client's tool name kept in the log line; a longer name is cut and marked
TOOL_NAME_LOG_CHARS = 128


def _logged_name(name: object) -> str:
    """The client's tool name or resource URI, safe in a `key=value` line: control characters, spaces and `=`
    escaped (a newline cannot forge a line, `x client=admin` cannot forge a field), cut to TOOL_NAME_LOG_CHARS."""
    name = str(name)
    cut = len(name) > TOOL_NAME_LOG_CHARS
    escaped = repr(name[:TOOL_NAME_LOG_CHARS])[1:-1].replace(" ", "\\x20").replace("=", "\\x3d")
    return escaped + "...[truncated]" if cut else escaped


async def _audited(kind: str, name: object, context, call_next):
    token = get_access_token()
    client = token.client_id if token else "local"
    started = time.monotonic()
    outcome = "error"
    try:
        result = await call_next(context)
        outcome = "ok"
        return result
    finally:
        log.info("%s=%s client=%s outcome=%s ms=%d", kind, _logged_name(name), client, outcome,
                 (time.monotonic() - started) * 1000)


class AuditMiddleware(Middleware):
    async def on_call_tool(self, context, call_next):
        return await _audited("tool", context.message.name, context, call_next)

    async def on_read_resource(self, context, call_next):
        # the query string and fragment may carry a secret: the line names the resource only
        uri = str(context.message.uri).split("?", 1)[0].split("#", 1)[0]
        return await _audited("resource", uri, context, call_next)
