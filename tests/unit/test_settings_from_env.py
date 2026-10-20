"""Configuration comes from the environment (I6), and .env.example lists all of it.

Three checks, each of which fails by itself: every settings class is built from environment
variables, every variable it reads is in .env.example with the default the code uses, and no
model name or filesystem path is written into the code outside the settings that carry it.
"""

import ast
import importlib
import pkgutil
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, TypeAdapter
from pydantic_settings import BaseSettings

import app

ROOT = Path(__file__).parents[2]
EXAMPLE = ROOT / ".env.example"
# Model names appear in prose that describes a run (licence and cost notes in the manifest), not
# as a choice of model: the choice is LLM_MODEL, LLM_FALLBACK_MODEL and STT_MODEL.
PROSE = {("app/jobs/render.py", "COST_NOTE")}  # GROQ_LICENCE moved to app/parser/config.py
MODEL_NAME = re.compile(r"gpt-oss|nova-\d|whisper|llama|claude-|mixtral", re.IGNORECASE)
PATH_LITERAL = re.compile(r"^(/(tmp|var|data|home|etc|usr|mnt|opt|srv)\b|tests/|~/)")
# Where a default may name a model or a path: the settings modules themselves.
SETTINGS_MODULES = {
    "app/media/config.py",
    "app/parser/config.py",
    "app/storage/config.py",
}


def settings_classes() -> list[type[BaseSettings]]:
    for module in pkgutil.walk_packages(app.__path__, "app."):
        importlib.import_module(module.name)
    found: list[type[BaseSettings]] = []
    pending = list(BaseSettings.__subclasses__())
    while pending:
        cls = pending.pop()
        pending.extend(cls.__subclasses__())
        if cls.__module__.startswith("app."):
            found.append(cls)
    return sorted(set(found), key=lambda c: c.__name__)


def example_values() -> dict[str, str]:
    pairs = (
        line.split("=", 1)
        for line in EXAMPLE.read_text().splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    return {key.strip(): value.strip() for key, value in pairs}


def env_fields() -> list[tuple[type[BaseSettings], str, Any]]:
    return [
        (cls, name.upper(), field)
        for cls in settings_classes()
        for name, field in cls.model_fields.items()
    ]


def test_the_scan_finds_the_settings_classes_the_service_uses() -> None:
    names = {cls.__name__ for cls in settings_classes()}

    assert {"ApiSettings", "MediaSettings", "LlmSettings", "StorageSettings"} <= names
    assert {"FetchSettings", "DatabaseSettings", "LogSettings"} <= names


def test_settings_read_the_environment_not_a_file_in_the_working_directory() -> None:
    for cls in settings_classes():
        assert not cls.model_config.get("env_file"), cls.__name__


def test_every_setting_is_set_by_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for cls, name, field in env_fields():
        default = cls().__getattribute__(name.lower())
        if field.annotation is bool:
            sent, expected = str(not default).lower(), (not default)
        elif field.annotation is int:
            sent, expected = "7", 7
        elif field.annotation is float:
            sent, expected = "7.5", 7.5
        else:
            sent, expected = "x-from-env", "x-from-env"
        monkeypatch.setenv(name, sent)
        value = getattr(cls(), name.lower())
        shown = value.get_secret_value() if isinstance(value, SecretStr) else value
        assert shown == expected, f"{cls.__name__}.{name} ignores the environment"
        monkeypatch.delenv(name)


def test_every_setting_is_listed_in_env_example() -> None:
    listed = example_values()

    missing = sorted(
        f"{cls.__name__}: {name}" for cls, name, _ in env_fields() if name not in listed
    )

    assert missing == [], "add these to .env.example"


def test_env_example_lists_the_default_the_code_uses(monkeypatch: pytest.MonkeyPatch) -> None:
    # set for every test (tests/conftest.py) and by compose (/uploads): read the code's default
    monkeypatch.delenv("UPLOAD_SPOOL_DIR", raising=False)
    listed = example_values()
    differing = []
    for cls, name, field in env_fields():
        if name not in listed or listed[name] == "":
            continue  # an empty line means "the code's default", which is checked by its tests
        expected = TypeAdapter(field.annotation).validate_python(listed[name])
        actual = getattr(cls(), name.lower())
        if isinstance(actual, SecretStr) or actual == "":
            continue  # a secret, or a value the deployment must supply (REDIS_URL, S3_*)
        if actual != expected:
            differing.append(f"{name}: example {listed[name]!r}, code {actual!r}")

    assert differing == []


def test_env_example_has_no_name_the_code_never_reads() -> None:
    read = {name for _, name, _ in env_fields()}
    # read by Docker Compose (the containers), not by our code
    by_compose = {"POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "API_PORT"}

    unused = sorted(set(example_values()) - read - by_compose)

    assert unused == []


def source_strings() -> list[tuple[str, str | None, str]]:
    """(file, name it is assigned to, text) for each string constant that is not a docstring."""
    found = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text())
        docstrings = {
            id(node.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        }
        names: dict[int, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                for child in ast.walk(node.value):
                    names[id(child)] = node.targets[0].id
        where = str(path.relative_to(ROOT))
        for node in ast.walk(tree):
            is_text = isinstance(node, ast.Constant) and isinstance(node.value, str)
            if is_text and id(node) not in docstrings:
                found.append((where, names.get(id(node)), node.value))
    return found


def test_no_model_name_is_written_into_the_code_outside_the_settings() -> None:
    stray = [
        f"{where}: {text[:50]!r}"
        for where, name, text in source_strings()
        if MODEL_NAME.search(text) and where not in SETTINGS_MODULES and (where, name) not in PROSE
    ]

    assert stray == []


def test_no_path_is_written_into_the_code_outside_the_settings() -> None:
    stray = [
        f"{where}: {text[:50]!r}"
        for where, _, text in source_strings()
        if PATH_LITERAL.match(text) and where not in SETTINGS_MODULES
    ]

    assert stray == []


def test_the_scan_would_notice_a_model_name_or_path() -> None:
    assert MODEL_NAME.search("openai/gpt-oss-120b") and MODEL_NAME.search("nova-2")
    assert PATH_LITERAL.match("/tmp/work") and PATH_LITERAL.match("tests/fixtures/a.json")
    assert not PATH_LITERAL.match("/api/v1/videos")
