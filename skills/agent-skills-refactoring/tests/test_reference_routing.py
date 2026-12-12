from pathlib import Path
import re
from urllib.parse import urlsplit

SKILL = Path(__file__).resolve().parents[1]
LINK = re.compile(r"\]\(([^)\s]+)\)")
REQUIRED_ROUTES = {
    "discovery.md",
    "instruction-design.md",
    "portability.md",
    "progressive-disclosure.md",
    "regression-evals.md",
    "script-review.md",
}


def reference_files():
    return sorted((SKILL / "references").rglob("*.md"))


def test_reference_routes_are_direct_and_complete():
    paths = reference_files()
    assert REQUIRED_ROUTES <= {path.name for path in paths}
    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    links = [uri for uri in LINK.findall(entry) if uri.startswith("references/")]
    assert sorted(links) == sorted(path.relative_to(SKILL).as_posix() for path in paths)


def test_each_reference_declares_one_purpose():
    paths = reference_files()
    assert paths, "No reference files found"
    for path in paths:
        contents = path.read_text(encoding="utf-8")
        assert re.match(r'\A---\npurpose: "[^"\n]+"\n---\n', contents), path.name


def test_reference_links_do_not_chain():
    paths = reference_files()
    assert paths, "No reference files found"
    for path in paths:
        for uri in LINK.findall(path.read_text(encoding="utf-8")):
            link = urlsplit(uri)
            if not (link.scheme or link.netloc) and link.path:
                assert not (path.parent / link.path).resolve().is_relative_to(
                    SKILL / "references"
                ), (path.name, uri)
