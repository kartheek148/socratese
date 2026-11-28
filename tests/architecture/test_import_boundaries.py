"""Pure packages must not depend on frameworks/adapters; layering must stay one-directional."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "experience_engine"
FORBIDDEN = {
    "fastapi",
    "celery",
    "sqlalchemy",
    "alembic",
    "langgraph",
    "langchain",
    "openai",
    "anthropic",
    "httpx",
    "requests",
    "psycopg",
    "pika",
    "kombu",
    "urllib",
    "socket",
    "subprocess",
    "sqlite3",
}
PURE = [
    "domain",
    "ports",
    "execution",
    "learning",
    "capabilities",
    "bench",
    "evaluation",
    "memory",
    "governance",
    "controller",
    "automation",
]
# the HTTP layer may use the web framework but, like the pure packages, never talks to a database,
# a queue or a subprocess itself: everything it needs is injected through ports
API_PACKAGE = "api"
WEB_FRAMEWORK = {"fastapi", "starlette", "uvicorn"}
ALLOWED_INTERNAL = {
    "domain": {"domain"},
    "ports": {"domain", "ports"},
    "execution": {"domain", "ports", "execution", "capabilities"},
    "learning": {"domain", "ports", "learning", "capabilities"},
    "capabilities": {"domain", "ports", "capabilities", "governance"},
    "governance": {"domain", "ports", "governance"},
    "evaluation": {
        "domain",
        "ports",
        "capabilities",
        "execution",
        "bench",
        "evaluation",
        "memory",
        "governance",
    },
    "bench": {"domain", "ports", "execution", "bench"},
    # memory sees only trajectories/definitions: never bench, evaluation or datasets
    "memory": {"domain", "ports", "learning", "capabilities", "memory"},
    # the adaptive controller sits above execution and uses evaluation statistics; nothing in
    # execution/evaluation may import it (one-directional layering)
    "controller": {"domain", "ports", "execution", "evaluation", "controller"},
    # the loop decides *when* to learn and promote through ports; governance supplies only the
    # exception types of its transitions. It never sees bench, evaluation or any adapter.
    "automation": {"domain", "ports", "governance", "automation"},
    # it only *queues* cycles (contracts live in domain/ports); the cycle code itself is off limits
    API_PACKAGE: {"domain", "ports", "governance", "api"},
}


def _imports(path: Path) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.append(node.module)
    return names


@pytest.mark.parametrize("package", PURE)
def test_pure_packages_have_no_framework_or_io_imports(package: str) -> None:
    for path in (SRC / package).rglob("*.py"):
        for name in _imports(path):
            assert name.split(".")[0] not in FORBIDDEN, f"{path} imports {name}"


@pytest.mark.parametrize("package", PURE)
def test_layering_is_one_directional(package: str) -> None:
    for path in (SRC / package).rglob("*.py"):
        for name in _imports(path):
            parts = name.split(".")
            if parts[0] == "experience_engine" and len(parts) > 1:
                assert parts[1] in ALLOWED_INTERNAL[package] | {"__init__"} or (len(parts) == 1), (
                    f"{path} imports {name}"
                )


def test_no_dynamic_code_execution_in_source() -> None:
    banned = {"eval", "exec", "compile", "__import__"}
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in banned, f"{path}: {node.func.id}()"


def test_web_framework_is_confined_to_the_api_package() -> None:
    for path in SRC.rglob("*.py"):
        if path.relative_to(SRC).parts[0] == API_PACKAGE:
            continue
        for name in _imports(path):
            assert name.split(".")[0] not in WEB_FRAMEWORK, f"{path} imports {name}"


def test_api_package_uses_ports_not_adapters_or_infrastructure() -> None:
    api = SRC / API_PACKAGE
    if not api.exists():
        pytest.skip("api package not present")
    forbidden = FORBIDDEN - {"fastapi"}
    for path in api.rglob("*.py"):
        for name in _imports(path):
            parts = name.split(".")
            assert parts[0] not in forbidden, f"{path} imports {name}"
            if parts[0] == "experience_engine" and len(parts) > 1:
                assert parts[1] in ALLOWED_INTERNAL[API_PACKAGE] | {"__init__"}, (
                    f"{path} imports {name}"
                )
