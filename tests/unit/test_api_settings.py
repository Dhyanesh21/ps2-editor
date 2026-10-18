"""API settings come from the environment (I6), and the upload default is deliberately modest.

The whole upload is held in memory while it is stored and again in the worker, so the default
stays at 512 MiB until ObjectStore can stream (put_file / get_to_path, a separate commit).
"""

from pathlib import Path

import pytest

from app.api.settings import ApiSettings

EXAMPLE = Path(__file__).parents[2] / ".env.example"
MIB = 1024 * 1024


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("MAX_UPLOAD_BYTES", "MAX_INSTRUCTION_CHARS", "RESULT_LINK_EXPIRES_S", "REDIS_URL"):
        monkeypatch.delenv(name, raising=False)


def example_values() -> dict[str, str]:
    pairs = (
        line.split("=", 1)
        for line in EXAMPLE.read_text().splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    return {key.strip(): value.strip() for key, value in pairs}


def test_the_upload_default_is_512_mib() -> None:
    assert ApiSettings().max_upload_bytes == 512 * MIB


def test_the_upload_limit_can_be_set_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_UPLOAD_BYTES", str(2048 * MIB))

    assert ApiSettings().max_upload_bytes == 2048 * MIB


def test_env_example_lists_the_same_defaults_as_the_code() -> None:
    settings = ApiSettings()
    values = example_values()

    assert int(values["MAX_UPLOAD_BYTES"]) == settings.max_upload_bytes
    assert int(values["MAX_INSTRUCTION_CHARS"]) == settings.max_instruction_chars
    assert int(values["RESULT_LINK_EXPIRES_S"]) == settings.result_link_expires_s


def test_env_example_says_why_the_upload_limit_is_modest() -> None:
    text = EXAMPLE.read_text()

    assert "held in memory" in text and "put_file" in text  # the follow-up it waits for
