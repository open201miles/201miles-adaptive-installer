"""Guard: visible prose uses the open201miles names, not the retired product names.

Migration plan, stage 2 ("visible names"): the product is mile201, the legacy BACH code is
mile200, this repository is the 201miles-adaptive-installer and the ecosystem is open201miles.
Commands, file names, module IDs, schema names, checksums and environment variables keep their
old spelling until stage 3. They may appear as code (inline code spans and fenced blocks other
than diagrams) or through one of the listed exceptions, never as a product name in prose.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = (
    "README.md",
    "README_de.md",
    "llms.txt",
    *sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "architecture").glob("*.md")),
)

RETIRED = (
    re.compile(r"\bopen[- ]ocean\b", re.IGNORECASE),  # old repository and installer name
    re.compile(r"free the ocean", re.IGNORECASE),  # old slogan
    re.compile(r"\bOcean\b|\bOzean\b"),  # old product name; lower-case `ocean` is the command
    re.compile(r"\bellmos\b", re.IGNORECASE),  # old ecosystem and organisation name
)

# Code is not prose: inline code spans and fenced blocks are skipped. Mermaid blocks render
# as diagrams, so they stay under the guard.
INLINE_CODE = re.compile(r"`[^`\n]+`")

# Each exception names an identifier that keeps its spelling until stage 3, or a needed link.
ALLOWED = (
    r"https://github\.com/ellmos-ai/(?:bach|rinnsal)\b",  # not moved yet; no new home to link to
    r"security@ellmos\.ai",  # published security contact
    r"\bellmos[-.](?!ai\b)[a-z0-9][a-z0-9.-]*",  # module IDs, schemas, file names (ellmos-module.v2.json)
    r"\bopen-ocean(?=[./][a-z])",  # file, schema and path names (open-ocean.skeleton.v1.json)
)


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


def test_guard_covers_the_documents_people_read() -> None:
    assert {"README.md", "README_de.md", "llms.txt"} <= set(FILES)
    assert any(name.startswith("architecture/") for name in FILES)


def test_visible_prose_has_no_retired_product_names() -> None:
    hits = [
        f"{name}:{number}: {line.strip()[:90]}"
        for name in FILES
        for number, line in _visible_lines(name)
        if any(pattern.search(line) for pattern in RETIRED)
    ]
    assert not hits, f"{len(hits)} retired product names in visible prose:\n" + "\n".join(hits)
