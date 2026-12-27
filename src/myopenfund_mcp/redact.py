"""Redaction of pipeline texts before they reach the model (deep review 2026-12-03, I8): the error texts
and commands that vault_runs_status relays were written by the ingestion pipelines and may hold
credentials, tokenised URLs, private addresses and local paths.

What goes:
- the password of a URL or of a schemeless `user:password@host` (the whole userinfo of a URL);
- in a URL query, the value of a secret-named parameter (token, password, secret, api_key, auth,
  signature, session; key, sig and code when 8 characters or more) or of any token-like value of 32
  characters or more without a dot (other values stay:
  `?action=getcompany&CIK=0000320193` still says which document failed);
- the value after a secret-named key (`PGPASSWORD=...`, `db_password: '...'`, `{"api_key": "..."}`,
  `--token ...`; a bare `token`, `auth` or `session` only with `=`, since `token: expected str` is
  prose), after `Authorization:`, and after `Bearer`/`Token` when it is 16 characters or more. A
  quoted value keeps its quotes;
- known key shapes (AWS `AKIA...`, `sk-...`, GitHub `ghp_...`/`github_pat_...`, Slack `xox?-...`);
- private addresses: IPv4 RFC 1918, loopback, link-local and 100.64.0.0/10 (tailnets), IPv6 ULA
  (fc00::/7) and link-local (fe80::/10);
- the user folder of `/home/<user>` and `/Users/<user>` (becomes `~`).
One exception, for official documents whose identity is a long query value (daily review 2026-12-23,
finding 10): on one http(s) URL whose host is exactly one of `keep_query` and whose path starts with the
prefix listed with it (no port, no userinfo, no dot segment or escape in the path), the query parameters
listed for them keep their value when it is made of identifier characters only, no escaped separator
(`DEFAULT_KEEP_QUERY`: a CNMV document, a Bank of England file hash, a Eurostat code; replaced by
MOF_MCP_REDACT_KEEP_QUERY). Every other parameter of that host, a secret-named one, a known key shape and
the userinfo are still redacted; the same value on any other host is too.
Public hosts, URL paths, HTTP statuses and error classes stay: they say which source failed and why.
It is a pattern list: a bare secret in a shape it does not know passes through."""
import re
from collections.abc import Set as AbstractSet
from typing import Any
from urllib.parse import unquote, urlsplit

MARK = "<redacted>"
PRIVATE_IP = "<private-ip>"

#: a word holding one of these names a secret, with `=` or `:` (PGPASSWORD, db_password, X_API_KEY)
_SECRET_PARTS = ("password", "passwd", "pwd", "secret", "apikey", "api_key", "api-key", "passphrase",
                 "credential", "signature", "access_key", "access-key", "private_key", "private-key")
#: exact keys that name a secret with `=` only (`token: expected str` is prose, `token=abc` is not)
_SECRET_EQ_ONLY = frozenset({"token", "auth", "session", "sessionid", "session_id", "credential"})
#: words holding "token" that count a thing, not a secret
_NOT_SECRET = re.compile(r"(?i)tokens|token_?count|tokeni[sz]er|max_?token")
#: in a URL query, these keys too name a secret when their value is 8 characters or more
_QUERY_SHORT = frozenset({"key", "sig", "code"})

#: (host, path prefix, query parameter) triples whose value identifies an official document, measured on
#: the corpus repos (2026-12-23: 254 of 121,805 URLs lost such a value); hosts match exactly, the path by
#: prefix (no dot segment, no escape in it), parameters by case
DEFAULT_KEEP_QUERY: frozenset[tuple[str, str, str]] = frozenset({
    # CNMV verdocumento: the encrypted document id is the whole identity of the filing
    ("www.cnmv.es", "/webservices/verdocumento/", "e"),
    ("www.cnmv.es", "/webservices/verdocumento/", "t"),
    # Bank of England media files: the link opens only with its hash
    ("www.bankofengland.co.uk", "/-/media/", "hash"),
    # Eurostat product and release codes (02-02062015-bp) and the portlet ids of its news pages
    ("ec.europa.eu", "/eurostat/", "code"),
    ("ec.europa.eu", "/eurostat/", "p_p_id"),
})
#: a kept value: identifier characters only (percent-escapes allowed), never a mark or a separator
_KEPT_VALUE = re.compile(r"[A-Za-z0-9%_.~+/=-]{1,512}")
#: parameter names that may carry a secret beyond `_secret_key`'s: never kept, even on an official host
_SECRET_PARAM = re.compile(
    r"(?i).*key|.*auth.*|.*token.*|.*sess.*|.*pass.*|.*otp.*|.*sign.*|.*cred.*|.*nonce.*|.*csrf.*|.*saml.*"
    r"|.*assert.*|.*verifier.*|.*bearer.*|.*cookie.*|.*hmac.*|.*jwt.*|.*ticket.*|.*sid|sig|pin|pw|access_code")
#: a path that may get an exception: plain characters only (no escape, backslash, `;` or glued text)
_PLAIN_PATH = re.compile(r"[A-Za-z0-9/_.~+-]*")

#: an escaped-JSON value (\"...\"), a quoted one (escapes allowed, never past a line end), a quote left
#: open by a cut text (to the line end), or a bare one
_VALUE = (
    r'\\"[^"\n]*\\"'
    r'|"(?:[^"\\\n]|\\.)*"'
    r"|'(?:[^'\\\n]|\\.)*'"
    r"""|["'][^\n]*"""
    r"""|[^\s&;,"'}\]\\]+"""
)
_KNOWN_KEYS = re.compile(
    r"\bAKIA[0-9A-Z]{16}\b|\bsk-[A-Za-z0-9_-]{16,}|\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"
    r"|\bgithub_pat_\w{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}")
_AUTHORIZATION = re.compile(r"(?i)(\bauthorization[\"']?[ \t]*[:=][ \t]*)(\"[^\"\n]*\"|'[^'\n]*'|\S+(?:[ \t]+[\w.~+/=-]+)?)")
_BEARER = re.compile(r"(?i)\b(bearer|token)[ \t]+(?!<redacted>)[\w.~+/=-]{16,}")
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]{0,30}://[^\s\"'<>]+")
#: a URL's userinfo (empty user allowed), up to its last `@`; `host.name:port/` is not one
_USERINFO = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)(?![\w-]*\.[\w.-]*:\d+(?:[/?#]|$))[^/@\s:]*:\S*@(?=[^@]*$)")
_QUERY_PAIR = re.compile(r"([?&;])([^=&;#\s]{0,64})=([^&;#\s]*)")
_TOKEN_LIKE = re.compile(r"[A-Za-z0-9_~+/%=-]{32,}")
#: a key (the last 64 characters of a word) and its separator; the key is checked in Python
#: (`_secret_key`) and only a secret key's value is consumed, so a pair inside a value is still seen
_KEY_SEP = re.compile(r"([\w-]{1,64})(?![\w-])(\\?[\"']?)([ \t]*(?:=>|[=:])[ \t]*)")
#: a flag word is read whole from its start (one pass per word, linear); a longer one is left alone
_FLAG_SEP = re.compile(r"(?<![\w-])--([\w-]{1,4096})(?![\w-])([ \t]+)(?![-<])")
_VALUE_AT = re.compile(_VALUE)
_SCHEMELESS_USERINFO = re.compile(r"(?<![\w/.:@<-])([A-Za-z_][\w.-]{0,63}):(?!<redacted>)([^\s@/:<]{1,256})@(?=[A-Za-z\d\[])")
_HOME = re.compile(r"(?<![\w.])/(?:home|Users)/(?!Shared\b)[^/\s\"']+")
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
_IPV6_PRIVATE = re.compile(r"(?i)(?<![\w:])(?:f[cd][0-9a-f]{2}|fe[89ab][0-9a-f]):[0-9a-f:]*[0-9a-f]")


def _secret_key(key: str, *, equals: bool) -> bool:
    lowered = key.lower()
    if any(part in lowered for part in _SECRET_PARTS):
        return True
    if lowered in _SECRET_EQ_ONLY:
        return equals
    if _NOT_SECRET.search(lowered):
        return False
    # a word ending in token (ACCESS_TOKEN, refresh-token, authToken), or a token segment
    return lowered.endswith("token") or "token_" in lowered or "_auth" in lowered


def secret_param(name: str) -> bool:
    """True when a URL query parameter of this name may carry a secret: such a parameter is never kept,
    even on an official host (`key`, `*_key`, `auth*`, `sig`, `sid`, `jwt`, `ticket`... whatever their length)."""
    return _secret_key(name, equals=True) or _SECRET_PARAM.fullmatch(name) is not None


def _masked(value: str) -> str:
    """The mark, inside the value's quotes when it had closed ones (embedded JSON keeps parsing)."""
    for quote in ('\\"', '"', "'"):
        if len(value) >= 2 * len(quote) and value.startswith(quote) and value.endswith(quote):
            return f"{quote}{MARK}{quote}"
    return MARK


def _scan(text: str, finder: re.Pattern, prefix: str, *, equals_of) -> str:
    """Each `finder` match (a key and its separator) whose key names a secret has its value replaced.
    The value of any other key is not consumed, so a pair inside it is matched next. Linear: every
    step moves past a key."""
    out, pos = [], 0
    while (m := finder.search(text, pos)) is not None:
        key, end = m.group(1), m.end()
        if _secret_key(key, equals=equals_of(m)) and text.startswith(MARK, end) is False:
            value = _VALUE_AT.match(text, end)
            if value is not None and value.end() > end:
                out += [text[pos:end], _masked(value.group(0))]
                pos = value.end()
                continue
        out.append(text[pos:end])
        pos = end
    out.append(text[pos:])
    return "".join(out)


def _pairs(text: str) -> str:
    # a quoted key is data, not prose: it counts as `=`
    return _scan(text, _KEY_SEP, "", equals_of=lambda m: "=" in m.group(3) or bool(m.group(2)))


def _flags(text: str) -> str:
    return _scan(text, _FLAG_SEP, "--", equals_of=lambda m: True)


def _private(a: int, b: int) -> bool:
    return (a == 10 or a == 127 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168)
            or (a == 169 and b == 254) or (a == 100 and 64 <= b <= 127))


def _ip(match: re.Match) -> str:
    groups = match.groups()
    if any(len(p) > 1 and p.startswith("0") for p in groups):
        return match.group(0)  # leading zeros: not written as an address
    parts = [int(p) for p in groups]
    if all(p <= 255 for p in parts) and _private(parts[0], parts[1]):
        return PRIVATE_IP
    return match.group(0)


def _kept_params(url: str, keep_query: AbstractSet[tuple[str, str, str]]) -> frozenset[str]:
    """The parameters whose value stays in `url`: those listed for its host and path, when the URL is one
    http(s) URL (not two glued together) with no port, no userinfo and no dot segment or escape in its
    path; else none."""
    if not keep_query or url.count("://") != 1:
        return frozenset()
    try:
        parts = urlsplit(url)
    except ValueError:
        return frozenset()
    if parts.scheme.lower() not in ("http", "https") or ":" in parts.netloc or "@" in parts.netloc:
        return frozenset()
    path = parts.path
    if _PLAIN_PATH.fullmatch(path) is None or "/./" in path + "/" or "/../" in path + "/":
        return frozenset()
    host = (parts.hostname or "").removesuffix(".")
    return frozenset(p for h, prefix, p in keep_query if h == host and (path + "/").startswith(prefix))


def _hides_pair(value: str) -> bool:
    """True when an escape of `value`, however many times escaped (%26, %2526), decodes to a separator of a
    query: a second parameter, and its secret, may follow it."""
    plain = value
    while (decoded := unquote(plain)) != plain:
        plain = decoded
    return any(plain.count(c) > value.count(c) for c in "&;=?#")


def _query_pair(match: re.Match, kept: AbstractSet[str] = frozenset(), query: tuple[int, int] = (0, 0)) -> str:
    sep, key, value = match.groups()
    lowered = key.lower()
    if (key in kept and query[0] <= match.start() < query[1] and not secret_param(key)
            and _KEPT_VALUE.fullmatch(value)):
        return f"{sep}{key}={MARK if _hides_pair(value) else value}"
    if value and (_secret_key(key, equals=True) or (lowered in _QUERY_SHORT and len(value) >= 8)
                  or _TOKEN_LIKE.fullmatch(value)):
        value = MARK
    return f"{sep}{key}={value}"


def _url(match: re.Match, keep_query: AbstractSet[tuple[str, str, str]]) -> str:
    url = match.group(0)
    kept = _kept_params(url, keep_query)
    url = _USERINFO.sub(lambda m: f"{m.group(1)}{MARK}@", url)
    # only pairs of the query itself: not of the path (`;e=`) nor of the fragment (`#e=`)
    fragment = url.find("#")
    head = url if fragment < 0 else url[:fragment]
    start = head.find("?")
    query = (start, len(head)) if start >= 0 else (0, 0)
    return _QUERY_PAIR.sub(lambda m: _query_pair(m, kept, query), url)


def redact(text: str, *, keep_query: AbstractSet[tuple[str, str, str]] = DEFAULT_KEEP_QUERY) -> str:
    """`text` with credentials, secret values, private addresses and home folders replaced; `keep_query`
    names the (host, path prefix, parameter) triples of official URLs whose identifying value stays."""
    text = _KNOWN_KEYS.sub(MARK, text)
    text = _AUTHORIZATION.sub(lambda m: f"{m.group(1)}{MARK}", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {MARK}", text)
    text = _URL.sub(lambda m: _url(m, keep_query), text)
    text = _pairs(text)
    text = _flags(text)
    text = _SCHEMELESS_USERINFO.sub(lambda m: f"{m.group(1)}:{MARK}@", text)
    text = _HOME.sub("~", text)
    text = _IPV4.sub(_ip, text)
    return _IPV6_PRIVATE.sub(PRIVATE_IP, text)


def redact_all(value: Any, *, keep_query: AbstractSet[tuple[str, str, str]] = DEFAULT_KEEP_QUERY) -> Any:
    """Every string in `value` (dicts, lists and tuples walked; keys kept) redacted."""
    if isinstance(value, str):
        return redact(value, keep_query=keep_query)
    if isinstance(value, dict):
        return {k: redact_all(v, keep_query=keep_query) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_all(v, keep_query=keep_query) for v in value]
    return value
