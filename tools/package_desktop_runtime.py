"""Prepare the fixed resource path consumed by the Ocean desktop bundle."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from tools.desktop_backend import (
    INPUT_FILES,
    RESOURCE_SCHEMA,
    DesktopRuntimeError,
    _git,
    _package_child,
    _package_path,
    _sha256,
)
from tools.ocean_lifecycle import _read_json, _write_json_atomic
from tools import desktop_artifacts

PRIVATE_PIN_ALLOWLIST_SCHEMA = "ellmos.ocean-private-pin-allowlist.v1"
DEFAULT_MAIN_REF = "origin/main"
_COMMIT_RE = re.compile(r"[a-f0-9]{40}")
_GOVERNED_COMPONENTS = ("ocean", "bach", "gui")
_REMOTE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_REF_SEGMENT_RE = re.compile(r"[A-Za-z0-9._-]+")
_GITHUB_SLUG_RE = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
# Deliberately narrow transports: no passwords, query strings, escapes or file paths.
_REPO_URL_RE = re.compile(
    r"(?:(?:https://|ssh://git@)(?P<host>[A-Za-z0-9.-]+)(?::(?P<port>[0-9]{1,5}))?/"
    r"|git@(?P<scp>[A-Za-z0-9.-]+):)(?P<path>[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+)/?"
)
EXPECTED_ORIGIN_REPOS: dict[str, frozenset[str]] = {
    "ocean": frozenset(
        {
            "open201miles/201miles-adaptive-installer",
            "ellmos-ai/open-ocean",
        }
    ),
    "bach": frozenset(
        {
            "ellmos-ai/bach",
        }
    ),
    "gui": frozenset(
        {
            "open201miles/201miles-universal-gui",
            "ellmos-ai/ellmos-system-gui",
        }
    ),
}
_ALLOWLIST_TOP_KEYS = frozenset({"schema", "pins"})
_ALLOWLIST_ENTRY_REQUIRED_KEYS = frozenset({"component", "commit", "provenance"})
_ALLOWLIST_ENTRY_OPTIONAL_KEYS = frozenset({"approved_by", "note", "repository", "ticket"})
_ALLOWLIST_ENTRY_ALLOWED_KEYS = _ALLOWLIST_ENTRY_REQUIRED_KEYS | _ALLOWLIST_ENTRY_OPTIONAL_KEYS


def _run_git_probe(git: Path, repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run a read-only git probe returning exit code and output without masking exit 1."""
    return subprocess.run(
        [str(git), "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
        timeout=35,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _parse_remote_tracking_ref(main_ref: str) -> tuple[str, str]:
    """Validate main_ref as a remote-tracking ref and return (main_ref, remote_name)."""
    if (
        not isinstance(main_ref, str)
        or not main_ref
        or main_ref != main_ref.strip()
        or main_ref.startswith("-")
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in main_ref)
        or "\\" in main_ref
        or ".." in main_ref
        or "//" in main_ref
        or "@{" in main_ref
        or main_ref.endswith("/")
        or main_ref.endswith(".lock")
    ):
        raise DesktopRuntimeError("Die angegebene Main-Referenz für das Paketbau-Gate ist ungültig.")

    if main_ref.startswith("refs/"):
        if not main_ref.startswith("refs/remotes/"):
            raise DesktopRuntimeError(
                "Die angegebene Main-Referenz für das Paketbau-Gate muss eine Remote-Tracking-Referenz "
                "(z. B. 'origin/main' oder 'refs/remotes/origin/main') sein."
            )
        tail = main_ref[len("refs/remotes/") :]
    else:
        tail = main_ref

    parts = tail.split("/")
    if len(parts) < 2:
        raise DesktopRuntimeError(
            "Die angegebene Main-Referenz für das Paketbau-Gate muss eine Remote-Tracking-Referenz "
            "(z. B. 'origin/main' oder 'refs/remotes/origin/main') sein."
        )
    remote_name = parts[0]
    if not _REMOTE_NAME_RE.fullmatch(remote_name) or remote_name == "refs" or remote_name.endswith(".lock"):
        raise DesktopRuntimeError("Die angegebene Main-Referenz für das Paketbau-Gate nennt kein gültiges Remote.")
    for segment in parts[1:]:
        if (
            not segment
            or segment.startswith(".")
            or segment.endswith(".lock")
            or not _REF_SEGMENT_RE.fullmatch(segment)
        ):
            raise DesktopRuntimeError("Die angegebene Main-Referenz für das Paketbau-Gate ist ungültig.")
    if parts[-1].endswith(".") or parts[-1].casefold() == "head":
        raise DesktopRuntimeError("Die angegebene Main-Referenz für das Paketbau-Gate darf nicht auf HEAD verweisen.")
    return main_ref, remote_name


def _validate_main_ref(main_ref: str) -> str:
    """Validate that main_ref is a safe remote-tracking Git reference."""
    validated_ref, _ = _parse_remote_tracking_ref(main_ref)
    return validated_ref


def _repository_identity(value: str, *, allow_slug: bool = False) -> tuple[str, str] | None:
    if allow_slug and _GITHUB_SLUG_RE.fullmatch(value):
        value = "https://github.com/" + value
    match = _REPO_URL_RE.fullmatch(value)
    if not match:
        return None
    host = (match["host"] or match["scp"]).lower()
    port = match["port"]
    path = match["path"]
    if (any(not label or label.startswith("-") or label.endswith("-") for label in host.split("."))
            or any(not part or part in {".", "..", ".git"} for part in path.split("/"))
            or (port and not 0 < int(port) <= 65535)):
        return None
    if host in {"github.com", "ssh.github.com"}:
        path = path.removesuffix(".git")
        allowed_port = "443" if value.startswith("https://") or host == "ssh.github.com" else "22"
        if (port not in (None, allowed_port) or not _GITHUB_SLUG_RE.fullmatch(path)
                or ".." in path or (host == "ssh.github.com" and value.startswith("https://"))):
            return None
        return "github.com", path.lower()
    # Private hosts can distinguish case, transport, ports and relative SCP paths.
    return value[:match.start("path")], path


def _read_remote_url(git: Path, repo: Path, remote_name: str, *, component: str, ref: str) -> str:
    error = f"Paketbau-Gate ({component}): Remote-URL für '{remote_name}'"
    remotes = _run_git_probe(git, repo, "remote")
    if remotes.returncode or any(
        name.startswith(remote_name + "/") and ref.startswith(name + "/")
        for name in remotes.stdout.splitlines()
    ):
        raise DesktopRuntimeError(f"{error} ist nicht eindeutig zugeordnet.")
    local = _run_git_probe(git, repo, "config", "--local", "--null", "--get-all", f"remote.{remote_name}.url")
    if local.returncode or not local.stdout.endswith("\0"):
        raise DesktopRuntimeError(f"{error} fehlt im Git-Repository.")
    raw = local.stdout[:-1].split("\0")
    effective = _run_git_probe(git, repo, "remote", "get-url", "--all", remote_name)
    urls = effective.stdout.removesuffix("\n").split("\n")
    identity = _repository_identity(raw[0])
    if (effective.returncode or identity is None or len(raw) != len(urls)
            or any(_repository_identity(url) != identity for url in raw + urls)):
        raise DesktopRuntimeError(f"{error} ist ungültig oder widersprüchlich.")
    return raw[0]


def _verify_remote_url(
    *,
    component: str,
    remote_name: str,
    remote_url: str | None,
    expected_repository: str | None = None,
) -> None:
    """Fail closed if remote_url is missing or does not match the expected canonical repository."""
    if not remote_url:
        raise DesktopRuntimeError(
            f"Paketbau-Gate ({component}): Remote-URL für '{remote_name}' fehlt im Git-Repository. "
            f"Gib --{component}-reference-repo mit öffentlichem Remote an."
        )
    actual = _repository_identity(remote_url)
    if expected_repository is not None:
        if actual is not None and actual == _repository_identity(expected_repository, allow_slug=True):
            return
        raise DesktopRuntimeError(
            f"Paketbau-Gate ({component}): Remote-URL für '{remote_name}' stimmt nicht mit dem Allowlist-Repository überein."
        )
    if not actual or actual[0] != "github.com" or actual[1] not in EXPECTED_ORIGIN_REPOS[component]:
        raise DesktopRuntimeError(
            f"Paketbau-Gate ({component}): Remote-URL für '{remote_name}' entspricht keinem erwarteten Repository."
        )


def _validate_reference_repo(repo_path: Path, component: str) -> Path:
    """Resolve a reference repository and fail closed if .git is missing or redirected."""
    candidate = Path(repo_path)
    if candidate.is_symlink():
        raise DesktopRuntimeError(f"Das Referenz-Repository für '{component}' darf nicht umgeleitet sein.")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise DesktopRuntimeError(
            f"Das Referenz-Repository für '{component}' existiert nicht: {repo_path}."
        ) from exc
    git_entry = resolved / ".git"
    if not resolved.is_dir() or git_entry.is_symlink() or not (git_entry.is_dir() or git_entry.is_file()):
        raise DesktopRuntimeError(
            f"Das Referenz-Repository für '{component}' ist kein gültiges Git-Repository: {resolved}."
        )
    return resolved


def _load_private_pin_allowlist(allowlist_path: Path | None) -> dict[tuple[str, str], dict[str, str]]:
    """Load and validate an explicit private-pin allowlist JSON document."""
    if allowlist_path is None:
        return {}
    candidate = Path(allowlist_path)
    if candidate.is_symlink():
        raise DesktopRuntimeError("Die private Pin-Allowlist darf nicht umgeleitet sein.")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise DesktopRuntimeError(f"Die private Pin-Allowlist wurde nicht gefunden: {allowlist_path}.") from exc
    if not resolved.is_file():
        raise DesktopRuntimeError(f"Die private Pin-Allowlist ist keine reguläre Datei: {resolved}.")
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DesktopRuntimeError(f"Die private Pin-Allowlist konnte nicht gelesen werden: {exc}.") from exc
    if not isinstance(payload, dict):
        raise DesktopRuntimeError("Die private Pin-Allowlist muss ein JSON-Objekt sein.")
    unknown_top = set(payload) - _ALLOWLIST_TOP_KEYS
    if payload.get("schema") != PRIVATE_PIN_ALLOWLIST_SCHEMA or unknown_top or "pins" not in payload:
        raise DesktopRuntimeError("Die private Pin-Allowlist besitzt kein gültiges Schema.")
    pins = payload["pins"]
    if not isinstance(pins, list):
        raise DesktopRuntimeError("Das Feld 'pins' der privaten Pin-Allowlist muss eine Liste sein.")

    allowlist: dict[tuple[str, str], dict[str, str]] = {}
    for index, raw_entry in enumerate(pins):
        if not isinstance(raw_entry, dict):
            raise DesktopRuntimeError(f"Allowlist-Eintrag #{index} muss ein JSON-Objekt sein.")
        unknown_keys = set(raw_entry) - _ALLOWLIST_ENTRY_ALLOWED_KEYS
        missing_keys = _ALLOWLIST_ENTRY_REQUIRED_KEYS - set(raw_entry)
        if unknown_keys or missing_keys:
            raise DesktopRuntimeError(f"Allowlist-Eintrag #{index} enthält fehlende oder unbekannte Felder.")
        component = raw_entry["component"]
        commit = raw_entry["commit"]
        if not isinstance(component, str) or component not in _GOVERNED_COMPONENTS:
            raise DesktopRuntimeError(f"Allowlist-Eintrag #{index} nennt eine unbekannte Komponente: {component!r}.")
        if not isinstance(commit, str) or not _COMMIT_RE.fullmatch(commit):
            raise DesktopRuntimeError(f"Allowlist-Eintrag #{index} enthält keinen gültigen 40-Zeichen-Commit-SHA.")
        metadata: dict[str, str] = {}
        for field in ("provenance", *sorted(_ALLOWLIST_ENTRY_OPTIONAL_KEYS)):
            if field not in raw_entry:
                continue
            value = raw_entry[field]
            if not isinstance(value, str) or not value.strip():
                raise DesktopRuntimeError(f"Allowlist-Eintrag #{index} Feld '{field}' muss ein nicht-leerer Text sein.")
            metadata[field] = value.strip()
        key = (component, commit)
        if key in allowlist:
            raise DesktopRuntimeError(f"Doppelter Allowlist-Eintrag für {component}@{commit}.")
        allowlist[key] = metadata
    return allowlist


def _find_packaged_gui_repo(resources: Path, composition: Path) -> Path | None:
    """Return a packaged GUI Git repository if bundled alongside resources, else None."""
    for parent, name in ((composition, "gui"), (resources, "gui")):
        candidate = parent / name
        if not candidate.exists() and not candidate.is_symlink():
            continue
        resolved = _package_path(parent, name)
        if (resolved / ".git").exists() or (resolved / ".git").is_symlink():
            return _validate_reference_repo(resolved, "gui")
    return None


def _allowlist_provenance(
    *,
    commit: str,
    main_ref: str,
    allowlist_entry: dict[str, str],
    repo_origin: str | None = None,
    main_commit: str | None = None,
    main_ref_present: bool | None = None,
    remote_name: str | None = None,
    remote_url: str | None = None,
) -> dict[str, Any]:
    """Build a structured provenance record for an explicitly allowlisted private pin."""
    record: dict[str, Any] = {
        "commit": commit,
        "status": "private_pin_allowlist",
        "main_ref": main_ref,
    }
    if main_commit is not None:
        record["main_commit"] = main_commit
    if main_ref_present is not None:
        record["main_ref_present"] = main_ref_present
    if repo_origin is not None:
        record["reference_repo"] = repo_origin
    if remote_name is not None:
        record["remote_name"] = remote_name
    if remote_url is not None:
        record["remote_url"] = remote_url
    record.update(allowlist_entry)
    return record


def _verify_source_ancestry(
    *,
    git: Path,
    component: str,
    commit: str,
    check_repo: Path | None,
    uses_external_reference: bool,
    main_ref: str,
    remote_name: str,
    allowlist: dict[tuple[str, str], dict[str, str]],
) -> dict[str, Any]:
    """Require remote URL match and commit ancestry in main_ref, failing closed unless allowlisted."""
    allowlist_entry = allowlist.get((component, commit))
    repo_origin = "external_reference" if uses_external_reference else "packaged"

    if check_repo is None:
        if allowlist_entry is not None and "repository" in allowlist_entry:
            raise DesktopRuntimeError(f"Für das Allowlist-Repository ist --{component}-reference-repo erforderlich.")
        if allowlist_entry is not None:
            return _allowlist_provenance(
                commit=commit,
                main_ref=main_ref,
                allowlist_entry=allowlist_entry,
                remote_name=remote_name,
            )
        raise DesktopRuntimeError(
            f"Paketbau-Gate ({component}): Für Commit {commit} fehlt ein Git-Repository "
            f"zur Prüfung gegen '{main_ref}'. Gib --{component}-reference-repo an "
            "oder verwende einen expliziten Eintrag in der privaten Pin-Allowlist."
        )

    tail = main_ref.removeprefix("refs/remotes/")
    # Exact lookup only. Preserve the caller's spelling in provenance and diagnostics.
    target = f"refs/remotes/{tail}"
    # A filesystem lookup can accept a case alias on Windows. Enumerate the
    # actual spellings and bind the object ID and symbolic status to one row.
    refs = _run_git_probe(git, check_repo, "for-each-ref", "--format=%(refname)%09%(objectname)%09%(symref)",
                          "refs/remotes/")
    if refs.returncode or refs.stderr:
        raise DesktopRuntimeError(f"Paketbau-Gate ({component}): Referenzliste nicht eindeutig lesbar.")
    rows = [line.split("\t") for line in refs.stdout.splitlines()]
    matches = [row for row in rows if row[0] == target]
    if not matches and any(row[0].casefold() == target.casefold() for row in rows):
        raise DesktopRuntimeError(f"Paketbau-Gate ({component}): Referenz hat abweichende Schreibweise.")
    missing_ref = not matches
    if missing_ref:
        # for-each-ref omits dangling symbolic refs.
        symbolic = _run_git_probe(git, check_repo, "symbolic-ref", "--no-recurse", "-q", target)
        if symbolic.returncode != 1:
            raise DesktopRuntimeError(f"Paketbau-Gate ({component}): Keine direkte Referenz.")
        main_commit = ""
    else:
        if (len(matches) != 1 or len(matches[0]) != 3 or matches[0][2]
                or not _COMMIT_RE.fullmatch(matches[0][1])):
            raise DesktopRuntimeError(f"Paketbau-Gate ({component}): Keine direkte Referenz.")
        main_commit = matches[0][1]
    if missing_ref and allowlist_entry is None:
        raise DesktopRuntimeError(
            f"Paketbau-Gate ({component}): Referenz '{main_ref}' fehlt im Git-Repository ({commit}); "
            f"gib --{component}-reference-repo an oder verwende einen expliziten Eintrag in der privaten Pin-Allowlist."
        )

    remote_url = _read_remote_url(git, check_repo, remote_name, component=component, ref=tail)
    if missing_ref and allowlist_entry is not None:
        if "repository" in allowlist_entry:
            _verify_remote_url(
                component=component,
                remote_name=remote_name,
                remote_url=remote_url,
                expected_repository=allowlist_entry["repository"],
            )
        return _allowlist_provenance(
            commit=commit,
            main_ref=main_ref,
            allowlist_entry=allowlist_entry,
            repo_origin=repo_origin,
            main_ref_present=False,
            remote_name=remote_name,
            remote_url=remote_url,
        )

    if allowlist_entry is None:
        _verify_remote_url(
            component=component,
            remote_name=remote_name,
            remote_url=remote_url,
        )
    elif "repository" in allowlist_entry:
        _verify_remote_url(
            component=component,
            remote_name=remote_name,
            remote_url=remote_url,
            expected_repository=allowlist_entry["repository"],
        )

    commit_probe = _run_git_probe(git, check_repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    if commit_probe.returncode != 0 or commit_probe.stdout.strip() != commit:
        if allowlist_entry is not None:
            return _allowlist_provenance(
                commit=commit,
                main_ref=main_ref,
                allowlist_entry=allowlist_entry,
                repo_origin=repo_origin,
                main_commit=main_commit,
                remote_name=remote_name,
                remote_url=remote_url,
            )
        raise DesktopRuntimeError(
            f"Paketbau-Gate ({component}): Commit {commit} ist im Referenz-Repository ({main_ref}) nicht vorhanden."
        )

    ancestry_probe = _run_git_probe(git, check_repo, "merge-base", "--is-ancestor", commit, main_commit)
    # Local ancestry cannot attest a public origin when the allowlist
    # supplied (or waived) the remote identity check.
    if ancestry_probe.returncode == 0 and allowlist_entry is None:
        return {
            "commit": commit,
            "status": "origin_main_ancestor",
            "main_ref": main_ref,
            "main_commit": main_commit,
            "reference_repo": repo_origin,
            "remote_name": remote_name,
            "remote_url": remote_url,
        }
    if ancestry_probe.returncode in (0, 1):
        if allowlist_entry is not None:
            return _allowlist_provenance(
                commit=commit,
                main_ref=main_ref,
                allowlist_entry=allowlist_entry,
                repo_origin=repo_origin,
                main_commit=main_commit,
                remote_name=remote_name,
                remote_url=remote_url,
            )
        raise DesktopRuntimeError(
            f"Paketbau-Gate ({component}): Commit {commit} ist kein Vorfahre von '{main_ref}' ({main_commit}); "
            "ungemergte Branch-Stände sind ohne explizite private Pin-Allowlist gesperrt."
        )
    raise DesktopRuntimeError(
        f"Paketbau-Gate ({component}): Git-Prüfung gegen '{main_ref}' fehlgeschlagen "
        f"(Exitcode {ancestry_probe.returncode}): {ancestry_probe.stderr.strip()}"
    )


def _keep_git_repository_after_packaging(git: Path, repo: Path, commit: str) -> None:
    # NSIS copies resource files and creates their parent directories. A
    # detached, shallow source can have an empty refs/ tree, which Git still
    # requires to recognize the repository after that copy.
    git_dir = repo / ".git"
    if not git_dir.is_dir() or git_dir.resolve(strict=True) != git_dir:
        raise DesktopRuntimeError(f"Die Paketquelle {repo.name} benötigt ein eigenes Git-Verzeichnis.")
    objects = git_dir / "objects"
    if (
        (objects / "info" / "alternates").exists()
        or (objects / "info" / "http-alternates").exists()
        or any((objects / "pack").glob("*.promisor"))
    ):
        raise DesktopRuntimeError(
            f"Die Paketquelle {repo.name} benötigt einen vollständigen, unabhängigen Git-Objektspeicher."
        )
    ref = "refs/ocean-desktop/package"
    if (git_dir / ref).resolve(strict=False) != git_dir / ref:
        raise DesktopRuntimeError(f"Die Git-Referenz der Paketquelle {repo.name} ist umgeleitet.")
    _git(git, repo, "update-ref", ref, commit)
    if not (git_dir / ref).is_file():
        raise DesktopRuntimeError(f"Die Paketquelle {repo.name} benötigt eine Git-Referenz als Datei.")


def prepare_resources(
    resources: Path,
    *,
    main_ref: str = DEFAULT_MAIN_REF,
    private_pin_allowlist: Path | None = None,
    bach_reference_repo: Path | None = None,
    ocean_reference_repo: Path | None = None,
    gui_reference_repo: Path | None = None,
) -> dict[str, Any]:
    validated_main_ref, remote_name = _parse_remote_tracking_ref(main_ref)
    allowlist = _load_private_pin_allowlist(private_pin_allowlist)
    explicit_refs = {
        "ocean": ocean_reference_repo,
        "bach": bach_reference_repo,
        "gui": gui_reference_repo,
    }
    resolved_ref_repos = {
        component: _validate_reference_repo(ref_path, component) if ref_path is not None else None
        for component, ref_path in explicit_refs.items()
    }

    resources = resources.resolve(strict=True)
    git = _package_path(resources, "git/cmd/git.exe")
    _package_path(resources, "python/python.exe")
    ocean_source = _package_path(resources, "ocean")
    composition = _package_path(resources, "composition")
    recipe = _package_path(composition, "recipe")
    bach = _package_path(composition, "bach")
    mirrors_dir = _package_path(composition, "module-mirrors")

    catalog = _read_json(composition / "modules.template.json")
    bindings = _read_json(composition / "bindings.template.json")
    modules = catalog["modules"]
    rows = {item["id"]: item for item in modules}
    if len(rows) != len(modules):
        raise DesktopRuntimeError("Der Paketkatalog enthält doppelte Modulkennungen.")
    source = _package_path(ocean_source, "tools/desktop_backend.py")
    output = resources / "desktop_backend.py"
    index_path = composition / "desktop-runtime.json"
    if any(path.resolve(strict=False) != path for path in (output, index_path)):
        raise DesktopRuntimeError("Die Ausgabe des mile201-Pakets darf nicht umgeleitet sein.")

    input_hashes = {name: _sha256(_package_path(composition, name)) for name in INPUT_FILES}
    kit = _read_json(_package_path(bach, "system/gui/kit_manifest.json"))
    gui_commit = kit["pinned_source_commit"]
    if not _COMMIT_RE.fullmatch(gui_commit) or input_hashes["gui.zip"] != kit["release_archive_sha256"]:
        raise DesktopRuntimeError("Das gemeinsame GUI-Archiv stimmt nicht mit dem mile200-Pin überein.")

    bach_commit = _git(git, bach, "rev-parse", "HEAD")
    if bach_commit != rows["bach"]["commit_sha"] or bach_commit != bindings["bindings"]["module:bach"]["commit"]:
        raise DesktopRuntimeError("Die mile200-Quelle stimmt nicht mit Katalog und Bindung überein.")
    ocean_commit = _git(git, ocean_source, "rev-parse", "HEAD")
    recipe_commit = _git(git, recipe, "rev-parse", "HEAD")
    packaged_repos = [(ocean_source, ocean_commit), (recipe, recipe_commit), (bach, bach_commit)]
    mirrors = {}
    for entry in sorted(mirrors_dir.iterdir()):
        if not entry.is_dir():
            continue
        mirror = _package_path(mirrors_dir, entry.name)
        commit = _git(git, mirror, "rev-parse", "HEAD")
        if commit != rows[entry.name]["commit_sha"]:
            raise DesktopRuntimeError(f"Die Paketquelle stimmt nicht mit dem Modulkatalog überein: {entry.name}.")
        mirrors[entry.name] = commit
        packaged_repos.append((mirror, commit))
    if not mirrors:
        raise DesktopRuntimeError("Das mile201-Paket enthält keine lokalen Modulquellen.")

    source_targets = (
        ("ocean", ocean_commit, resolved_ref_repos["ocean"], ocean_source),
        ("bach", bach_commit, resolved_ref_repos["bach"], bach),
        ("gui", gui_commit, resolved_ref_repos["gui"], _find_packaged_gui_repo(resources, composition)),
    )
    source_provenance = {
        component: _verify_source_ancestry(
            git=git,
            component=component,
            commit=commit,
            check_repo=explicit_repo if explicit_repo is not None else packaged_repo,
            uses_external_reference=explicit_repo is not None,
            main_ref=validated_main_ref,
            remote_name=remote_name,
            allowlist=allowlist,
        )
        for component, commit, explicit_repo, packaged_repo in source_targets
    }

    for repo, commit in packaged_repos:
        _keep_git_repository_after_packaging(git, repo, commit)

    index = {
        "schema": RESOURCE_SCHEMA,
        "ocean_commit": ocean_commit,
        "bach_commit": bach_commit,
        "recipe_commit": recipe_commit,
        "gui_source_commit": gui_commit,
        "public_module_pins": mirrors,
        "input_sha256": input_hashes,
        "source_provenance": source_provenance,
    }
    shutil.copyfile(source, output)
    _write_json_atomic(index_path, index)
    return index


def prepare_public_resources(resources: Path, *, index_sha256: str) -> dict:
    resources = resources.absolute()
    if not _package_child(resources, "python/python.exe").is_file():
        raise DesktopRuntimeError("Der öffentliche mile201-Desktop benötigt eine mitgelieferte Python-Datei.")
    artifacts = desktop_artifacts.verify(
        _package_child(resources, desktop_artifacts.INDEX),
        _package_child(resources, desktop_artifacts.HOST_ARCHIVE),
        _package_child(resources, desktop_artifacts.GUI_ARCHIVE),
        _package_child(resources, desktop_artifacts.ROLE_LIBRARY),
        index_sha256=index_sha256,
    )
    output = resources / "desktop_backend.py"
    if output.exists() or output.is_symlink():
        raise DesktopRuntimeError("Die Ausgabe des öffentlichen Desktoppakets muss neu angelegt werden.")
    source = Path(__file__).with_name("desktop_backend.py").read_bytes()
    with output.open("xb") as stream:
        stream.write(source)
    return {"schema": desktop_artifacts.INDEX_SCHEMA, "index_sha256": artifacts.index_sha256,
            "host_commit": artifacts.host_commit, "gui_source_commit": artifacts.gui.source_commit}


def main() -> int:
    parser = argparse.ArgumentParser(description="Bereitet die mitgelieferte mile201-Desktop-Laufzeit vor.")
    parser.add_argument("--resources", required=True, type=Path)
    parser.add_argument(
        "--main-ref",
        default=DEFAULT_MAIN_REF,
        help="Git-Referenz, gegen die Commit-Vorfahren geprüft werden (Standard: origin/main).",
    )
    parser.add_argument(
        "--private-pin-allowlist",
        type=Path,
        default=None,
        help="Optionale JSON-Allowlist für ausdrücklich dokumentierte private Pins.",
    )
    parser.add_argument(
        "--bach-reference-repo",
        type=Path,
        default=None,
        help="Optionales mile200-Referenz-Repository, falls origin im Staging-Klon entfernt wurde.",
    )
    parser.add_argument(
        "--ocean-reference-repo",
        type=Path,
        default=None,
        help="Optionales mile201-Referenz-Repository, falls origin im Staging-Klon entfernt wurde.",
    )
    parser.add_argument(
        "--gui-reference-repo",
        type=Path,
        default=None,
        help="GUI-Referenzklon für ZIP-Pakete ohne gebündeltes GUI-Git-Repository oder privaten GUI-Pin.",
    )
    parser.add_argument("--public-runtime-sha256", help="Externer SHA-256-Pin für den öffentlichen Desktop-Index")
    parser.add_argument("--msix-shell-root", type=Path, help="Quellordner mit AppxManifest, Shell-EXE und Assets")
    parser.add_argument("--msix-inventory", type=Path, help="Dateiinventar des unsignierten MSIX")
    parser.add_argument("--msix-inventory-sha256", help="Externer SHA-256-Pin für das MSIX-Dateiinventar")
    parser.add_argument("--makeappx", type=Path, help="Absoluter Pfad zu MakeAppx.exe aus dem Windows SDK")
    parser.add_argument("--msix-output", type=Path, help="Neue absolute .msix-Ausgabedatei")
    args = parser.parse_args()
    msix_options = (args.msix_shell_root, args.msix_inventory, args.msix_inventory_sha256,
                    args.makeappx, args.msix_output)
    try:
        if any(value is not None for value in msix_options):
            if not all(msix_options) or args.public_runtime_sha256 is None:
                parser.error("Der MSIX-Bau benötigt alle MSIX-Optionen und --public-runtime-sha256.")
            from tools.desktop_msix import assemble_public_msix

            print(json.dumps(assemble_public_msix(
                resources=args.resources, public_index_sha256=args.public_runtime_sha256,
                shell_root=args.msix_shell_root, inventory=args.msix_inventory,
                inventory_sha256=args.msix_inventory_sha256, makeappx=args.makeappx, output=args.msix_output,
            )))
            return 0
        if args.public_runtime_sha256 is not None:
            print(json.dumps(prepare_public_resources(args.resources, index_sha256=args.public_runtime_sha256)))
            return 0
        index = prepare_resources(
            args.resources,
            main_ref=args.main_ref,
            private_pin_allowlist=args.private_pin_allowlist,
            bach_reference_repo=args.bach_reference_repo,
            ocean_reference_repo=args.ocean_reference_repo,
            gui_reference_repo=args.gui_reference_repo,
        )
    except (RuntimeError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"mile201-Desktop-Paket: {error}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "schema": index["schema"],
                "ocean": index["ocean_commit"],
                "modules": len(index["public_module_pins"]),
                "source_provenance": index["source_provenance"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
