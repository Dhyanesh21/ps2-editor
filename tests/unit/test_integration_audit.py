"""The Integration Standard audit (I1 to I10) says only what the files and tests can back up.

`docs/integration-audit.md` lists each of the form's ten points in the form's own words, a
Yes/Partial/No, and the evidence. These tests do not judge the evidence; they check that it
exists: every file named is there, every test named is defined, the marks add up, and the words
are the form's (read from the form itself where it is on this machine, since it is not committed).
"""

import ast
import html
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
AUDIT = ROOT / "docs" / "integration-audit.md"
MAP = ROOT / "docs" / "requirement-id-map.md"
FORM = ROOT / "docs" / "brief" / "Assessment2_NagaDhyanesh.xlsx"
MARKS = {"Yes": 2, "Partial": 1, "No": 0}


@dataclass
class Point:
    ident: str
    title: str
    wording: str
    status: str
    refs: list[str]
    text: str


def audit_points() -> list[Point]:
    text = AUDIT.read_text()
    points = []
    for block in re.split(r"^### ", text, flags=re.MULTILINE)[1:]:
        head, _, body = block.partition("\n")
        match = re.match(r"(I\d+) — (.+)", head)
        if not match:
            continue
        wording = " ".join(
            line.removeprefix("> ").strip() for line in body.splitlines() if line.startswith("> ")
        )
        status = re.search(r"\*\*Status: (Yes|Partial|No)\*\*", body)
        points.append(
            Point(
                match.group(1),
                match.group(2).strip(),
                wording,
                status.group(1) if status else "",
                re.findall(r"`([^`\s]+)`", body),
                body,
            )
        )
    return points


def form_points() -> list[tuple[str, str]]:
    """(title, wording) of the ten Integration Standard points, read from the form's workbook."""
    with zipfile.ZipFile(FORM) as book:
        raw = re.findall(r"<si>(.*?)</si>", book.read("xl/sharedStrings.xml").decode(), re.DOTALL)
    strings = [html.unescape(re.sub(r"<[^>]+>", "", item)) for item in raw]
    start = strings.index("Integration Standard - 2 marks each (20)") + 4  # past the two headers
    pairs = [(strings[i], strings[i + 1]) for i in range(start, start + 20, 2)]
    assert [t.split(".")[0] for t, _ in pairs] == [str(n) for n in range(1, 11)]
    return pairs


def defined_in(path: Path) -> set[str]:
    return {
        node.name
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }


# --- the audit is complete and adds up ------------------------------------------------------


def test_the_audit_has_the_ten_points_in_order() -> None:
    assert [p.ident for p in audit_points()] == [f"I{n}" for n in range(1, 11)]


def test_each_point_has_a_status_and_the_forms_wording() -> None:
    for point in audit_points():
        assert point.status in MARKS, point.ident
        assert len(point.wording) > 40, point.ident


def test_the_marks_claimed_add_up() -> None:
    claimed = re.search(r"\*\*Marks claimed: (\d+) / 20\*\*", AUDIT.read_text())
    assert claimed

    assert int(claimed.group(1)) == sum(MARKS[p.status] for p in audit_points())


def test_the_batch_runner_claim_cites_the_runner_and_its_tests() -> None:
    i10 = next(p for p in audit_points() if p.ident == "I10")

    assert i10.status == "Yes" and "python -m runner" in i10.text
    assert any(ref.startswith("tests/unit/test_runner_") and "::" in ref for ref in i10.refs)


def test_the_batch_runner_claim_matches_the_runner() -> None:
    """Re-judged in Phase 6 when `runner/` appeared: I10 may claim a runner only while one exists."""
    i10 = next(p for p in audit_points() if p.ident == "I10")
    exists = (ROOT / "runner" / "__main__.py").exists()

    assert (i10.status != "No") == exists


def test_background_jobs_stay_partial_while_the_largest_uploads_take_over_two_seconds() -> None:
    """ADR-0010 moved the S3 write into the job; a 500 MiB body still takes about 3 s to read."""
    i3 = next(p for p in audit_points() if p.ident == "I3")

    assert i3.status == "Partial" and "500 MiB" in i3.text and "ADR-0010" in i3.text


def test_every_point_that_scores_cites_at_least_one_test() -> None:
    for point in audit_points():
        if point.status != "No":
            assert [r for r in point.refs if "::" in r], point.ident


# --- the evidence exists --------------------------------------------------------------------


def test_every_file_the_audit_cites_exists_and_every_test_it_cites_is_defined() -> None:
    problems = []
    for point in audit_points():
        for ref in point.refs:
            path_part, _, name = ref.partition("::")
            if not re.match(r"^[\w./-]+\.(py|md|yaml|yml|txt|json)$", path_part):
                continue  # a command or a setting name, not a file
            path = ROOT / path_part
            if not path.exists():
                problems.append(f"{point.ident}: {path_part} is missing")
            elif name and path.suffix == ".py":
                name = re.sub(r"\[.*\]$", "", name)
                if name not in defined_in(path):
                    problems.append(f"{point.ident}: {path_part} has no {name}")

    assert problems == []


# --- the words are the form's ---------------------------------------------------------------


def test_the_map_and_the_audit_use_the_same_titles_and_wording() -> None:
    text = MAP.read_text()

    assert "not yet checked" not in text.lower()
    for point in audit_points():
        assert point.title in text, point.ident
        assert point.wording in text, point.ident


@pytest.mark.skipif(not FORM.exists(), reason="the submission form is not committed")
def test_the_wording_is_the_forms_own() -> None:
    for point, (title, wording) in zip(audit_points(), form_points(), strict=True):
        assert point.title == title.split(". ", 1)[1], point.ident
        assert point.wording == wording, point.ident
