"""Validate and match exact source excerpts in native audit tool results."""

from pathlib import PurePosixPath
import re


# Native Read and common cat/nl/rg shell reads have different line decorations.
_SETEXT = re.compile(r"(?:=+|-+)")
_NUMBERED = re.compile(r"^\s*(?:(?P<path>[^\s:]+?)[:\-])?(?P<line>\d+)(?:\t| +|[:\-])(?P<text>.*)$")


def _lines(text):
    return tuple(line.strip() for line in text.splitlines())


def _starts(lines, excerpt):
    size = len(excerpt)
    return (index for index in range(len(lines) - size + 1) if lines[index:index + size] == excerpt)


def fixture_path(key):
    path = PurePosixPath(key)
    if path.is_absolute() or not path.parts or ".." in path.parts or path.parts[0] == ".git":
        raise ValueError(f"Unsafe fixture path: {key}")
    return path.as_posix()


def fixture_files(files):
    normalized = {}
    for key, body in files.items():
        path = fixture_path(key)
        if path in (".agents/skills", ".claude/skills") or path.startswith((".agents/skills/", ".claude/skills/")):
            raise ValueError(f"Fixture files must be outside native skill registries: {path}")
        if path in normalized:
            raise ValueError(f"Duplicate fixture path: {path}")
        normalized[path] = body
    return normalized


def prepare_sections(files, sections):
    """Resolve label -> {path, excerpt} specifications before starting native runs."""
    contents = {path: _lines(body) for path, body in fixture_files(files).items()}
    prepared = {}
    for label, rule in sections.items():
        path = fixture_path(rule["path"])
        if not label.strip() or path not in contents:
            raise ValueError(f"Section {label!r} names a missing fixture path: {path}")
        excerpt = _lines(rule["excerpt"].strip())
        if not excerpt:
            raise ValueError(f"Section {label!r} needs a substantive source line")
        locations = [(name, index) for name, lines in contents.items() for index in _starts(lines, excerpt)]
        if len(locations) != 1 or locations[0][0] != path:
            raise ValueError(f"Section {label!r} must occur once in its fixture at {path}")
        _, start = locations[0]
        lines = contents[path]
        body = [
            line for index, line in enumerate(excerpt, start)
            if line and not line.startswith(("#", "```", "~~~")) and not _SETEXT.fullmatch(line)
            and not (index + 1 < len(lines) and _SETEXT.fullmatch(lines[index + 1]))
        ]
        if not body:
            raise ValueError(f"Section {label!r} needs a substantive source line")
        prepared[label] = (path, start + 1, excerpt)
    return prepared


def _relative(path, workspace):
    source = PurePosixPath(path)
    if source.is_absolute() and workspace is not None:
        try:
            source = source.relative_to(workspace)
        except ValueError:
            return source.as_posix()
    return source.as_posix()


def _decoded(line, workspace):
    match = _NUMBERED.fullmatch(line)
    if match is None:
        return line.strip(), None, None
    path = match["path"]
    return match["text"].strip(), _relative(path, workspace) if path else None, int(match["line"])


def match_sections(sections, responses, workspace=None):
    """Credit a whole excerpt in one response from the expected Read path or shell."""
    found = set()
    for path, text in responses:
        source = _relative(path, workspace) if path else None
        lines = _lines(text)
        decoded = tuple(_decoded(line, workspace) for line in text.splitlines())
        numbered = tuple(line[0] for line in decoded)
        for label, (expected, start, excerpt) in sections.items():
            if source is not None and source != expected:
                continue
            if next(_starts(lines, excerpt), None) is not None:
                found.add(label)
                continue
            for index in _starts(numbered, excerpt):
                positions = decoded[index:index + len(excerpt)]
                if all((file is None or file == expected) and (row is None or row == start + offset)
                       for offset, (_, file, row) in enumerate(positions)):
                    found.add(label)
                    break
    return sorted(found)
