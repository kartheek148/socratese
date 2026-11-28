"""ee-api: keys are minted once and stored only as digests; the server refuses an unsafe start."""

import json
from pathlib import Path

import pytest

from experience_engine import api_cli
from experience_engine.api.auth import Scope


def mint(capsys: pytest.CaptureFixture[str], *scopes: str) -> tuple[str, dict[str, object]]:
    assert (
        api_cli.main(["new-key", "--key-id", "ops", "--tenant", "acme", "--scopes", *scopes]) == 0
    )
    out = capsys.readouterr().out.splitlines()
    token = out[0].split(": ", 1)[1]
    entry = json.loads(out[1].split(": ", 1)[1])
    return token, entry


def test_a_minted_key_authenticates_but_its_token_is_never_in_the_configuration(
    capsys: pytest.CaptureFixture[str],
) -> None:
    token, entry = mint(capsys, "run", "read", "read")
    assert token.startswith("ee_") and len(token) > 40 and token not in json.dumps(entry)
    assert entry["scopes"] == ["read", "run"]  # de-duplicated and ordered
    keys = api_cli.KeyRegistry.parse(json.dumps([entry]))
    principal = keys.authenticate(token)
    assert principal is not None and principal.tenant_id == "acme"
    assert principal.scopes == {Scope.READ, Scope.RUN}
    assert keys.authenticate(token + "x") is None
    other, _ = mint(capsys, "read")
    assert other != token  # every key is fresh


def test_unknown_scopes_cannot_be_minted(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        api_cli.main(["new-key", "--key-id", "k", "--tenant", "t", "--scopes", "root"])


def test_the_server_needs_keys_and_refuses_evaluator_access(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("EE_API_KEYS", raising=False)
    monkeypatch.delenv("EE_API_KEYS_FILE", raising=False)
    monkeypatch.delenv("EE_EVALUATOR_ROLE", raising=False)
    assert api_cli.main(["serve"]) == 2  # no keys: nothing could ever be authorised
    monkeypatch.setenv("EE_API_KEYS", "[]")
    assert api_cli.main(["serve"]) == 2
    monkeypatch.setenv("EE_API_KEYS", "not json")
    assert api_cli.main(["serve"]) == 2
    monkeypatch.setenv("EE_EVALUATOR_ROLE", "evaluator")
    assert api_cli.main(["serve"]) == 3  # the HTTP layer is the execution plane


def test_keys_can_come_from_a_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    token, entry = mint(capsys, "learn")
    path = tmp_path / "keys.json"
    path.write_text(json.dumps([entry]))
    keys = api_cli.load_keys({"EE_API_KEYS_FILE": str(path), "EE_API_KEYS": "ignored"})
    assert keys.authenticate(token) is not None
