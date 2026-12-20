import os

import pytest
from typer.testing import CliRunner

from latex_clean_fig.clean import app, find_unused_images, strip_comments


def make_project(tmp_path, tex, files, extra_tex=None):
    (tmp_path / "main.tex").write_text(tex, encoding="utf-8")
    for name, content in (extra_tex or {}).items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(content, encoding="utf-8")
    for f in files:
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).touch()
    return str(tmp_path / "main.tex")


def unused_rel(tmp_path, tex_path, folder=None, **kw):
    folder = folder or str(tmp_path)
    _, _, unused = find_unused_images(folder, tex_path, **kw)
    return sorted(os.path.relpath(p, tmp_path).replace(os.sep, "/") for p in unused)


def test_starred_and_multiline_options(tmp_path):
    tex = r"""
\includegraphics*[width=3cm]{figs/star}
\includegraphics[
  width=0.5\textwidth,
  trim={1cm 0 0 0}, clip
]{figs/multi}
"""
    t = make_project(tmp_path, tex, ["figs/star.pdf", "figs/multi.png", "figs/old.png"])
    assert unused_rel(tmp_path, t) == ["figs/old.png"]


def test_dot_in_filename(tmp_path):
    t = make_project(tmp_path, r"\includegraphics{figs/fig.v2}", ["figs/fig.v2.pdf", "figs/fig.pdf"])
    assert unused_rel(tmp_path, t) == ["figs/fig.pdf"]


def test_same_basename_in_different_dirs(tmp_path):
    t = make_project(tmp_path, r"\includegraphics{figs/a/plot}", ["figs/a/plot.pdf", "figs/b/plot.pdf"])
    assert unused_rel(tmp_path, t) == ["figs/b/plot.pdf"]


def test_explicit_extension_keeps_only_that_file(tmp_path):
    t = make_project(tmp_path, r"\includegraphics{plot.png}", ["plot.png", "plot.pdf"])
    assert unused_rel(tmp_path, t) == ["plot.pdf"]


def test_compiled_pdf_is_never_removed(tmp_path):
    t = make_project(tmp_path, r"\includegraphics{a}", ["a.png", "main.pdf"])
    assert unused_rel(tmp_path, t) == []


def test_other_commands(tmp_path):
    tex = r"""
\includepdf[pages=-]{appendix}
\includestandalone{tikz/diagram}
\includesvg[width=2cm]{logo}
\begin{overpic}[scale=.5]{photo}\end{overpic}
\epsfig{file=old.eps,width=3cm}
"""
    files = ["appendix.pdf", "tikz/diagram.pdf", "logo.svg", "photo.jpg", "old.eps", "x.png"]
    t = make_project(tmp_path, tex, files)
    assert unused_rel(tmp_path, t) == ["x.png"]


def test_inputs_bare_subfile_and_subimport(tmp_path):
    tex = r"""
\input chap1
\subfile{chap2}
\subimport{parts/}{intro}
"""
    extra = {
        "chap1.tex": r"\includegraphics{one}",
        "chap2.tex": r"\includegraphics{two}",
        "parts/intro.tex": r"\includegraphics{pic}",
    }
    t = make_project(tmp_path, tex, ["one.png", "two.png", "parts/pic.png", "pic.png"], extra)
    assert unused_rel(tmp_path, t) == ["pic.png"]


def test_graphicspath(tmp_path):
    tex = "\\graphicspath{{img/}{other/}}\n\\includegraphics{a}\\includegraphics{b}"
    t = make_project(tmp_path, tex, ["img/a.png", "other/b.pdf", "img/c.png"])
    assert unused_rel(tmp_path, t) == ["img/c.png"]


def test_macro_reference_falls_back_to_basename(tmp_path):
    tex = "\\newcommand{\\figdir}{figs}\n\\includegraphics{\\figdir/plot}"
    t = make_project(tmp_path, tex, ["figs/plot.pdf", "figs/other.pdf"])
    assert unused_rel(tmp_path, t) == ["figs/other.pdf"]


def test_comments(tmp_path):
    assert strip_comments("a % b") == "a "
    assert strip_comments(r"50\% done % note") == r"50\% done "
    assert strip_comments(r"line\\% comment") == "line\\\\"


def test_exclude(tmp_path):
    t = make_project(tmp_path, r"\includegraphics{a}", ["a.png", "logos/keep.png", "b.png"])
    assert unused_rel(tmp_path, t, exclude=["logos/*"]) == ["b.png"]


def test_cli_dry_run_does_not_delete(tmp_path):
    t = make_project(tmp_path, r"\includegraphics{a}", ["a.png", "b.png"])
    r = CliRunner().invoke(app, [t, str(tmp_path), "--dry-run"])
    assert r.exit_code == 0
    assert (tmp_path / "b.png").exists()
    assert "nothing was changed" in r.output


def test_cli_check_exit_code(tmp_path):
    t = make_project(tmp_path, r"\includegraphics{a}", ["a.png", "b.png"])
    assert CliRunner().invoke(app, [t, str(tmp_path), "--check"]).exit_code == 1


def test_cli_confirmation(tmp_path):
    t = make_project(tmp_path, r"\includegraphics{a}", ["a.png", "b.png"])
    r = CliRunner().invoke(app, [t, str(tmp_path)], input="n\n")
    assert (tmp_path / "b.png").exists() and r.exit_code == 1
    r = CliRunner().invoke(app, [t, str(tmp_path), "--yes", "--permanent"])
    assert not (tmp_path / "b.png").exists() and (tmp_path / "a.png").exists()
