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

_SECRET_WORD = r"(?:secret|token|password|passwd|credential|private|api[-_]?key|access[-_]?key)"
_SECRET_ENV_NAME = re.compile(rf"(?i){_SECRET_WORD}|[-_](?:key|pass)$")
_ANSI_CODE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CONTROL_CHARS = re.compile("[\0-\x08\x0b-\x1f\x7f\ud800-\udfff]")

# Every repeat that can start at many positions has a limit, so large output stays fast.
_PRIVATE_KEY = re.compile(r"(?s)-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----.*?"
                          r"(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----|\Z)")
_AUTH_HEADER = re.compile(r"(?i)(authorization[\"']?[ \t]{0,8}[:=][ \t]{0,8}[\"']?)"
                          r"(?:(?:bearer|basic|token|digest)[ \t]+)?[^\s\"']+")
_BEARER = re.compile(r"(?i)\b(bearer[ \t]+)[\w.~+/=-]{8,}")
_URL_LOGIN = re.compile(r"(://)[^\s/@]{1,256}@")
_KNOWN_TOKEN = re.compile(r"\b(?:sk-|[sr]k_(?:live|test)_|gh[opsur]_|github_pat_|glpat-|xox[abprs]-|AKIA|AIza)"
                          r"[\w-]{16,}|\beyJ[\w-]+\.[\w-]+\.[\w-]*")
# The lookahead keeps a location such as "test_token.py:12". ":(?!:)" keeps "test_token.py::test_name".
_ASSIGNMENT = re.compile(rf"(?i)({_SECRET_WORD}(?![\w./-]{{0,64}}\.\w{{1,5}}:\d)[\w.-]{{0,64}}[\"']?[ \t]{{0,8}}"
                         r"(?:[=!]=|=>|=|:(?!:))[ \t]{0,8})"
                         r"(?:\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|\S+)")


def redact(text: str, env: Mapping[str, str] | None = None) -> str:
    """Replace values that look like secrets. Patterns cannot find every secret."""
    variables = os.environ if env is None else env
    values = {value for name, value in variables.items()
              if len(value) >= MIN_ENV_SECRET_CHARS and _SECRET_ENV_NAME.search(name)}
    # A short value can be a part of a longer one.
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, REDACTED)
    text = _PRIVATE_KEY.sub(REDACTED, text)
    for pattern in (_AUTH_HEADER, _BEARER):
        text = pattern.sub(rf"\g<1>{REDACTED}", text)
    text = _URL_LOGIN.sub(rf"\g<1>{REDACTED}@", text)
    text = _KNOWN_TOKEN.sub(REDACTED, text)
    return _ASSIGNMENT.sub(rf"\g<1>{REDACTED}", text)


def check_excerpt(check: dict[str, Any], env: Mapping[str, str] | None = None) -> str:
    text = f"{check.get('stderr') or ''}\n{check.get('stdout') or ''}"
    text = _ANSI_CODE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    # Redact before the cut: a pattern does not match one half of a secret.
    text = redact(_CONTROL_CHARS.sub("", text), env).strip()
    if len(text) <= EXCERPT_LIMIT:
        return text
    tail = EXCERPT_LIMIT - EXCERPT_HEAD - len(CUT_MARKER)
    return text[:EXCERPT_HEAD] + CUT_MARKER + text[-tail:]
