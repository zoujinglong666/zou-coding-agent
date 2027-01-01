from __future__ import annotations

import ast
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"

ALLOWED_BACKEND = {
    "domain": {"domain"},
    "application": {"domain", "application"},
    "infrastructure": {"domain", "application", "infrastructure"},
    "api": {"domain", "application", "api"},
}

FORBIDDEN_EXTERNAL = {
    "domain": {"fastapi", "httpx", "sqlite3", "pydantic", "uvicorn"},
    "application": {"fastapi", "httpx", "sqlite3", "pydantic", "uvicorn"},
    "infrastructure": {"fastapi", "uvicorn"},
    "api": {"httpx", "sqlite3"},
}


def _imports(path: Path) -> list[tuple[str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append(("import", alias.name))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            found.append(("from", mod))
            for alias in node.names:
                if mod == "backend" and alias.name:
                    found.append(("from", f"backend.{alias.name}"))
    return found


def test_layering_dependency_direction() -> None:
    violations: list[str] = []
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND)
        layer = rel.parts[0]
        if layer not in ALLOWED_BACKEND:
            # config.py / main.py are composition-root files at backend top level
            continue
        module_name = ".".join(rel.parts[:-1]) if len(rel.parts) > 2 else layer
        for kind, target in _imports(path):
            if kind == "import":
                root = target.split(".")[0]
                if root == "backend":
                    parts = target.split(".")
                    if len(parts) >= 2 and parts[1] not in ALLOWED_BACKEND[layer]:
                        violations.append(f"{path}: {layer} imports {target}")
                    elif len(parts) == 1:
                        violations.append(f"{path}: {layer} imports backend package directly")
                elif root in FORBIDDEN_EXTERNAL[layer]:
                    violations.append(f"{path}: {layer} imports external {target}")
            else:
                if target == "backend":
                    violations.append(f"{path}: {layer} imports backend package directly")
                elif target.startswith("backend."):
                    sub = target.split(".")[1]
                    if sub not in ALLOWED_BACKEND[layer]:
                        violations.append(f"{path}: {layer} imports {target}")
                elif target.split(".")[0] in FORBIDDEN_EXTERNAL[layer]:
                    violations.append(f"{path}: {layer} imports external {target}")
    assert not violations, "分层依赖违规:\n" + "\n".join(violations)


def test_domain_is_pure() -> None:
    for path in (BACKEND / "domain").rglob("*.py"):
        for kind, target in _imports(path):
            if kind == "from":
                assert target.startswith("backend.domain") or not target.startswith("backend"), (
                    f"domain 不应依赖其他后端层: {path} -> {target}"
                )
