import os

import pytest
from typer.testing import CliRunner

from latex_clean_fig import clean
from latex_clean_fig.clean import DisposalError, app, dispose_files


@pytest.fixture
def project(tmp_path):
    (tmp_path / "main.tex").write_text(r"\includegraphics{figs/used}", encoding="utf-8")
    (tmp_path / "figs" / "sub").mkdir(parents=True)
    for f in ["figs/used.png", "figs/old.png", "figs/sub/old.png"]:
        (tmp_path / f).write_text(f)
    return tmp_path


@pytest.fixture
def fake_trash(monkeypatch):
    trashed = []

    def _trash(path):
        trashed.append(os.path.basename(path))
        os.remove(path)

    monkeypatch.setattr(clean, "_trash", _trash)
    return trashed


def run(project, *args, input=None):
    return CliRunner().invoke(app, [str(project / "main.tex"), str(project / "figs"), *args], input=input)


def test_default_moves_to_trash(project, fake_trash):
    r = run(project, "--yes")
    assert r.exit_code == 0, r.output
    assert sorted(fake_trash) == ["old.png", "old.png"]
    assert "to the trash" in r.output
    assert (project / "figs/used.png").exists()


def test_trash_failure_never_falls_back_to_delete(project, monkeypatch):
    def broken(path):
        raise DisposalError("no trash on this system")

    monkeypatch.setattr(clean, "_trash", broken)
    r = run(project, "--yes")
    assert r.exit_code == 1
    assert (project / "figs/old.png").exists()
    assert (project / "figs/sub/old.png").exists()
    assert "--move-to" in r.output


def test_move_to_keeps_structure(project, tmp_path):
    dest = tmp_path / "unused"
    r = run(project, "--yes", "--move-to", str(dest))
    assert r.exit_code == 0, r.output
    assert (dest / "old.png").read_text() == "figs/old.png"
    assert (dest / "sub" / "old.png").read_text() == "figs/sub/old.png"
    assert not (project / "figs/old.png").exists()
    assert (project / "figs/used.png").exists()


def test_move_to_inside_folder_is_not_rescanned(project):
    dest = project / "figs" / "_unused"
    assert run(project, "--yes", "--move-to", str(dest)).exit_code == 0
    # Second run must not see the moved files as candidates.
    r = run(project, "--yes", "--move-to", str(dest))
    assert "No unused images were found." in r.output
    assert (dest / "old.png").exists()


def test_move_to_does_not_overwrite(project, tmp_path):
    dest = tmp_path / "unused"
    dest.mkdir()
    (dest / "old.png").write_text("earlier")
    run(project, "--yes", "--move-to", str(dest))
    assert (dest / "old.png").read_text() == "earlier"
    assert (dest / "old-1.png").read_text() == "figs/old.png"


def test_permanent_delete(project):
    r = run(project, "--permanent", input="y\n")
    assert r.exit_code == 0
    assert "cannot be undone" in r.output
    assert not (project / "figs/old.png").exists()


def test_move_to_and_permanent_conflict(project):
    assert run(project, "--permanent", "--move-to", "x").exit_code == 2


def test_no_references_requires_force(tmp_path, fake_trash):
    (tmp_path / "main.tex").write_text(r"\mycustomfig{a}", encoding="utf-8")
    (tmp_path / "a.png").touch()
    r = CliRunner().invoke(app, [str(tmp_path / "main.tex"), str(tmp_path), "--yes"])
    assert r.exit_code == 2 and (tmp_path / "a.png").exists()
    r = CliRunner().invoke(app, [str(tmp_path / "main.tex"), str(tmp_path), "--yes", "--force"])
    assert r.exit_code == 0 and not (tmp_path / "a.png").exists()


def test_dispose_files_validates_action(tmp_path):
    with pytest.raises(ValueError):
        dispose_files([], str(tmp_path), "move")
    with pytest.raises(ValueError):
        dispose_files([], str(tmp_path), "shred")
