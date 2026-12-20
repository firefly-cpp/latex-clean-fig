import fnmatch
import os
import re
import shutil
from dataclasses import dataclass, field
from typing import List, Optional, Set

import typer

app = typer.Typer()

# File extensions treated as figures. Order does not matter: when a reference
# has no extension, every variant is kept (LaTeX picks one at compile time).
IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".pdf", ".eps", ".ps", ".svg",
    ".tif", ".tiff", ".gif", ".bmp", ".webp", ".jbig2", ".jb2", ".mps",
    ".pgf", ".tikz",
}

# Directories that are never scanned.
SKIP_DIRS = {".git", ".svn", ".hg", "__pycache__", "node_modules"}

_OPT = r"(?:\s*\[[^\]]*\])*"          # zero or more [...] option blocks, may span lines
_ARG = r"\s*\{\s*([^{}]+?)\s*\}"       # {argument}

# Commands whose (last) mandatory argument is a figure file.
IMAGE_PATTERNS = [
    re.compile(r"\\(?:includegraphics|adjincludegraphics)\*?" + _OPT + _ARG, re.S),
    re.compile(r"\\(?:includesvg|includeinkscape|includestandalone|includepdf)\*?" + _OPT + _ARG, re.S),
    re.compile(r"\\begin\s*\{overpic\}" + _OPT + _ARG, re.S),
    re.compile(r"\\(?:epsfig|psfig)\s*\{[^}]*?file\s*=\s*([^,}\s]+)", re.S),
]

# \input{f}, \include{f}, \subfile{f}, \InputIfFileExists{f}
INCLUDE_PATTERN = re.compile(r"\\(?:input|include|subfile|InputIfFileExists)" + _ARG, re.S)
# \input f   (TeX primitive form, no braces)
INPUT_BARE_PATTERN = re.compile(r"\\input\s+([^\s{\\]+)")
# \import{dir}{file}, \subimport{dir}{file}, also the starred versions
IMPORT_PATTERN = re.compile(r"\\(import|subimport|inputfrom|subinputfrom|includefrom|subincludefrom)\*?"
                            r"\s*\{\s*([^{}]*?)\s*\}\s*\{\s*([^{}]+?)\s*\}", re.S)
# \graphicspath{{dir1/}{dir2/}}
GRAPHICSPATH_PATTERN = re.compile(r"\\graphicspath\s*\{((?:\s*\{[^{}]*\}\s*)+)\}", re.S)


@dataclass
class Reference:
    """A figure reference as written in the source, plus the directory it is relative to."""
    name: str
    context_dir: str


@dataclass
class ScanResult:
    references: List[Reference] = field(default_factory=list)
    graphics_paths: List[str] = field(default_factory=list)
    files: Set[str] = field(default_factory=set)
    warnings: List[str] = field(default_factory=list)


def strip_comments(content: str) -> str:
    """Remove TeX comments while keeping escaped percent signs (\\%)."""
    out_lines = []
    for line in content.splitlines():
        i, n = 0, len(line)
        while i < n:
            ch = line[i]
            if ch == "\\":
                i += 2          # skip the escaped char (\\ , \% , \{ ...)
                continue
            if ch == "%":
                break
            i += 1
        out_lines.append(line[:i] if i < n else line)
    return "\n".join(out_lines)


def _resolve_tex(path: str) -> Optional[str]:
    for candidate in (path, path + ".tex"):
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return None


def scan_tex(tex_file: str, base_dir: Optional[str] = None, context_dir: Optional[str] = None,
             result: Optional[ScanResult] = None) -> ScanResult:
    """Recursively scan a LaTeX file and everything it inputs."""
    if result is None:
        result = ScanResult()
    if base_dir is None:
        base_dir = os.path.dirname(os.path.abspath(tex_file))
    if context_dir is None:
        context_dir = base_dir

    path = tex_file if os.path.isabs(tex_file) else os.path.join(context_dir, tex_file)
    file_path = _resolve_tex(path)
    if file_path is None:
        result.warnings.append(f"Included file not found: {tex_file}")
        return result
    if file_path in result.files:
        return result
    result.files.add(file_path)

    with open(file_path, "r", encoding="utf-8", errors="ignore") as fh:
        content = strip_comments(fh.read())

    for pattern in IMAGE_PATTERNS:
        for match in pattern.findall(content):
            name = match.strip().strip('"')
            if "#" in name or "\\" in name:
                result.warnings.append(
                    f"Figure reference uses a macro and cannot be resolved exactly: {name!r} "
                    f"(in {os.path.relpath(file_path, base_dir)})"
                )
            result.references.append(Reference(name, context_dir))

    for block in GRAPHICSPATH_PATTERN.findall(content):
        for d in re.findall(r"\{([^{}]*)\}", block):
            d = d.strip().strip('"')
            result.graphics_paths.append(os.path.normpath(os.path.join(context_dir, d)))

    for match in INCLUDE_PATTERN.findall(content) + INPUT_BARE_PATTERN.findall(content):
        scan_tex(match.strip(), base_dir, context_dir, result)

    current_dir = os.path.dirname(file_path)
    for cmd, directory, name in IMPORT_PATTERN.findall(content):
        root = current_dir if cmd.startswith("sub") else base_dir
        new_ctx = os.path.normpath(os.path.join(root, directory))
        scan_tex(name, base_dir, new_ctx, result)

    return result


def extract_included_images(tex_file: str) -> Set[str]:
    """Return figure references exactly as written in the LaTeX sources."""
    return {ref.name for ref in scan_tex(tex_file).references}


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def build_keep_set(scan: ScanResult, candidate_files: List[str]):
    """Decide which files are used. Returns (kept_paths, kept_basename_stems)."""
    candidates = {_norm(p) for p in candidate_files}
    keep_paths: Set[str] = set()
    fallback_stems: Set[str] = set()

    for ref in scan.references:
        name = ref.name
        search_dirs = [ref.context_dir] + scan.graphics_paths
        _, ext = os.path.splitext(name)
        has_ext = ext.lower() in IMAGE_EXTENSIONS

        matched = False
        for d in search_dirs:
            base = _norm(os.path.join(d, name))
            options = [base] if has_ext else [base] + [base + e for e in IMAGE_EXTENSIONS]
            hits = [o for o in options if o in candidates or os.path.normcase(o) in candidates]
            # Case-insensitive fallback for file systems that ignore case
            if not hits:
                lower = {o.lower() for o in options}
                hits = [c for c in candidates if c.lower() in lower]
            if hits:
                keep_paths.update(hits)
                matched = True

        if not matched:
            # Could not resolve the path (macro, unusual layout, folder outside the
            # project): be conservative and keep every file with the same basename.
            stem = os.path.basename(name)
            if has_ext:
                stem = os.path.splitext(stem)[0]
            fallback_stems.add(stem.lower())

    return keep_paths, fallback_stems


def find_image_files(folder: str, exclude: Optional[List[str]] = None,
                     skip_dirs: Optional[List[str]] = None) -> List[str]:
    exclude = exclude or []
    skip = {_norm(d) for d in (skip_dirs or [])}
    found = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs
                   if d not in SKIP_DIRS and _norm(os.path.join(root, d)) not in skip]
        for file_name in files:
            if os.path.splitext(file_name)[1].lower() not in IMAGE_EXTENSIONS:
                continue
            path = os.path.join(root, file_name)
            rel = os.path.relpath(path, folder)
            if any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(file_name, pat) for pat in exclude):
                continue
            found.append(path)
    return found


def find_unused_images(folder: str, tex_file: str, exclude: Optional[List[str]] = None,
                       skip_dirs: Optional[List[str]] = None):
    scan = scan_tex(tex_file)
    image_files = find_image_files(folder, exclude, skip_dirs)
    keep_paths, fallback_stems = build_keep_set(scan, image_files)

    # Never treat the compiled document itself (e.g. main.pdf) as a figure.
    tex_abs = os.path.abspath(tex_file)
    protected_stem = _norm(os.path.splitext(tex_abs)[0])

    unused = []
    for path in image_files:
        p = _norm(path)
        if p in keep_paths:
            continue
        if os.path.splitext(p)[0] == protected_stem:
            continue
        if os.path.splitext(os.path.basename(path))[0].lower() in fallback_stems:
            continue
        unused.append(path)
    return scan, image_files, sorted(unused)


# --------------------------------------------------------------------------- #
# Disposal of unused files
# --------------------------------------------------------------------------- #

ACTION_TRASH = "trash"
ACTION_MOVE = "move"
ACTION_DELETE = "delete"


class DisposalError(Exception):
    """Raised when a file could not be trashed, moved or deleted."""


def _unique_destination(dest: str) -> str:
    """Return dest, or dest with a numeric suffix if it already exists."""
    if not os.path.exists(dest):
        return dest
    stem, ext = os.path.splitext(dest)
    i = 1
    while os.path.exists(f"{stem}-{i}{ext}"):
        i += 1
    return f"{stem}-{i}{ext}"


def _trash(path: str) -> None:
    try:
        from send2trash import send2trash
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise DisposalError("the 'send2trash' package is not installed") from exc
    try:
        send2trash(path)
    except Exception as exc:  # send2trash raises several OS-specific types
        raise DisposalError(str(exc)) from exc


def dispose_files(paths: List[str], folder: str, action: str = ACTION_TRASH,
                  move_to: Optional[str] = None) -> List[str]:
    """Trash, move or delete `paths`. Returns the destination of each moved file
    (or the original path for trash/delete). Stops at the first failure and
    raises DisposalError, so a broken trash never falls back to deleting."""
    if action == ACTION_MOVE and not move_to:
        raise ValueError("move_to is required when action is 'move'")
    if action not in (ACTION_TRASH, ACTION_MOVE, ACTION_DELETE):
        raise ValueError(f"unknown action: {action}")

    results = []
    for path in paths:
        try:
            if action == ACTION_TRASH:
                _trash(path)
                results.append(path)
            elif action == ACTION_MOVE:
                # Keep the folder structure so files are easy to put back.
                rel = os.path.relpath(path, folder)
                dest = _unique_destination(os.path.join(move_to, rel))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.move(path, dest)
                results.append(dest)
            else:
                os.remove(path)
                results.append(path)
        except DisposalError as exc:
            raise DisposalError(f"{path}: {exc}") from exc
        except OSError as exc:
            raise DisposalError(f"{path}: {exc}") from exc
    return results


def remove_unused_images(folder: str, tex_file: str, dry_run: bool = False,
                         exclude: Optional[List[str]] = None, action: str = ACTION_DELETE,
                         move_to: Optional[str] = None):
    """Backwards-compatible API: returns (included_images, removed_file_names, total_files).

    `action` defaults to permanent deletion for compatibility with earlier
    versions; the command-line tool defaults to the trash instead."""
    skip = [move_to] if move_to else None
    scan, image_files, unused = find_unused_images(folder, tex_file, exclude, skip)
    if not dry_run:
        dispose_files(unused, folder, action, move_to)
    return {r.name for r in scan.references}, [os.path.basename(p) for p in unused], len(image_files)


@app.command()
def clean_images(
    tex_file: str = typer.Argument(..., help="Path to the main LaTeX file."),
    folder: str = typer.Argument(..., help="Path to the folder containing images."),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Only list files, do not touch anything."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation."),
    move_to: Optional[str] = typer.Option(None, "--move-to", "-m", metavar="DIR",
                                          help="Move unused images to DIR (keeping subfolders) instead of the trash."),
    permanent: bool = typer.Option(False, "--permanent",
                                   help="Delete permanently instead of moving to the trash."),
    force: bool = typer.Option(False, "--force",
                               help="Proceed even when no figure references were found."),
    exclude: List[str] = typer.Option([], "--exclude", "-e", help="Glob pattern to never touch (repeatable)."),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show detected references."),
    check: bool = typer.Option(False, "--check", help="Exit with code 1 if unused images exist (implies --dry-run)."),
):
    """Remove unused images from a folder based on a LaTeX file.

    By default unused images are moved to the system trash, so they can be restored."""
    if not os.path.isfile(tex_file):
        typer.echo("Error: The LaTeX file does not exist.", err=True)
        raise typer.Exit(code=2)
    if not os.path.isdir(folder):
        typer.echo("Error: The folder path is not valid.", err=True)
        raise typer.Exit(code=2)
    if move_to and permanent:
        typer.echo("Error: --move-to and --permanent cannot be used together.", err=True)
        raise typer.Exit(code=2)
    if move_to and os.path.exists(move_to) and not os.path.isdir(move_to):
        typer.echo("Error: --move-to must be a folder.", err=True)
        raise typer.Exit(code=2)
    if check:
        dry_run = True

    action = ACTION_MOVE if move_to else ACTION_DELETE if permanent else ACTION_TRASH
    skip = [move_to] if move_to else None
    scan, image_files, unused = find_unused_images(folder, tex_file, exclude, skip)
    ref_count = len({r.name for r in scan.references})

    if verbose:
        typer.echo(f"Scanned {len(scan.files)} LaTeX file(s).")
        for ref in sorted({r.name for r in scan.references}):
            typer.echo(f"  reference: {ref}")
        for gp in scan.graphics_paths:
            typer.echo(f"  graphicspath: {gp}")
    for w in scan.warnings:
        typer.secho(f"Warning: {w}", fg=typer.colors.YELLOW, err=True)

    typer.echo(f"Figure references found: {ref_count}")
    typer.echo(f"Image files in folder:   {len(image_files)}")
    typer.echo(f"Unused image files:      {len(unused)}")

    if not unused:
        typer.echo("No unused images were found.")
        return

    for path in unused:
        typer.echo(f"  {os.path.relpath(path, folder)}")

    # No references at all almost always means the wrong .tex file or an
    # unsupported command; acting on it would clear the whole folder.
    if ref_count == 0 and not force and not dry_run:
        typer.secho(
            "Error: no figure references were found, so every image would be removed. "
            "Check the LaTeX file, or use --force if this is intended.",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(code=2)

    if dry_run:
        typer.echo("Dry run: nothing was changed.")
        if check:
            raise typer.Exit(code=1)
        return

    if action == ACTION_MOVE:
        prompt = f"Move {len(unused)} file(s) to {move_to}?"
    elif action == ACTION_DELETE:
        prompt = f"Permanently delete {len(unused)} file(s)? This cannot be undone."
    else:
        prompt = f"Move {len(unused)} file(s) to the trash?"
    if not yes and not typer.confirm(prompt, default=False):
        typer.echo("Aborted.")
        raise typer.Exit(code=1)

    try:
        dispose_files(unused, folder, action, move_to)
    except DisposalError as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        if action == ACTION_TRASH:
            typer.echo("The trash is not available here. Use --move-to DIR, or --permanent "
                       "to delete the files.", err=True)
        typer.echo("Files after it in the list were not touched.", err=True)
        raise typer.Exit(code=1)

    if action == ACTION_MOVE:
        typer.echo(f"Moved {len(unused)} file(s) to {move_to}.")
    elif action == ACTION_DELETE:
        typer.echo(f"Permanently deleted {len(unused)} file(s).")
    else:
        typer.echo(f"Moved {len(unused)} file(s) to the trash.")


if __name__ == "__main__":
    app()
