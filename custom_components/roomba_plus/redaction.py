"""What counts as private, shared by the diagnostics and the debug capture.

A module of its own, so that the second need not import the first.
"""
from __future__ import annotations

import re
from typing import Final

#: By value: keys nobody has seen hold them too.
_MAC_PATTERN = re.compile(r"\b[0-9A-Fa-f]{2}([:-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}\b")


#: For keys nobody has seen yet, without regard to case.
_SECRET_SUBSTRINGS: Final[tuple[str, ...]] = (
    "password", "passwd", "secret", "token", "apikey", "privatekey",
    "credential", "passphrase",
    # What a Prime login brings beside the two above.
    "accesskeyid", "cognitoid", "identityid", "endpoint",
)


def _is_secret_key(key: str) -> bool:
    """Whether a key sounds secret. Rather one too many: a hidden field costs a question, a password in an
    issue costs more.

    "hash" alone is not among them, for `hashedMapId`.
    """
    # Without separators: `access_key_id`, `cognito-id` and `CognitoId`
    # are one name.
    lowered = key.lower().replace("_", "").replace("-", "")
    return any(marker in lowered for marker in _SECRET_SUBSTRINGS)
