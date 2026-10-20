"""The demo page (/ui): one static file that only calls the public /api/v1 routes.

The script chips must send exactly the session files' words: the parse cache is keyed on the
instruction text, so a chip that drifts from the YAML would quietly cost a live LLM parse.
"""

import json
import re
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from app.api.main import app
from app.api.openapi import render_openapi

ROOT = Path(__file__).parents[2]
PAGE = ROOT / "app" / "api" / "ui" / "index.html"
client = TestClient(app)


def chips() -> dict[str, list[str]]:
    found = re.search(
        r'<script type="application/json" id="scripts">(.*?)</script>', PAGE.read_text(), re.DOTALL
    )
    assert found, "the page keeps its chips in a JSON script block"
    loaded: dict[str, list[str]] = json.loads(found.group(1))
    return loaded


def session_lines(name: str) -> list[str]:
    session = yaml.safe_load((ROOT / "sessions" / f"{name}.yaml").read_text())
    lines: list[str] = []
    for step in session["steps"]:
        if "instruction" in step:
            lines.append(step["instruction"])
            if "answer" in step:
                lines.append(step["answer"])
    return lines


def test_the_page_is_served_without_a_token() -> None:
    response = client.get("/ui")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")


def test_the_root_redirects_to_the_page() -> None:
    response = client.get("/", follow_redirects=False)

    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/ui"


def test_the_page_is_not_part_of_the_api_contract() -> None:
    document = yaml.safe_load(render_openapi(app))

    assert "/ui" not in document["paths"]
    assert "/" not in document["paths"]


def test_the_chips_send_exactly_the_session_files_words() -> None:
    assert chips() == {
        "worked_example": session_lines("worked_example"),
        "hard_06": session_lines("hard_06"),
    }


def test_server_text_never_becomes_markup() -> None:
    # captions and instructions are user text: textContent only, so none of it can inject HTML
    assert "innerHTML" not in PAGE.read_text()
