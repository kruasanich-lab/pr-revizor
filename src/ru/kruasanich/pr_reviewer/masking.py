"""Masking of secret-like values before text is sent to the model.

Masking never changes the number of lines, so diff line numbers stay valid.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath

MASK = "***"

_CONFIG_SUFFIXES = {".yml", ".yaml", ".properties", ".env", ".conf", ".ini", ".toml"}
_SECRET_NAME = (
    r"[\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credentials?)[\w.-]*"
)

_PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.DOTALL
)
# Whole base64 lines inside a key block; the first group keeps a diff prefix (+, - or space).
_KEY_MATERIAL = re.compile(r"(?m)^([+\- ]?)[A-Za-z0-9+/=]{16,}$")
_AUTHORIZATION = re.compile(r"(?i)\b(bearer|basic)(\s+)[A-Za-z0-9._~+/-]{8,}=*")
_KNOWN_TOKENS = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[0-9A-Z]{16}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{20,}|crsr_[A-Za-z0-9_-]{16,})"
)
# A quoted literal assigned to a secret-like name, in any file type. Placeholders such as "${DB_PASSWORD}" stay.
_QUOTED_ASSIGNMENT = re.compile(rf"(?i)(\b{_SECRET_NAME}[\"']?\s*[:=]\s*)([\"'])(?![$]{{)([^\"'\n]+)\2")
# An unquoted value in configuration files, including diff lines that start with +, - or a space.
_PLAIN_ASSIGNMENT = re.compile(rf"(?im)^([+\- ]?[ \t]*{_SECRET_NAME}[ \t]*[:=][ \t]*)(?![\"'$|>])([^\s#]+)")


@dataclass(frozen=True)
class Masked:
    text: str
    count: int


def mask_secrets(text: str, path: str) -> Masked:
    """Replace secret-like values in ``text`` taken from the file ``path``."""
    rules = _ANY_FILE_RULES + (_CONFIGURATION_FILE_RULES if _is_configuration(path) else ())
    count = 0
    for pattern, replacement in rules:
        text, replaced = pattern.subn(replacement, text)
        count += replaced
    return Masked(text, count)


def _mask_key_material(block: re.Match[str]) -> str:
    return _KEY_MATERIAL.sub(rf"\1{MASK}", block[0])


def _is_configuration(path: str) -> bool:
    pure = PurePosixPath(path)
    return pure.suffix.lower() in _CONFIG_SUFFIXES or pure.name.startswith(".env")


type _Rule = tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]]

_ANY_FILE_RULES: tuple[_Rule, ...] = (
    (_PRIVATE_KEY_BLOCK, _mask_key_material),
    (_KNOWN_TOKENS, MASK),
    (_AUTHORIZATION, rf"\1\2{MASK}"),
    (_QUOTED_ASSIGNMENT, rf"\1\2{MASK}\2"),
)
_CONFIGURATION_FILE_RULES: tuple[_Rule, ...] = ((_PLAIN_ASSIGNMENT, rf"\1{MASK}"),)
