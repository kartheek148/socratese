"""ee-api: serve the HTTP layer, or mint an API key.

  ee-api serve   [--host 127.0.0.1] [--port 8080] [--llm fake|vertex]
  ee-api new-key --key-id ID --tenant T --scopes read run learn admin

Keys come from EE_API_KEYS (a JSON list) or EE_API_KEYS_FILE; only SHA-256 digests are configured.
`new-key` prints the token once (give it to the caller) and the config entry (keep that); the token
itself is never stored. The server refuses to start without keys, and refuses evaluator access:
the HTTP layer belongs to the execution plane.
"""

import argparse
import json
import os
import secrets
import sys
from pathlib import Path

from experience_engine.api.auth import KeyRegistry, Scope, hash_key


def load_keys(env: dict[str, str]) -> KeyRegistry:
    path = env.get("EE_API_KEYS_FILE")
    text = Path(path).read_text() if path else env.get("EE_API_KEYS", "")
    if not text.strip():
        raise RuntimeError("no API keys configured (set EE_API_KEYS or EE_API_KEYS_FILE)")
    keys = KeyRegistry.parse(text)
    if len(keys) == 0:
        raise RuntimeError("the API key list is empty")
    return keys


def _new_key(args: argparse.Namespace) -> int:
    token = "ee_" + secrets.token_urlsafe(32)
    entry = {
        "key_id": args.key_id,
        "sha256": hash_key(token),
        "tenant_id": args.tenant,
        "scopes": sorted(set(args.scopes)),
    }
    KeyRegistry.parse(json.dumps([entry]))  # validate before showing anything
    print(f"token (shown once): {token}")
    print(f"config entry: {json.dumps(entry)}")
    return 0


def _serve(args: argparse.Namespace) -> int:
    if os.environ.get("EE_EVALUATOR_ROLE"):
        print(
            "the API must not run with evaluator access (EE_EVALUATOR_ROLE is set)", file=sys.stderr
        )
        return 3
    try:
        keys = load_keys(dict(os.environ))
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    import uvicorn

    from experience_engine.adapters.artifacts.local_fs import LocalFsArtifactStore
    from experience_engine.adapters.clock import SystemClock
    from experience_engine.adapters.db.engine import InfraSettings, make_engine
    from experience_engine.adapters.llm.decisions import LlmDecisionProvider
    from experience_engine.adapters.llm.fake import HeuristicDecisionProvider
    from experience_engine.api.app import create_app
    from experience_engine.api_wiring import SqlTaskExecutor, build_services
    from experience_engine.eval_cli import _build_llm
    from experience_engine.evaluation.policy import load_policies
    from experience_engine.loop_wiring import Registries

    infra = InfraSettings.from_env()
    engine = make_engine(infra.database_url)
    artifacts = LocalFsArtifactStore(infra.artifact_root)
    llm, _decisions, model = _build_llm(args.llm, 0)
    executor = SqlTaskExecutor(
        engine=engine,
        artifacts=artifacts,
        llm=llm,
        decisions_for=(
            (lambda _llm: HeuristicDecisionProvider())
            if args.llm == "fake"
            else (lambda client: LlmDecisionProvider(client, model))
        ),
        model=model,
    )
    regs = Registries(
        engine, load_policies(None, "default"), SystemClock(), artifacts
    )  # rollback only; promotion is the loop's job
    services = build_services(engine=engine, artifacts=artifacts, executor=executor, regs=regs)
    app = create_app(services, keys, expose_docs=bool(os.environ.get("EE_API_DOCS")))
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ee-api")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--llm", choices=["fake", "vertex"], default="fake")
    nk = sub.add_parser("new-key")
    nk.add_argument("--key-id", required=True)
    nk.add_argument("--tenant", required=True)
    nk.add_argument("--scopes", nargs="+", choices=[s.value for s in Scope], required=True)
    args = parser.parse_args(argv)
    return _serve(args) if args.command == "serve" else _new_key(args)


if __name__ == "__main__":
    raise SystemExit(main())
