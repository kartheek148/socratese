"""API keys: a bearer token maps to exactly one tenant and a fixed set of scopes.

Only SHA-256 digests are configured, never the tokens. The tenant comes from the key and nowhere
else, so a caller cannot choose, or even name, another tenant.
"""

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from enum import StrEnum


class Scope(StrEnum):
    READ = "read"  # runs, assets, cycles
    RUN = "run"  # submit tasks
    LEARN = "learn"  # request learning cycles
    ADMIN = "admin"  # roll an asset back


@dataclass(frozen=True)
class Principal:
    key_id: str
    tenant_id: str
    scopes: frozenset[Scope]

    @property
    def actor(self) -> str:
        return f"api:{self.key_id}"


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def hash_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class KeyRegistry:
    def __init__(self, entries: list[tuple[str, Principal]]):
        ids = [p.key_id for _, p in entries]
        digests = [d for d, _ in entries]
        if len(set(ids)) != len(ids) or len(set(digests)) != len(digests):
            raise ValueError("API key ids and digests must be unique")
        for digest, principal in entries:
            if not _HEX64.match(digest):
                raise ValueError(f"key {principal.key_id!r}: sha256 must be 64 lowercase hex chars")
            if not principal.tenant_id or not principal.scopes:
                raise ValueError(f"key {principal.key_id!r}: tenant and scopes are required")
        self._entries = entries

    def __len__(self) -> int:
        return len(self._entries)

    def authenticate(self, token: str) -> Principal | None:
        digest = hash_key(token)
        found: Principal | None = None
        for known, principal in self._entries:  # no early exit: constant work per request
            if hmac.compare_digest(known, digest):
                found = principal
        return found

    @staticmethod
    def parse(text: str) -> "KeyRegistry":
        """`[{"key_id": "...", "sha256": "...", "tenant_id": "...", "scopes": ["read", ...]}]`"""
        raw = json.loads(text)
        if not isinstance(raw, list):
            raise ValueError("API keys must be a JSON list")
        entries = []
        for item in raw:
            try:
                scopes = frozenset(Scope(s) for s in item["scopes"])
                principal = Principal(str(item["key_id"]), str(item["tenant_id"]), scopes)
                entries.append((str(item["sha256"]), principal))
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"invalid API key entry: {exc}") from exc
        return KeyRegistry(entries)
