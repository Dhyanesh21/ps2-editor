"""The engine is pure: it must not reach storage, directly or through another app package."""

import ast
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[2] / "app" / "engine"


def _imported_modules(path: Path) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.append(node.module)
    return modules


def test_engine_files_were_found() -> None:
    assert list(ENGINE.glob("*.py"))


def test_engine_never_imports_storage() -> None:
    for path in ENGINE.glob("*.py"):
        for module in _imported_modules(path):
            assert not module.startswith("app.storage"), f"{path.name} imports {module}"


def test_engine_only_imports_other_engine_modules_from_app() -> None:
    # An import of any other app package could pull storage in transitively.
    for path in ENGINE.glob("*.py"):
        for module in _imported_modules(path):
            if module == "app" or module.startswith("app."):
                assert module.startswith("app.engine"), f"{path.name} imports {module}"
