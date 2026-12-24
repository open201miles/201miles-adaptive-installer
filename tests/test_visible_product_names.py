"""Guard: what people read uses the open201miles names, not the retired product names.

Migration plan, stage 2 ("visible names"): the product is mile201, the legacy BACH code is
mile200, this repository is the 201miles-adaptive-installer and the ecosystem is open201miles.
Commands, file names, module IDs, schema names, checksums and environment variables keep their
old spelling until stage 3 (the wire level). They may appear as code (inline code spans and
fenced blocks other than diagrams) or through one of the listed exceptions, never as a product
name in what a person reads.

Four places are guarded:

* prose in the README files, llms.txt, ``architecture/*.md`` and the read-me style ``docs/*.md``;
* string literals of the CLI and the tools (messages, help texts, labels; docstrings are for
  developers and stay out);
* the brand labels of ``tools/gui_metadata.py``;
* document titles in ``docs/DOCUMENT-REGISTER.json`` and the title/description of the SVG assets.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = (
    "docs/CORE.md",
    "docs/GUI-CONSUMER.md",
    "docs/K9-REMAINING-CI.md",
    "docs/K9-REMAINING-OPERATIONS-CONTRACT.md",
    "docs/README.de.md",
    "docs/README.en.md",
)
FILES = (
    "README.md",
    "README_de.md",
    "llms.txt",
    *sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "architecture").glob("*.md")),
    *DOCS,
)
CODE_FILES = (
    "ocean.py",
    *sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "ocean_resources").glob("*.py")),
    *sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "tools").glob("*.py")),
)

RETIRED = (
    re.compile(r"\bopen[- ]ocean\b", re.IGNORECASE),  # old repository and installer name
    re.compile(r"free the ocean", re.IGNORECASE),  # old slogan
    re.compile(r"\b(?:Ocean|OCEAN)s?\b|\bOzean\b"),  # old product name; lower-case `ocean` is the command
    re.compile(r"\bBACHs?\b"),  # old product name of the legacy code, now mile200
    re.compile(r"\bellmos\b", re.IGNORECASE),  # old ecosystem and organisation name
)

# Code is not prose: inline code spans and fenced blocks are skipped. Mermaid blocks render
# as diagrams, so they stay under the guard.
INLINE_CODE = re.compile(r"`[^`\n]+`")

# Each exception names an identifier that keeps its spelling until stage 3, a needed link, or a
# deliberate mention of the old name.
ALLOWED = (
    r"https://github\.com/ellmos-ai/(?:bach|rinnsal)\b",  # not moved yet; no new home to link to
    r"kontakt@lukas-geiger-ai\.de",  # published security contact
    r"\bellmos[-.](?!ai\b)[a-z0-9][a-z0-9.-]*",  # module IDs, schemas, file names (ellmos-module.v2.json)
    r"\bopen-ocean(?=[./][a-z])",  # file, schema and path names (open-ocean.skeleton.v1.json)
    r"(?:formerly|früher|ehem\.) BACH",  # the one place where the old name is named on purpose
    r"\b(?:OCEAN|BACH)-[\w.-]+\.(?:md|json)\b",  # file names of the architecture documents
    r"mile200 \(BACH\)",  # document title: the legacy name next to the new one
    r"\bBACH(?= (?:was|war) hardlocked)",  # dated statement about the state on 2026-09-30
)

# Wire-level spellings inside string literals of the code. A message may name a module ID
# (`ellmos-tests`) or an organisation path, but not use the old name as a product name.
ALLOWED_CODE = (
    r"\bellmos[-.][\w.-]+",  # module IDs, schema names, file names
    r"\bellmos-ai\b",  # organisation slug, stays as a link target
    r"\bX-BACH-Device-Token\b",  # HTTP header of the legacy runtime API
    r"\bX-Ocean-Client\b",  # HTTP header of the resource service
    r"\bBACH task \d+",  # task number in the ticket system of the legacy code
    r"mile200 \(BACH\)",  # document title: the legacy name next to the new one
    # Written into committed artifacts (architecture/bach-composition-matrix.v1.json). They change
    # with the next regeneration against a BACH checkout, not by hand.
    r"carrier for the BACH contract",
    r"state migration, BACH delegation",
    # Compared against the committed k9 contract data (architecture/session-checkpoint-capability.v1.json).
    r"No Ocean restore adapter is implemented\.",
)
RETIRED_CODE = (
    re.compile(r"\bOpen[- ]Ocean\b"),
    re.compile(r"Free the Ocean", re.IGNORECASE),
    re.compile(r"\b(?:Ocean|OCEAN)s?\b|\bOzean\b"),
    re.compile(r"\bBACHs?\b"),
    re.compile(r"\bellmos\b", re.IGNORECASE),
)

# Brand fields that are wire values (identifiers the GUI switches on), not text for people.
BRAND_WIRE_KEYS = {"schema", "theme", "entry_point", "edition", "logo_path"}


def _visible_lines(name: str) -> Iterator[tuple[int, str]]:
    in_fence = diagram = False
    for number, line in enumerate((ROOT / name).read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith("```"):
            diagram = not in_fence and line.lstrip()[3:].strip().startswith("mermaid")
            in_fence = not in_fence
            continue
        if in_fence and not diagram:
            continue
        line = INLINE_CODE.sub("", line)
        for pattern in ALLOWED:
            line = re.sub(pattern, "", line)
        yield number, line


def _string_literals(name: str) -> Iterator[tuple[int, str]]:
    tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            yield node.lineno, _without_wire_names(node.value)


def _without_wire_names(text: str) -> str:
    for pattern in ALLOWED_CODE:
        text = re.sub(pattern, "", text)
    return text


def _retired_in(text: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    return any(pattern.search(text) for pattern in patterns)


def test_guard_covers_the_documents_people_read() -> None:
    assert {"README.md", "README_de.md", "llms.txt", "docs/GUI-CONSUMER.md"} <= set(FILES)
    assert any(name.startswith("architecture/") for name in FILES)
    assert {"ocean.py", "tools/gui_metadata.py", "tools/ocean_lifecycle.py"} <= set(CODE_FILES)
    for name in (*FILES, *CODE_FILES):
        assert (ROOT / name).is_file(), name


def test_visible_prose_has_no_retired_product_names() -> None:
    hits = [
        f"{name}:{number}: {line.strip()[:90]}"
        for name in FILES
        for number, line in _visible_lines(name)
        if _retired_in(line, RETIRED)
    ]
    assert not hits, f"{len(hits)} retired product names in visible prose:\n" + "\n".join(hits)


def test_messages_and_help_texts_have_no_retired_product_names() -> None:
    hits = [
        f"{name}:{number}: {text.strip()[:90]!r}"
        for name in CODE_FILES
        for number, text in _string_literals(name)
        if _retired_in(text, RETIRED_CODE)
    ]
    assert not hits, f"{len(hits)} retired product names in messages and labels:\n" + "\n".join(hits)


def test_brand_labels_name_mile201_and_mile200() -> None:
    from tools.gui_metadata import resolve_entry_point_brand

    for entry_point in ("open-ocean", "bach"):
        brand = resolve_entry_point_brand(entry_point)
        texts = {key: value for key, value in brand.items() if isinstance(value, str) and key not in BRAND_WIRE_KEYS}
        assert texts, entry_point
        for key, value in texts.items():
            assert not _retired_in(value, RETIRED_CODE), f"{entry_point}.{key} = {value!r}"
    assert resolve_entry_point_brand("open-ocean")["label"] == "mile201"
    assert "mile200" in resolve_entry_point_brand("bach")["label"]


def test_register_titles_and_svg_titles_have_no_retired_product_names() -> None:
    register = json.loads((ROOT / "docs" / "DOCUMENT-REGISTER.json").read_text(encoding="utf-8"))
    titles = [f"{doc['document_id']}: {doc['title']}" for doc in register["documents"]]
    assert titles
    hits = [title for title in titles if _retired_in(_without_wire_names(title.split(": ", 1)[1]), RETIRED_CODE)]
    for svg in sorted((ROOT / "assets").glob("*.svg")):
        for tag in re.findall(r"<(?:title|desc)\b[^>]*>(.*?)</(?:title|desc)>", svg.read_text(encoding="utf-8"), re.S):
            if _retired_in(_without_wire_names(tag), RETIRED_CODE):
                hits.append(f"{svg.name}: {tag.strip()[:90]}")
    assert not hits, "retired product names in titles:\n" + "\n".join(hits)
