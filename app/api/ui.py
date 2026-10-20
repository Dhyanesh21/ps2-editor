"""The demo page: one static file that calls the public /api/v1 routes like any other client.

Not part of the API contract (kept out of openapi.yaml) and needs no token to load: it holds no
data. The token is typed into the page and sent by the browser on each /api/v1 call.
"""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

PAGE = Path(__file__).parent / "ui" / "index.html"
router = APIRouter(include_in_schema=False)


@router.get("/ui")
def ui() -> HTMLResponse:
    return HTMLResponse(PAGE.read_text(encoding="utf-8"))


@router.get("/")
def root() -> RedirectResponse:
    return RedirectResponse("/ui")
