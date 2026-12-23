"""A redacted, bounded part of a failed check's output for the next attempt (ADR-0037)."""
from __future__ import annotations

from collections.abc import Mapping
import os
import re
from typing import Any

EXCERPT_LIMIT = 3000
EXCERPT_HEAD = 1000
CUT_MARKER = "\n[... cut ...]\n"
REDACTED = "[redacted]"
# A shorter value, such as "1" or "true", would also match normal text.
MIN_ENV_SECRET_CHARS = 8

# "_KEY" is a secret name only in upper case, as in a .env file. "cache_key" and "primary_key" are normal code.
_SECRET_NAME = (r"(?:(?i:secret|token|password|passwd|passphrase|credential|private|api[-_]?key|a(?:ccess|ccount)[-_]?key"
                r"|(?:encryption|signing)[-_]?key|[-_](?:pass|pwd)(?![\w-]))|_KEY(?![\w-])"
                # Only with "=": "PASS:" is a test result, and an upper-case PWD is the working directory.
                r"|(?<![\w-])(?:PASS|[Pp]wd)(?==))")
_SECRET_ENV_NAME = re.compile(_SECRET_NAME)
_ANSI_CODE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CONTROL_CHARS = re.compile("[\0-\x08\x0b-\x1f\x7f\ud800-\udfff]")

# Every repeat that can start at many positions has a limit, so large output stays fast.
_GAP = r"[ \t]{0,8}"
_CLOSING = r"[\\\"'\]]{0,4}"
_QUOTED = (r"\"\"\"[\s\S]{0,2000}?\"\"\"|\'\'\'[\s\S]{0,2000}?\'\'\'"
           r"|\\{1,3}[\"'][^\"'\n]{0,500}[\"']"
           r"|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'")
_TYPE_NOTE = (r":[ \t]{0,4}(?:Optional\[)?(?:str|string|bytes|SecretStr)\]?"
              rf"(?:[ \t]{{0,2}}\|[ \t]{{0,2}}\w{{1,20}}){{0,3}}{_GAP}=(?![=>])")
_OPERATOR = rf"(?:{_TYPE_NOTE}|[=!]==?(?!=)|=>|[:+?]=(?!=)|=(?![=>])|:(?![:=]))"
# A count, an empty value or one punctuation mark is not a secret, and the worker needs it.
_SIMPLE_VALUE = r"(?:-?\d{1,5}|None|null|nil|[Tt]rue|[Ff]alse|undefined|[^\w\s\"'\\]{1,3})(?=[\s,;:)}\]]|\Z)"

_PRIVATE_KEY = re.compile(r"(?s)-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----.*?"
                          r"(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)")
_AUTH_HEADER = re.compile(rf"(?i)(authorization{_CLOSING}{_GAP}[:=,]{_GAP})"
                          rf"(?:{_QUOTED}|(?:bearer|basic|token|digest|apikey|negotiate|aws4-)[^\n]*|\S+)")
_COOKIE_HEADER = re.compile(rf"(?i)(\b(?:set-)?cookie{_CLOSING}{_GAP}:{_GAP})(?:{_QUOTED}|[^\n]+)")
_BEARER = re.compile(r"(?i)\b(bearer[ \t]+)[\w.~+/=-]{8,}")
_SLACK_HOOK = re.compile(r"(hooks\.slack\.com/services/)\S+")
_URL_LOGIN = re.compile(r"(://)[^\s/?#\"']{1,256}@")
# In the text of a repr, an escaped newline comes directly before the token.
_KNOWN_TOKEN = re.compile(r"(?:\b|(?<=\\[nrt]))(?:"
                          r"(?:sk-|[sr]k_(?:live|test)_|gh[opsur]_|github_pat_|glpat-|xox[abprs]-|whsec_|dop_v1_|AKIA|ASIA|AIza)"
                          r"[\w-]{16,}|(?:SG|ya29)\.[\w.-]{16,}|(?:npm|hf)_[A-Za-z0-9]{30,})"
                          r"|(?:(?<![\w-])|(?<=\\[nrt]))eyJ[\w-]+\.[\w-]+\.[\w-]*")
_SECRET_OPTION = re.compile(rf"(?<![\w-])(--[\w-]{{0,64}}?{_SECRET_NAME}[\w-]{{0,64}}[\"']?,?[ \t]{{1,8}})(?!-)"
                            rf"(?:{_QUOTED}|\S+)")
# The first lookahead keeps a location such as "test_token.py:12". The operator keeps "test_token.py::test_name".
_ASSIGNMENT = re.compile(rf"({_SECRET_NAME}(?![\w./-]{{0,64}}\.\w{{1,5}}:\d)[\w.-]{{0,64}}{_CLOSING}{_GAP}"
                         rf"{_OPERATOR}{_GAP})(?!{_SIMPLE_VALUE})(?:{_QUOTED}|\S+)")


def redact(text: str, env: Mapping[str, str] | None = None) -> str:
    """Replace values that look like secrets. Patterns cannot find every secret."""
    variables = os.environ if env is None else env
    values = {value for name, value in variables.items()
              if len(value) >= MIN_ENV_SECRET_CHARS and _SECRET_ENV_NAME.search(name)}
    # A short value can be a part of a longer one.
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, REDACTED)
    text = _PRIVATE_KEY.sub(REDACTED, text)
    text = _URL_LOGIN.sub(rf"\g<1>{REDACTED}@", text)
    text = _KNOWN_TOKEN.sub(REDACTED, text)
    for pattern in (_SLACK_HOOK, _AUTH_HEADER, _COOKIE_HEADER, _BEARER, _SECRET_OPTION, _ASSIGNMENT):
        text = pattern.sub(rf"\g<1>{REDACTED}", text)
    return text


def clean_text(text: str) -> str:
    """Remove terminal codes, and characters that cannot go in a process argument."""
    return _CONTROL_CHARS.sub("", _ANSI_CODE.sub("", text).replace("\r\n", "\n").replace("\r", "\n"))


def check_excerpt(check: dict[str, Any], env: Mapping[str, str] | None = None) -> str:
    text = f"{check.get('stderr') or ''}\n{check.get('stdout') or ''}"
    # Redact before the cut: a pattern does not match one half of a secret.
    text = redact(clean_text(text), env).strip()
    if len(text) <= EXCERPT_LIMIT:
        return text
    tail = EXCERPT_LIMIT - EXCERPT_HEAD - len(CUT_MARKER)
    return text[:EXCERPT_HEAD] + CUT_MARKER + text[-tail:]
