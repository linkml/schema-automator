"""Parse TypeDB connection strings, as written by TypeDB Studio.

``typedb://<user>:<password>@<addresses>[/<database>][?name=<display name>]``, where
``<addresses>`` is one ``http(s)://host[:port]``, several joined by ``,``, or
``external;internal`` pairs joined by ``,``. The scheme sets TLS.
"""

import re
from dataclasses import dataclass
from typing import Optional, Union
from urllib.parse import parse_qs, unquote

SCHEME = "typedb://"
DEFAULT_PORT = 1729
_BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")


class ConnectionStringError(ValueError):
    """A string that is not a valid TypeDB connection string."""


@dataclass(frozen=True)
class ConnectionString:
    """A parsed connection string; ``addresses`` maps external to internal when translated."""

    username: str
    password: str
    addresses: Union[list[str], dict[str, str]]
    tls: bool
    database: Optional[str] = None
    name: Optional[str] = None

    def __repr__(self) -> str:
        return (
            f"ConnectionString(username={self.username!r}, password='***', addresses={self.addresses!r}, "
            f"tls={self.tls!r}, database={self.database!r}, name={self.name!r})"
        )

    @property
    def driver_addresses(self) -> Union[str, list[str], dict[str, str]]:
        """Return ``addresses`` in the form ``TypeDB.driver`` takes."""
        if isinstance(self.addresses, list) and len(self.addresses) == 1:
            return self.addresses[0]
        return self.addresses


def parse_connection_string(text: str) -> ConnectionString:
    """Parse a TypeDB connection string; raises :class:`ConnectionStringError` if it is malformed."""
    if not text.startswith(SCHEME):
        raise ConnectionStringError(f"a TypeDB connection string starts with {SCHEME!r}")
    rest = text[len(SCHEME) :]
    query_at = rest.find("?")
    at = (rest if query_at == -1 else rest[:query_at]).rfind("@")
    if at == -1:
        raise ConnectionStringError("missing '<user>:<password>@'")
    auth, connection = rest[:at], rest[at + 1 :]
    user_raw, colon, password_raw = auth.partition(":")
    if not colon or not user_raw or not password_raw:
        raise ConnectionStringError("missing username or password")

    # The path starts at the first '/' after the last address's scheme.
    after_scheme = connection.rfind("://")
    start = after_scheme + 3 if after_scheme != -1 else 0
    cuts = [i for i in (connection.find("/", start), connection.find("?", start)) if i != -1]
    addresses_raw, tail = (connection[: min(cuts)], connection[min(cuts) :]) if cuts else (connection, "")
    if not addresses_raw:
        raise ConnectionStringError("missing server address")
    path, _, query = tail.removeprefix("/").partition("?")

    entries = addresses_raw.split(",")
    if any(not e for e in entries):
        raise ConnectionStringError("empty address in the address list")
    translated = [";" in e for e in entries]
    if any(translated) and not all(translated):
        raise ConnectionStringError("translated and plain addresses are mixed")
    schemes: set[str] = set()
    addresses: Union[list[str], dict[str, str]]
    if all(translated):
        pairs = [e.split(";", 1) for e in entries]
        addresses = {_address(a, schemes): _address(b, schemes) for a, b in pairs}
    else:
        addresses = [_address(e, schemes) for e in entries]
    if len(schemes) > 1:
        raise ConnectionStringError("addresses disagree on http:// and https://")

    return ConnectionString(
        username=_decode(user_raw),
        password=_decode(password_raw),
        addresses=addresses,
        tls=schemes == {"https://"},
        database=path or None,
        name=parse_qs(query).get("name", [None])[0],
    )


def _address(text: str, schemes: set[str]) -> str:
    for scheme in ("https://", "http://"):
        if text.startswith(scheme):
            schemes.add(scheme)
            host_port = text[len(scheme) :]
            break
    else:
        raise ConnectionStringError(f"address {text!r} needs an http:// or https:// scheme")
    if not host_port:
        raise ConnectionStringError(f"address {text!r} has no host")
    has_port = ":" in host_port.rsplit("]", 1)[-1]
    return host_port if has_port else f"{host_port}:{DEFAULT_PORT}"


def _decode(text: str) -> str:
    if _BAD_ESCAPE.search(text):
        raise ConnectionStringError("malformed percent-encoding in the credentials")
    return unquote(text)
