"""`memory` answers with one short row per note, best first, and a limit."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import add_memory, make_project

from projects_orchestrator.__main__ import main


def _notes(fleet_dir: Path, count: int, body: str = "walrus one\nwalrus two") -> Path:
    project = make_project(fleet_dir, "alpha")
    for index in range(count):
        add_memory(project, f"note{index:02}.md", name=f"Note {index:02}", body=body)
    return project


def _run(fleet_dir: Path, capsys, *extra: str) -> list[str]:
    assert main(["memory", "walrus", "--root", str(fleet_dir), *extra]) == 0
    return capsys.readouterr().out.splitlines()


def test_one_row_per_note(fleet_dir: Path, capsys) -> None:
    _notes(fleet_dir, 2)
    assert len(_run(fleet_dir, capsys)) == 2


def test_ten_rows_by_default_then_the_rest_is_counted(fleet_dir: Path, capsys) -> None:
    _notes(fleet_dir, 13)
    lines = _run(fleet_dir, capsys)
    assert (len(lines), lines[-1].split()[:3]) == (11, ["3", "more", "notes"])


@pytest.mark.parametrize(("limit", "rows"), [("0", 13), ("2", 3)])
def test_limit_option(fleet_dir: Path, capsys, limit: str, rows: int) -> None:
    _notes(fleet_dir, 13)
    assert len(_run(fleet_dir, capsys, "--limit", limit)) == rows


def test_a_negative_limit_is_refused(fleet_dir: Path) -> None:
    with pytest.raises(SystemExit):
        main(["memory", "walrus", "--root", str(fleet_dir), "--limit", "-1"])


def test_a_row_shows_the_line_with_most_terms_shortened_around_it(fleet_dir: Path, capsys) -> None:
    body = "walrus alone\n" + "x " * 200 + "walrus tusk " + "y " * 200
    project = make_project(fleet_dir, "alpha")
    path = add_memory(project, "n.md", name="Title", body=body)
    assert main(["memory", "walrus", "tusk", "--root", str(fleet_dir)]) == 0
    row = capsys.readouterr().out.splitlines()[0]
    line = row.split(" — ", 1)[1]
    assert str(path.resolve()) in row and "Title" in row
    assert "walrus tusk" in line and len(line) <= 160


def test_json_gives_every_hit_unless_limited(fleet_dir: Path, capsys) -> None:
    _notes(fleet_dir, 12)
    assert len(json.loads("\n".join(_run(fleet_dir, capsys, "--json", "--limit", "3")))) == 3
    payload = json.loads("\n".join(_run(fleet_dir, capsys, "--json")))
    assert len(payload) >= 12
    assert set(payload[0]) >= {"file", "line_number", "line", "score", "matched"}
    assert payload[0]["total_notes"] == 12


def test_a_folder_linked_under_two_paths_is_one_note(
    fleet_dir: Path, tmp_path: Path, capsys
) -> None:
    project = _notes(fleet_dir, 1)
    real = project / ".claude" / "memory"
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "linked").mkdir()
    (tmp_path / "shared" / "linked" / "again.md").symlink_to(real / "note00.md")
    fleet_file = tmp_path / "fleet.yaml"
    fleet_file.write_text(
        f"roots: [{fleet_dir}]\nmemory_sources: [{tmp_path / 'shared'}]\n", encoding="utf-8"
    )
    assert main(["memory", "walrus", "--fleet", str(fleet_file)]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 1
