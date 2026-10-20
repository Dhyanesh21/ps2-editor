"""One command starts everything and one command runs every test with no API key (I1).

These read the files a person runs (docker-compose.yml, Makefile, README, .env.example) and check
the promises made about them: the five services, that each can say it is healthy, that every
variable compose uses is listed, and that `make test` cannot reach a paid provider.
"""

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
COMPOSE_TEXT = (ROOT / "docker-compose.yml").read_text()
MAKEFILE = (ROOT / "Makefile").read_text()
README = (ROOT / "README.md").read_text()
SECRETY = re.compile(r"(TOKEN|SECRET|PASSWORD|_KEY)$")


def example() -> dict[str, str]:
    pairs = (
        line.split("=", 1)
        for line in (ROOT / ".env.example").read_text().splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    return {k.strip(): v.strip() for k, v in pairs}


def make_target(name: str) -> str:
    """The recipe lines of one Makefile target."""
    match = re.search(rf"^{name}:.*?\n((?:\t.*\n?)+)", MAKEFILE, re.MULTILINE)
    assert match, f"no Makefile target {name}"
    return match.group(1)


# --- docker compose up ----------------------------------------------------------------------


def test_compose_starts_the_service_and_everything_it_needs() -> None:
    assert set(COMPOSE["services"]) == {"api", "worker", "postgres", "redis", "seaweedfs"}


def test_every_service_can_say_when_it_is_healthy() -> None:
    for name, service in COMPOSE["services"].items():
        assert service.get("healthcheck", {}).get("test"), name


def test_the_api_and_worker_wait_for_the_three_they_use_to_be_healthy() -> None:
    for name in ("api", "worker"):
        depends: dict[str, Any] = COMPOSE["services"][name]["depends_on"]
        assert {"postgres", "redis", "seaweedfs"} <= set(depends), name
        assert all(d["condition"] == "service_healthy" for d in depends.values()), name


def test_the_api_publishes_its_port_and_the_worker_runs_rq() -> None:
    assert COMPOSE["services"]["api"]["ports"]
    assert "rq worker" in COMPOSE["services"]["worker"]["command"]


def test_every_variable_compose_uses_is_listed_in_env_example_or_has_a_default() -> None:
    listed = example()
    used = re.findall(r"(?<!\$)\$\{([A-Z0-9_]+)(:-[^}]*)?\}", COMPOSE_TEXT)

    missing = sorted({name for name, default in used if not default and name not in listed})

    assert missing == []


def test_env_example_holds_placeholders_only() -> None:
    for name, value in example().items():
        if SECRETY.search(name) and value:
            assert re.search(r"dev|change-me|example", value, re.IGNORECASE), name


# --- a bare `docker compose up`, with no .env at all ------------------------------------------


def test_the_example_is_the_baseline_and_a_dot_env_is_optional() -> None:
    """A fresh clone has no .env: compose must start from .env.example and let .env override it."""
    for name in ("api", "worker", "postgres"):
        files = COMPOSE["services"][name]["env_file"]
        assert files[0] == ".env.example", name
        assert files[1] == {"path": ".env", "required": False}, name


def test_every_variable_compose_interpolates_has_a_default() -> None:
    used = re.findall(r"(?<!\$)\$\{([A-Z0-9_]+)(:-[^}]*)?\}", COMPOSE_TEXT)

    assert used, "the scan found nothing to check"
    assert sorted({name for name, default in used if not default}) == []


def test_each_default_is_the_value_in_env_example_so_the_two_cannot_drift() -> None:
    listed = example()
    for name, default in re.findall(r"(?<!\$)\$\{([A-Z0-9_]+):-([^}]*)\}", COMPOSE_TEXT):
        assert listed[name] == default, (
            f"{name}: compose says {default!r}, .env.example says {listed[name]!r}"
        )


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker is not installed here")
def test_docker_compose_resolves_the_file_with_no_env_file_at_all(tmp_path: Path) -> None:
    for name in ("docker-compose.yml", ".env.example"):
        shutil.copy(ROOT / name, tmp_path / name)

    result = subprocess.run(
        ["docker", "compose", "config", "--format", "json"],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "variable is not set" not in result.stderr  # nothing silently became a blank string


# --- make test ------------------------------------------------------------------------------


def test_the_makefile_has_the_targets_the_docs_name() -> None:
    declared = re.search(r"^\.PHONY:(.*)$", MAKEFILE, re.MULTILINE)
    assert declared
    for target in ("up", "down", "test", "lint", "openapi"):
        assert target in declared.group(1).split(), target
        make_target(target)


def test_make_test_runs_every_test_in_the_container_with_integration_required() -> None:
    recipe = make_target("test")

    assert "docker compose exec" in recipe and "REQUIRE_INTEGRATION=1" in recipe
    assert "pytest" in recipe


def test_make_test_blanks_every_provider_key_so_a_key_in_env_cannot_reach_a_paid_api() -> None:
    recipe = make_target("test")

    for key in ("DEEPGRAM_API_KEY", "GROQ_API_KEY", "LLM_API_KEY"):
        assert f"-e {key}=" in recipe, key


def test_env_example_lists_the_provider_settings_empty() -> None:
    """ADR-0015: switching language-model provider is these lines of .env, nothing else."""
    listed = example()
    for name in ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_API_KEY", "LLM_LICENCE", "STT_BASE_URL"):
        assert listed.get(name) == "", name


def test_make_up_makes_an_env_file_from_the_example_when_there_is_none() -> None:
    recipe = make_target("up")

    assert "cp .env.example .env" in recipe and "docker compose up -d --build" in recipe


def test_make_openapi_runs_the_export_script() -> None:
    assert "scripts/export_openapi.py" in make_target("openapi")


def test_the_readme_has_a_quick_start_with_the_real_commands() -> None:
    for command in (
        "cp .env.example .env",
        "docker compose up -d",
        "make test",
        "make openapi",
        "/ready",
    ):
        assert command in README, command


def test_the_readme_says_what_the_token_is_for() -> None:
    assert "API_TOKEN" in README and "Authorization: Bearer" in README
