"""Maintain a local index of the installed composition without editing module sources.

Use the installer receipt as an inventory, never as permission to import providers or
open arbitrary paths. Module documentation and source language claims are separate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any

DOCUMENT = "mile201-modules.generated.md"
_PREFIX = b"<!-- mile201-workspace-docs:v1 sha256="
_RECEIPT = "ocean.install.json"
_LIMIT = 4 * 1024 * 1024


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _token(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,117}", value):
        raise ValueError("Invalid composition identifier")
    if value.endswith(".") or re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", value):
        raise ValueError("Reserved composition identifier")
    return value


def _bytes(path: Path) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > _LIMIT or path.resolve(strict=True) != path:
        raise ValueError("Expected a bounded regular file")
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError("Oversized documentation input")
    return raw


def _object(value: Any) -> dict:
    if not isinstance(value, dict):
        raise ValueError("Invalid documentation input")
    return value


def _entries(value: Any) -> list:
    if not isinstance(value, list) or len(value) > 1024:
        raise ValueError("Invalid receipt entries")
    return value


def _link(folder: Path, filename: str) -> str:
    # Only the published module convention can become a local link. An arbitrary
    # manifest entry, even an existing one, does not grant filesystem access.
    try:
        raw = _bytes(folder / filename)
        if not raw.decode("utf-8-sig").strip():
            return "—"
    except (OSError, ValueError, RuntimeError):
        return "—"
    return f"[{filename}](modules/{folder.name}/{filename}) `{digest(raw)[:12]}`"


def _docs(workspace: Path, placement: str, provider: str) -> tuple[str, str, str, bool]:
    folder = workspace / "modules" / placement
    try:
        manifest = _object(json.loads(_bytes(folder / "ellmos-module.v2.json")))
        if manifest.get("id") != provider or manifest.get("schema") != "ellmos.module.v2":
            raise ValueError("Module identity mismatch")
    except (OSError, RuntimeError, ValueError):
        return "—", "—", "—", False
    version = manifest.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9][a-zA-Z0-9.+-]{0,47}", version):
        version = "—"
    docs = manifest.get("docs")
    langs = manifest.get("languages")
    declared = bool(
        isinstance(docs, dict) and docs.get("readme") == "README.md" and docs.get("doc_de") == "README_de.md"
        and isinstance(langs, list) and "de" in langs and "en" in langs
    )
    return version, _link(folder, "README_de.md"), _link(folder, "README.md"), declared


def _template(workspace: Path, summary: dict, tx: dict) -> list[str]:
    """Accept the old three-field summary only with a complete, verified role receipt."""
    from tools.skill_role_receipt import PING, PROFILE, pingpong_revision

    composition = _object(tx.get("composition"))
    if "skill_profile" not in composition and "skill_profile" not in summary:
        # Other skills are outside this guide. A PingPong trace without its
        # profile, however, cannot establish that the template was removed.
        components = _entries(tx.get("components"))
        actions = _entries(tx.get("activate", []))
        if (composition != summary or any(_object(c).get("ref") == PING for c in components)
                or any(_object(a).get("ref") == PING or a.get("skill_name") == "pingpong" for a in actions)):
            raise ValueError("Inconsistent installation plan")
        return []
    # Early installations recorded the profile in the transaction only.
    identity = {field: composition.get(field) for field in ("id", "mode", "schema")}
    if (composition != {**identity, "skill_profile": PROFILE} or summary not in (composition, identity)
            or identity["mode"] != "system-manifest" or identity["schema"] != "ellmos.system.v1"):
        raise ValueError("Inconsistent skill profile")
    for item in _entries(tx.get("components")):
        _object(item)
    revision = pingpong_revision(tx, workspace)
    if not revision:
        raise ValueError("Missing skill proof")
    return [
        "## Rollenvorlage / Role template", "",
        f"`skill:pingpong:pingpong` · `{revision[:12]}` · "
        "[Deutsch](skills/pingpong/SKILL.md) · [English](skills/pingpong/SKILL.en.md)", "",
        "Die Vorlage erteilt keine Werkzeugrechte. / The template grants no tool access.", "",
    ]


def render(workspace: Path, receipt: bytes) -> tuple[bytes, dict]:
    install = _object(json.loads(receipt))
    if install.get("schema") != "ellmos.open-ocean-install-state.v1":
        raise ValueError("Unknown receipt format")
    plan = _object(install.get("plan"))
    tx = _object(plan.get("transaction"))
    composition = _object(plan.get("composition"))
    if tx.get("schema") != "ellmos.open-ocean-up-report.v1":
        raise ValueError("Inconsistent installation plan")
    system = _token(composition.get("id"))
    template = _template(workspace, composition, tx)
    details = {}
    for entry in _entries(tx.get("fetch")):
        ref = _object(entry).get("ref")
        if not isinstance(ref, str) or ref in details:
            raise ValueError("Invalid or duplicate fetch entry")
        details[ref] = entry
    rows = {}
    stats = {"modules": 0, "bilingual": 0, "declared": 0, "release": 0, "unconfirmed": 0}
    for component in _entries(tx.get("components")):
        if _object(component).get("kind") != "module":
            continue
        ref = component.get("ref")
        if not isinstance(ref, str) or not ref.startswith("module:"):
            raise ValueError("Invalid module reference")
        name = _token(ref[7:])
        if name.casefold() in rows:
            raise ValueError("Ambiguous module name")
        bundles = sorted({_token(x) for x in _entries(component.get("from_bundles", []))})
        entry = details.get(ref, {})
        info = _object(entry.get("detail", {}))
        action = entry.get("action")
        release = name == "ellmos-system-gui" and action in ("placed", "present-pinned-provider")
        revision = info.get("source_commit" if release else "head")
        revision = revision if isinstance(revision, str) and re.fullmatch(r"[a-f0-9]{40}", revision) else ""
        version = german = english = status = "—"
        if release and revision and re.fullmatch(r"[a-f0-9]{64}", str(info.get("archive_sha256"))):
            status = "GUI-Archiv / GUI archive"
            stats["release"] += 1
        elif action in ("fetched", "present-pinned-provider") and revision:
            placement = _token(info.get("placement_id", name))
            if placement != name:
                raise ValueError("Mismatched placement")
            provider = _token(info.get("provider_id"))
            version, german, english, declared = _docs(workspace, placement, provider)
            stats["declared"] += int(declared)
            stats["bilingual"] += int("—" not in (german, english))
            status = "DE + EN" if declared else "offen / pending"
        else:
            stats["unconfirmed"] += 1
        rows[name.casefold()] = (
            f"| `{name}` | {', '.join(bundles) or '—'} | {version} | `{revision[:12] or '—'}` "
            f"| {german} | {english} | {status} |"
        )
    if not rows:
        raise ValueError("No installed modules in receipt")
    stats["modules"] = len(rows)
    if template:
        stats["skill_templates"] = 1
    lines = [
        f"# mile201 · {system}", "",
        "Installationsbeleg und lokale Dateien. Die Kennungen zeigen den Stand im Beleg und die Prüfsummen "
        "der gelesenen Dateien. Ein Strich kennzeichnet einen fehlenden Nachweis. "
        "Die letzte Spalte prüft die Sprach- und Pfadangaben im Manifest.", "",
        "Installation receipt and local files. Identifiers show the recorded revision and the digests of the "
        "files read. A dash means evidence is missing. The last column checks language and path declarations.", "",
        "| Modul / Module | Bundle | Version | Commit | Deutsch | English | Manifest |",
        "|---|---|---|---|---|---|---|",
        *[rows[key] for key in sorted(rows)], "",
        *template,
        "Automatisch erstellt. Bitte eigene Notizen getrennt speichern. / Generated file. Keep personal notes separate.",
        "",
    ]
    content = "\n".join(lines).encode()
    return _PREFIX + digest(content).encode() + b" -->\n" + content, stats


def _read_output(target: Path) -> bytes | None:
    try:
        return _bytes(target)
    except FileNotFoundError:
        return None


def _managed(raw: bytes) -> bool:
    header, _, body = raw.partition(b"\n")
    return header == _PREFIX + digest(body).encode() + b" -->"


def refresh(workspace: Path, *, write: bool = False) -> dict:
    """Check the index or replace a managed copy while the caller owns the workspace lock."""
    root = workspace.resolve(strict=True)
    receipt = _bytes(root / _RECEIPT)
    data, result = render(root, receipt)
    target = root / DOCUMENT
    result.update(path=DOCUMENT, sha256=digest(data), receipt_sha256=digest(receipt))
    try:
        before = _read_output(target)
    except (OSError, RuntimeError, ValueError):
        return dict(result, state="conflict")
    if before == data:
        return dict(result, state="current")
    if before is not None:
        if not _managed(before):
            return dict(result, state="conflict")
        result["previous_sha256"] = digest(before)
    if not write:
        return dict(result, state="missing" if before is None else "outdated")
    with tempfile.NamedTemporaryFile(dir=root, prefix=".mile201-doc-", delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if _read_output(target) != before or _bytes(root / _RECEIPT) != receipt or render(root, receipt)[0] != data:
            return dict(result, state="conflict")
        if before is None:
            try:
                os.link(temp, target)
            except FileExistsError:
                return dict(result, state="conflict")
        else:
            os.replace(temp, target)
        if _bytes(target) != data:
            raise OSError("Documentation verification failed")
    finally:
        temp.unlink(missing_ok=True)
    return dict(result, state="created" if before is None else "updated")


def main(argv: list[str] | None = None) -> int:
    from tools.ocean_lifecycle import LifecycleError, _checked_start_lock

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--write", action="store_true", help="Refresh the generated module index")
    args = parser.parse_args(argv)
    try:
        if not args.workspace.is_dir():
            raise ValueError("Missing workspace")
        if args.write:
            with _checked_start_lock(args.workspace):
                result = refresh(args.workspace, write=True)
        else:
            result = refresh(args.workspace)
    except (OSError, ValueError, RuntimeError, LifecycleError):
        result = {"state": "unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["state"] in {"created", "updated", "current"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
