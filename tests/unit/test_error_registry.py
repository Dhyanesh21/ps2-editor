"""One registry of error codes (I5): every code in the code, the README and the envelope agree.

The list of codes is not typed out here. It is read from `app/` itself (every `SomeError("CODE")`
call and every code constant), so a code added later without a registry entry or a README row
fails here instead of reaching a user as a bare 400.
"""

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.errors import ERRORS, WARNING_CODES, ApiError, install_handlers
from app.engine.history import HistoryError
from app.engine.replay import ReplayError
from app.engine.timemap import TimeMapError
from app.engine.validator import LanguageError
from app.jobs.errors import ServiceError
from app.media.errors import MediaError
from app.storage.base import StorageError

ROOT = Path(__file__).parents[2]
CODE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")  # UNSUPPORTED is one word, and a code
CONSTANT = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)+$")  # a module constant: "GET" is not a code
EXCEPTIONS: dict[str, type[Exception]] = {
    "HistoryError": HistoryError,
    "ReplayError": ReplayError,
    "TimeMapError": TimeMapError,
    "LanguageError": LanguageError,
    "MediaError": MediaError,
    "StorageError": StorageError,
    "ServiceError": ServiceError,
    "ApiError": ApiError,
}
# Retryable, as the brief and the README table say. URL_FETCH_FAILED depends on the cause.
RETRYABLE = {
    "MEDIA_TOOL_FAILED",
    "STT_PROVIDER_UNAVAILABLE",
    "PROVIDER_UNAVAILABLE",
    "STORAGE_UNAVAILABLE",
    "INTAKE_TIMEOUT",
    "RENDER_TIMEOUT",
    "IDEMPOTENCY_IN_PROGRESS",
    "RATE_LIMITED",
    "NOT_READY",
    "INSTRUCTION_TIMEOUT",
}
DEPENDS_ON_CAUSE = {"URL_FETCH_FAILED"}


@dataclass(frozen=True)
class Site:
    """One place in app/ that names a code."""

    exception: str | None  # the class called, or None for a constant / warning dict
    code: str
    retryable: bool | None  # the literal third argument of a MediaError, when there is one
    where: str


def _name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _text(node: ast.expr | None, pattern: re.Pattern[str] = CODE) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and pattern.match(node.value):
        return node.value
    return None


def scan() -> list[Site]:
    sites: list[Site] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text())
        where = str(path.relative_to(ROOT))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = _name(node)
                first = _text(node.args[0]) if node.args else None
                if first and name in EXCEPTIONS:
                    third = node.args[2] if len(node.args) > 2 else None
                    literal = third.value if isinstance(third, ast.Constant) else None
                    sites.append(
                        Site(name, first, literal if isinstance(literal, bool) else None, where)
                    )
                elif first and name and name.startswith("_") and name.endswith(("fail", "refused")):
                    pass  # wrappers whose result is a LanguageError/MediaError built elsewhere
                for keyword in node.keywords:
                    if keyword.arg == "code" and _text(keyword.value):
                        sites.append(Site(None, str(_text(keyword.value)), None, where))
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value == "code" and _text(value):
                        sites.append(Site(None, str(_text(value)), None, where))
        for node in tree.body:  # module-level constants such as TIMEOUT_ERROR = "INTAKE_TIMEOUT"
            if isinstance(node, ast.Assign) and _text(node.value, CONSTANT):
                sites.append(Site(None, str(_text(node.value, CONSTANT)), None, where))
    return sites


def resolver_codes() -> list[Site]:
    """`_fail("CODE", ...)` in the resolver builds a LanguageError."""
    found = []
    tree = ast.parse((ROOT / "app/engine/resolver.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _name(node) == "_fail" and node.args:
            code = _text(node.args[0])
            if code:
                found.append(Site("LanguageError", code, None, "app/engine/resolver.py"))
    return found


SITES = scan() + resolver_codes()


def readme_codes() -> dict[str, str]:
    rows = re.findall(
        r"^\| `([A-Z0-9_]+)` \|(.*)\|$", (ROOT / "README.md").read_text(), re.MULTILINE
    )
    return dict(rows)  # code -> "raised by | meaning"


# --- the registry matches the code ----------------------------------------------------------


def test_the_scan_finds_the_codes_it_is_meant_to() -> None:
    found = {site.code for site in SITES}

    # a guard on the scanner itself: if these vanish the scan is broken, not the code clean
    assert {
        "NOTHING_TO_UNDO",
        "STORAGE_UNAVAILABLE",
        "URL_FETCH_FAILED",
        "NOTHING_TO_TARGET",
    } <= found
    assert {"INTAKE_TIMEOUT", "RENDER_SYNC_FAILED", "VFR_NORMALISED", "CAPTION_HIDDEN"} <= found
    assert len(found) >= 40


def test_every_code_in_app_is_an_error_in_the_registry_or_a_known_warning() -> None:
    known = set(ERRORS) | set(WARNING_CODES)
    missing = {site.code: site.where for site in SITES if site.code not in known}

    assert missing == {}, f"add these to app/api/errors.py and the README table: {missing}"


def test_codes_are_upper_snake_case() -> None:
    for code in [*ERRORS, *WARNING_CODES]:
        assert CODE.match(code), code


def test_a_warning_is_never_also_an_error() -> None:
    assert set(ERRORS).isdisjoint(WARNING_CODES)


def test_every_error_has_a_real_status_and_a_message_in_plain_words() -> None:
    for code, spec in ERRORS.items():
        assert 400 <= spec.status <= 599, code
        assert spec.message and spec.message[0].isupper() and spec.message.endswith("."), code
        assert code not in spec.message  # a person reads this, not a log


def test_the_retryable_codes_are_exactly_the_documented_ones() -> None:
    marked = {code for code, spec in ERRORS.items() if spec.retryable is True}
    cause = {code for code, spec in ERRORS.items() if spec.retryable is None}

    assert marked == RETRYABLE
    assert cause == DEPENDS_ON_CAUSE


def test_raise_sites_that_say_retryable_agree_with_the_registry() -> None:
    checked = 0
    for site in SITES:
        if site.retryable is None or site.exception != "MediaError":
            continue
        expected = ERRORS[site.code].retryable
        if expected is not None:  # URL_FETCH_FAILED is decided per cause at the raise site
            assert site.retryable is expected, f"{site.code} at {site.where}"
            checked += 1
    assert checked >= 8


def test_url_fetch_failed_is_retryable_only_for_some_causes() -> None:
    flags = {s.retryable for s in SITES if s.code == "URL_FETCH_FAILED" and s.retryable is not None}

    assert flags == {True, False}


# --- the README table matches the registry --------------------------------------------------


def test_every_code_has_a_row_in_the_readme_table() -> None:
    rows = readme_codes()

    assert sorted(c for c in [*ERRORS, *WARNING_CODES] if c not in rows) == []


def test_the_readme_table_names_no_code_the_registry_lacks() -> None:
    stray = [code for code in readme_codes() if code not in ERRORS and code not in WARNING_CODES]

    assert stray == []


def test_a_warning_row_says_it_is_not_an_exception() -> None:
    rows = readme_codes()

    for code in WARNING_CODES:
        assert "not an exception" in rows[code], code


def test_the_readme_and_the_registry_agree_on_retryable() -> None:
    rows = readme_codes()
    for code, spec in ERRORS.items():
        meaning = rows[code]
        if "Not retryable" in meaning:
            assert spec.retryable is False, code
        elif "Retryable" in meaning:
            assert spec.retryable is not False, code


# --- every raise site comes out as the same envelope ----------------------------------------


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    app = FastAPI()
    install_handlers(app)

    @app.get("/raise/{name}/{code}")
    def raise_it(name: str, code: str, retryable: bool = False) -> None:
        make: dict[str, Any] = {
            "HistoryError": lambda: HistoryError(code),
            "ReplayError": lambda: ReplayError(code),
            "TimeMapError": lambda: TimeMapError(code),
            "LanguageError": lambda: LanguageError(code, "Say it another way."),
            "MediaError": lambda: MediaError(code, "The file did not work.", retryable),
            "StorageError": lambda: StorageError(code, "secret/storage/key/abc.mp4"),
            "ServiceError": lambda: ServiceError(code, "No such thing", {"id": "x"}),
            "ApiError": lambda: ApiError(code),
        }
        raise make[name]()

    yield TestClient(app)


RAISED = sorted({(s.exception, s.code) for s in SITES if s.exception and s.code in ERRORS})


@pytest.mark.parametrize(("name", "code"), RAISED)
def test_each_raised_code_leaves_as_the_registry_envelope(
    client: TestClient, name: str, code: str
) -> None:
    spec = ERRORS[code]

    response = client.get(f"/raise/{name}/{code}", params={"retryable": "true"})

    error = response.json()["error"]
    assert response.status_code == spec.status
    assert error["code"] == code
    assert error["retryable"] is (True if spec.retryable is None else spec.retryable)
    assert error["message"] and isinstance(error["details"], dict)
    assert set(error) == {"code", "message", "retryable", "details"}


def test_the_message_is_ours_never_the_exception_text_with_a_storage_key(
    client: TestClient,
) -> None:
    response = client.get("/raise/StorageError/STORAGE_UNAVAILABLE")

    assert "secret/storage/key" not in response.text
    assert response.json()["error"]["message"] == ERRORS["STORAGE_UNAVAILABLE"].message


def test_a_cause_dependent_code_takes_retryable_from_the_exception(client: TestClient) -> None:
    yes = client.get("/raise/MediaError/URL_FETCH_FAILED", params={"retryable": "true"})
    no = client.get("/raise/MediaError/URL_FETCH_FAILED", params={"retryable": "false"})

    assert yes.json()["error"]["retryable"] is True
    assert no.json()["error"]["retryable"] is False


def test_a_code_missing_from_the_registry_is_an_internal_error_not_a_made_up_status(
    client: TestClient,
) -> None:
    response = client.get("/raise/ServiceError/NOT_IN_THE_REGISTRY")

    error = response.json()["error"]
    assert response.status_code == 500 and error["code"] == "INTERNAL_ERROR"
    assert "NOT_IN_THE_REGISTRY" not in response.text
