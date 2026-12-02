"""HTTP and database access to a locally running Content Aviator ADT (CA-M1c).

Content Aviator is not modified: ingestion and chat use its public API exactly as squizy does, and
accounting comes from its own `usage_transactions` rows joined by the request's `caller` field.
The engine never imports Aviator code.
"""

import hashlib
import subprocess
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from experience_engine.domain.rag import RagResponse

NAMESPACE = uuid.UUID("6f1f1a0e-0000-4000-8000-000000000001")


def workspace_id(name: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"ws/{name}"))


def document_id(workspace: str, stem: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{workspace}/{stem}"))


@dataclass(frozen=True)
class ChatResult:
    response: RagResponse
    used_query: str | None
    raw_result: str | None


@dataclass(frozen=True)
class Usage:
    tokens_in: int
    tokens_out: int
    llm_requests: int


class AviatorClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 300.0,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)
        self._clock = clock

    def close(self) -> None:
        self._http.close()

    def ingest(self, workspace: str, doc_id: str, text: str) -> int:
        payload = {
            "content": text,
            "operation": "add",
            "metadata": {"documentID": doc_id, "workspaceID": workspace},
        }
        return self._http.post("/v1/embeddings", json=payload).status_code

    def chat(
        self,
        question: str,
        where: Sequence[dict[str, str]],
        *,
        thread_id: str,
        caller: str,
        stems_by_doc_id: dict[str, str],
    ) -> ChatResult:
        """One independent run: a fresh thread, the caller tag that joins the usage row."""
        import json

        payload = {
            "context": json.dumps({"thread_id": thread_id}),
            "messages": [{"author": "user", "content": question}],
            "inlineCitation": True,
            "where": list(where),
            "caller": caller,
        }
        start = self._clock()
        try:
            r = self._http.post("/v1/chat", json=payload)
            status, body = r.status_code, r.json() if r.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            status, body = 0, {}
        latency = int((self._clock() - start) * 1000)
        refs = body.get("references") or []
        cited = sorted(
            {
                stems_by_doc_id[ref["document_id"]]
                for ref in refs
                if ref.get("document_id") in stems_by_doc_id
            }
        )
        meta: dict[str, Any] = body.get("queryMetadata") or {}
        result = body.get("result") if status == 200 else None
        return ChatResult(
            RagResponse(
                result=result, cited_documents=cited, http_status=status, latency_ms=latency
            ),
            used_query=meta.get("usedQuery"),
            raw_result=result,
        )


class UsageReader:
    """Reads Aviator's own usage rows through `docker exec <db> psql` (read-only SELECTs)."""

    def __init__(
        self,
        container: str = "ca-db",
        run: Callable[[list[str]], str] | None = None,
    ) -> None:
        self._container = container
        self._run = run or self._docker

    @staticmethod
    def _docker(argv: list[str]) -> str:
        return subprocess.run(argv, capture_output=True, text=True, check=True, timeout=120).stdout

    def _psql(self, sql: str) -> list[list[str]]:
        argv = ["docker", "exec", self._container, "psql", "-U", "postgres", "-At", "-F", "|", "-c"]
        out = self._run([*argv, sql])
        return [line.split("|") for line in out.splitlines() if line.strip()]

    def usage_by_caller(self, prefix: str) -> dict[str, Usage]:
        if not prefix.replace("-", "").replace("_", "").isalnum():
            raise ValueError("caller prefix must be alphanumeric, '-' or '_'")
        rows = self._psql(
            "select caller, sum(input_tokens), sum(output_tokens), sum(llm_total_requests) "
            f"from usage_transactions where transaction_type='chat' and caller like '{prefix}%' "
            "group by caller"
        )
        return {r[0]: Usage(int(r[1]), int(r[2]), int(r[3])) for r in rows}

    def chunk_documents(self) -> dict[str, int]:
        """workspace id -> number of distinct documents that have at least one embedded chunk."""
        rows = self._psql(
            "select workspace_id, count(distinct document_id) from aviator group by 1"
        )
        return {r[0]: int(r[1]) for r in rows}


def config_fingerprint(image_id: str, settings: dict[str, object]) -> dict[str, object]:
    return {"image": image_id, "settings": settings}


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()
