"""Token auth (I3): every /api/v1 route needs the bearer token, /health does not.

A request without a valid token is refused before anything else happens: before the rate limit,
before the body is read and before an Idempotency-Key is claimed. The comparison is made by
`hmac.compare_digest`: `==` stops at the first differing byte, so how long it takes tells a
caller how much of a guess was right. No test can see that timing, so one test patches
`compare_digest` and checks that the decision really comes from it.
"""

import ast
import hmac
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api import deps
from app.api.auth import caller_id
from app.api.errors import ERRORS
from app.api.main import app
from app.api.settings import ApiSettings
from app.db import IdempotencyRecord
from tests.fixtures.api import TOKEN
from tests.unit.test_api_routes import (  # noqa: F401 - the api fixture, reused as is
    V1,
    Api,
    api,
    documented_routes,
    error_of,
    start_session,
)
from tests.unit.test_logging import Lines, lines  # noqa: F401 - the fixture, reused as is

ROOT = Path(__file__).parents[2]


def anonymous() -> TestClient:
    """The same app (and the api fixture's fakes) with no Authorization header."""
    return TestClient(app)


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


V1_ROUTES = sorted(
    (method, concrete(path)) for method, path in documented_routes() if path.startswith(f"{V1}/")
)


def use_token(token: str) -> None:
    app.dependency_overrides[deps.get_api_settings] = lambda: ApiSettings(
        api_token=SecretStr(token), rate_limit_requests=1000
    )


# --- who gets in ----------------------------------------------------------------------------


def test_the_scan_finds_the_routes_this_file_protects() -> None:
    assert len(V1_ROUTES) >= 7  # a guard on the scan: if it finds nothing, nothing is tested


@pytest.mark.parametrize(("method", "path"), V1_ROUTES)
def test_every_v1_route_refuses_a_request_with_no_token(api: Api, method: str, path: str) -> None:
    response = anonymous().request(method, path)

    error = error_of(response)
    assert response.status_code == 401 and error["code"] == "UNAUTHORIZED"
    assert error["retryable"] is False
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_a_request_with_the_token_gets_in(api: Api) -> None:
    response = api.client.get(f"{V1}/jobs/none")

    assert response.status_code == 404  # past the guard, on to "no such job"


def test_the_scheme_name_is_not_case_sensitive(api: Api) -> None:
    response = anonymous().get(f"{V1}/jobs/none", headers={"Authorization": f"bearer {TOKEN}"})

    assert response.status_code == 404


@pytest.mark.parametrize(
    "header",
    [
        "Bearer wrong-token-0000",
        f"Bearer {TOKEN}x",  # one byte too long
        f"Bearer {TOKEN[:-1]}",  # one byte short
        f"Basic {TOKEN}",
        f"Token {TOKEN}",
        TOKEN,  # no scheme
        "Bearer",
        "Bearer ",
        f"Bearer {TOKEN} extra",
        f"Bearer  {TOKEN}",
    ],
)
def test_a_wrong_or_malformed_token_is_refused(api: Api, header: str) -> None:
    response = anonymous().get(f"{V1}/jobs/none", headers={"Authorization": header})

    assert response.status_code == 401 and error_of(response)["code"] == "UNAUTHORIZED"


def test_the_refusal_does_not_say_which_part_was_wrong(api: Api) -> None:
    missing = anonymous().get(f"{V1}/jobs/none")
    wrong = anonymous().get(f"{V1}/jobs/none", headers={"Authorization": "Bearer nope"})
    scheme = anonymous().get(f"{V1}/jobs/none", headers={"Authorization": f"Basic {TOKEN}"})

    assert missing.json() == wrong.json() == scheme.json()


def test_the_health_check_needs_no_token(api: Api) -> None:
    response = anonymous().get("/health")

    assert response.status_code == 200 and response.json() == {"status": "ok"}


def test_an_unknown_path_is_not_found_not_unauthorized(api: Api) -> None:
    response = anonymous().get(f"{V1}/no-such-route")

    assert response.status_code == 404 and error_of(response)["code"] == "NOT_FOUND"


def test_with_no_token_configured_nothing_gets_in(api: Api, lines: Lines) -> None:
    use_token("")

    empty = anonymous().get(f"{V1}/jobs/none", headers={"Authorization": "Bearer "})
    anything = anonymous().get(f"{V1}/jobs/none", headers={"Authorization": f"Bearer {TOKEN}"})

    assert empty.status_code == anything.status_code == 401  # closed, never open by default
    assert any("API_TOKEN" in line["message"] for line in lines.all())  # the operator is told


def test_the_unauthorized_code_is_in_the_registry_as_a_401() -> None:
    assert ERRORS["UNAUTHORIZED"].status == 401 and ERRORS["UNAUTHORIZED"].retryable is False


# --- refused before anything else happens ---------------------------------------------------


def test_a_refused_request_claims_no_idempotency_key_and_queues_nothing(api: Api) -> None:
    session_id = start_session(api)

    response = anonymous().post(
        f"{V1}/sessions/{session_id}/render", headers={"Idempotency-Key": "k-refused"}
    )

    with api.sessions() as db:
        assert db.query(IdempotencyRecord).count() == 0
    assert response.status_code == 401 and api.queue.calls == []


def test_a_refused_request_does_not_touch_the_rate_limit(api: Api) -> None:
    anonymous().get(f"{V1}/jobs/none", headers={"Authorization": "Bearer nope"})

    assert api.redis.counts == {}


# --- the comparison is compare_digest -------------------------------------------------------


def test_the_decision_comes_from_compare_digest_when_it_says_yes(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Any, Any]] = []

    def always_yes(a: Any, b: Any) -> bool:
        seen.append((a, b))
        return True

    monkeypatch.setattr(hmac, "compare_digest", always_yes)

    response = anonymous().get(f"{V1}/jobs/none", headers={"Authorization": "Bearer wrong"})

    assert response.status_code == 404  # let in, though the token is wrong
    assert seen and all(isinstance(a, bytes) and isinstance(b, bytes) for a, b in seen)


def test_the_decision_comes_from_compare_digest_when_it_says_no(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hmac, "compare_digest", lambda a, b: False)

    response = api.client.get(f"{V1}/jobs/none")  # the right token

    assert response.status_code == 401


def test_the_comparison_sees_digests_not_the_token_itself(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Equal-length inputs, so even the length of the real token is not leaked."""
    seen: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)

    anonymous().get(f"{V1}/jobs/none", headers={"Authorization": "Bearer short"})

    [(given, wanted)] = seen
    assert len(given) == len(wanted) and TOKEN.encode() not in (given, wanted)


SECRET_NAME = re.compile(r"token|signature|digest|secret|hmac", re.IGNORECASE)


@pytest.mark.parametrize("module", ["app/api/auth.py", "app/jobs/callbacks.py"])
def test_no_secret_is_compared_with_equals(module: str) -> None:
    """A source check beside the behaviour tests: `==` on a token or signature is the bug."""
    tree = ast.parse((ROOT / module).read_text())
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and any(
            isinstance(o, ast.Eq | ast.NotEq) for o in node.ops
        ):
            names = [
                n.id if isinstance(n, ast.Name) else n.attr
                for n in ast.walk(node)
                if isinstance(n, ast.Name | ast.Attribute)
            ]
            if any(SECRET_NAME.search(name) for name in names):
                found.append(ast.unparse(node))

    assert found == [], f"use hmac.compare_digest, not ==: {found}"


# --- the caller ----------------------------------------------------------------------------


def test_the_caller_id_is_short_stable_and_does_not_contain_the_token() -> None:
    first, again, other = caller_id(TOKEN), caller_id(TOKEN), caller_id(TOKEN + "x")

    assert first == again != other
    assert re.fullmatch(r"[0-9a-f]{16}", first) and TOKEN not in first


def test_an_idempotency_key_is_kept_under_the_caller(api: Api) -> None:
    session_id = start_session(api)

    api.client.post(f"{V1}/sessions/{session_id}/render", headers={"Idempotency-Key": "k-1"})

    with api.sessions() as db:
        [record] = db.query(IdempotencyRecord).all()
    assert record.scope == caller_id(TOKEN) and TOKEN not in record.scope


def test_two_callers_may_use_the_same_key_without_seeing_each_other(api: Api) -> None:
    session_id = start_session(api)
    key = {"Idempotency-Key": "shared-key"}
    mine = api.client.post(f"{V1}/sessions/{session_id}/render", headers=key)

    use_token("a-second-callers-token")
    theirs = anonymous().post(
        f"{V1}/sessions/{session_id}/render",
        headers={**key, "Authorization": "Bearer a-second-callers-token"},
    )

    assert mine.status_code == theirs.status_code == 202
    assert "Idempotent-Replayed" not in theirs.headers  # their own job, not a replay of mine
    assert mine.json()["job_id"] != theirs.json()["job_id"]
    assert len(api.queue.calls) == 2


# --- what is never logged ------------------------------------------------------------------


def test_no_token_given_or_configured_reaches_a_log_line(
    api: Api, lines: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No API_TOKEN in the environment: redaction is not what keeps these out, our code is.
    monkeypatch.delenv("API_TOKEN", raising=False)
    anonymous().get(f"{V1}/jobs/none", headers={"Authorization": "Bearer guessed-0123456789"})
    anonymous().get(f"{V1}/jobs/none")
    api.client.get(f"{V1}/jobs/none")

    text = lines.text()
    assert "guessed-0123456789" not in text and TOKEN not in text
    assert json.dumps(lines.all())  # the lines are well-formed JSON all the way through


# --- the contract says so ------------------------------------------------------------------


def test_the_openapi_document_declares_the_bearer_scheme_on_every_v1_operation() -> None:
    document = app.openapi()

    scheme = document["components"]["securitySchemes"]
    assert any(item["type"] == "http" and item["scheme"] == "bearer" for item in scheme.values())
    for path, item in document["paths"].items():
        for method, operation in item.items():
            has_security = bool(operation.get("security"))
            assert has_security == path.startswith(f"{V1}/"), f"{method.upper()} {path}"
