import re
from pathlib import Path
from urllib.parse import urlsplit

SKILL = Path(__file__).resolve().parents[1]
LINK = re.compile(r"\]\(([^)\s]+)\)")


def reference_files():
    return sorted((SKILL / "references").rglob("*.md"))


def test_reference_routes_are_direct_and_complete():
    paths = reference_files()
    assert paths, "No reference files found"
    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    visible = re.sub(r"<!--.*?-->", "", entry, flags=re.S)
    heading = "| Decision | Reference |"
    assert visible.count(heading) == 1
    rows = visible.split(heading, 1)[1].lstrip("\n").split("\n\n", 1)[0]
    links = [uri for uri in LINK.findall(rows) if uri.startswith("references/")]
    assert sorted(links) == sorted(path.relative_to(SKILL).as_posix() for path in paths)


def test_required_audit_topics_have_references():
    required_topics = {
        "discovery",
        "instruction-design",
        "portability",
        "progressive-disclosure",
        "regression-evals",
        "script-review",
    }
    assert required_topics <= {path.stem for path in reference_files()}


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
