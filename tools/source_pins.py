"""Fail-closed provenance gate for OCEAN's recipe, Skills Registry and module catalog.

The transaction resolver accepts ordinary paths because it is also useful for
small synthetic tests.  The product lifecycle passes the shipped source-pin
contract through this module before Resolve, and therefore before any Fetch,
Place, or Activate action.  Verification is deliberately local and portable:
no network call and no sibling-repository Python import is required.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

try:  # Script execution adds tools/ directly; package imports use tools.*.
    from bach_catalog_handoff import CatalogHandoffError, parse_catalog
    from resolve_bundles import canonical_hash
except ModuleNotFoundError:  # pragma: no cover - exercised by the package path
    from tools.bach_catalog_handoff import CatalogHandoffError, parse_catalog
    from tools.resolve_bundles import canonical_hash


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_PINS = REPO_ROOT / "architecture" / "ocean-full-dev.source-pins.v1.json"
MARKER_SOURCE_PINS = REPO_ROOT / "architecture" / "marker.source-pins.v1.json"
_LEGACY_SKILLS_URI_PREFIX = "repo://ellmos-ai/skills@"
_SKILLS_URI_PREFIX = "repo://open201miles/skills@"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_PINNED_REPO_URI_RE = re.compile(
    r"^repo://[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}/[^\\]+$"
)
_DEFAULT_REPOSITORY_PORTS = {"https": 443, "http": 80, "ssh": 22, "git": 9418}
_SCP_REPOSITORY_RE = re.compile(r"((?:[^@/:]+@)?(?:\[[^\]]+\]|[^@/:]+)):(.+)")
_PUBLIC_RECIPE_KEY = ("github.com", "open201miles", "201miles-bundles")


def _canonical_skills_registry_uri(uri: str) -> str:
    if uri.startswith(_LEGACY_SKILLS_URI_PREFIX):
        return _SKILLS_URI_PREFIX + uri.removeprefix(_LEGACY_SKILLS_URI_PREFIX)
    return uri


class SourcePinError(RuntimeError):
    """A pinned source is malformed, ambiguous, or different from live input."""


# Keep the verifier body concise without coupling this module to either of the
# two supported import modes of resolve_bundles.py.
ResolveError = SourcePinError


@dataclass(frozen=True)
class SourcePinVerification:
    """Portable receipt plus the exact Registry object whose bytes were verified."""

    receipt: dict[str, Any]
    skills_registry: dict[str, Any]
    separate_marker_overlay: bool = False

    def module_binding_hash(self, root: Path, path: Path) -> str:
        """Bind marker's module overlay to its recipe commit, separately from the Skills registry."""
        recipe = self.receipt["recipe"]
        if not self.separate_marker_overlay:
            return recipe["component_bindings_content_hash"]
        relative = "marker/component-bindings.json"
        root = root.resolve(strict=True)
        if path.resolve(strict=True) != root / relative:
            raise ResolveError(f"Expected module bindings from the pinned recipe at {relative}")
        spec = f"{recipe['commit']}:{relative}"
        try:
            blob = subprocess.run(
                ["git", "--no-replace-objects", "cat-file", "blob", spec],
                cwd=root, capture_output=True, check=True,
                env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
            ).stdout
            committed = json.loads(blob.decode("utf-8"))
        except (OSError, subprocess.CalledProcessError, UnicodeError, json.JSONDecodeError) as exc:
            raise ResolveError(f"Cannot read pinned module bindings {spec}") from exc
        if not isinstance(committed, dict) or committed.get("content_hash") != canonical_hash(committed):
            raise ResolveError(f"Invalid module bindings in {spec}")
        return committed["content_hash"]


def _read_json_bytes(path: Path, label: str) -> tuple[dict[str, Any], bytes]:
    try:
        payload = path.read_bytes()
        value = json.loads(payload.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ResolveError(f"cannot read {label} {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ResolveError(f"{label} {path} is not a JSON object")
    return value, payload


def _exact_keys(value: dict[str, Any], expected: set[str], label: str) -> None:
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        unexpected = sorted(actual - expected)
        raise ResolveError(
            f"{label} has invalid fields (missing={missing}, unexpected={unexpected})"
        )


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ResolveError(f"{label} must be an object")
    return value


def _string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ResolveError(f"{label} must be a non-empty string")
    return value


def _sha256_pin(value: Any, label: str) -> str:
    pin = _string(value, label)
    if not _SHA256_RE.fullmatch(pin):
        raise ResolveError(f"{label} must be a lowercase SHA-256")
    return pin


def _git_commit(value: Any, label: str) -> str:
    commit = _string(value, label)
    if not _GIT_SHA_RE.fullmatch(commit):
        raise ResolveError(f"{label} must be a full lowercase Git commit")
    return commit


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def lf_normalized_sha256(payload: bytes) -> str:
    """Hash bytes with CRLF normalized to LF, as in the document freshness pins."""
    return _sha256(payload.replace(b"\r\n", b"\n"))


def _registry_sha256(payload: bytes, pinned: object) -> str:
    """Hash the registry; ignore CRLF only if that yields the pinned hash.

    Git for Windows checks the file out with CRLF. A raw line break cannot occur
    inside a JSON string, so the conversion never changes the parsed content.
    """
    unix = lf_normalized_sha256(payload)
    return unix if unix == pinned else _sha256(payload)


def _git(repo: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise ResolveError(f"cannot inspect recipe checkout {repo}: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"git exited {proc.returncode}"
        raise ResolveError(f"cannot inspect recipe checkout {repo}: {detail}")
    return proc.stdout.strip()


def _normalized_local_repository(value: str, base: Path | None) -> str | None:
    try:
        if value.lower().startswith("file://"):
            url = urlsplit(value)
            if not url.path or url.query or url.fragment:
                return None
            if url.netloc and url.netloc.lower() != "localhost":
                if os.name != "nt":
                    return None
                value = url2pathname(f"//{url.netloc}{url.path}")
            else:
                value = url2pathname(url.path)
        path = Path(value)
        if base is not None:
            path = base / path
        return os.path.normcase(str(path.resolve()))
    except (OSError, RuntimeError, ValueError):
        return None


def _normalized_repository(
    value: str, *, base: Path | None = None,
) -> tuple[str, str, str] | str | None:
    """Return a network repository key or a resolved local filesystem path."""
    value = value.strip()
    if not value:
        return None
    if value.lower().startswith("file://") or os.path.splitdrive(value)[0]:
        return _normalized_local_repository(value, base)
    scp = _SCP_REPOSITORY_RE.fullmatch(value) if "://" not in value else None
    if scp is None and "://" not in value:
        return _normalized_local_repository(value, base)
    if scp:
        authority, path = scp.groups()
        value = f"ssh://{authority}/{path.removeprefix('/')}"
    if any(ord(char) < 33 or char in "\\?#" for char in value):
        return None
    try:
        url = urlsplit(value)
        scheme, host, port = url.scheme.lower(), url.hostname, url.port
    except ValueError:
        return None
    if host is None or scheme not in _DEFAULT_REPOSITORY_PORTS:
        return None
    host = host.lower().removesuffix(".")  # absolute DNS form: github.com. is github.com
    if not host or host.endswith("."):
        return None
    default_port = _DEFAULT_REPOSITORY_PORTS[scheme]
    if scheme == "ssh" and host == "ssh.github.com":
        default_port = 443
        if port is None or port == default_port:
            host = "github.com"
    parts = url.path.removeprefix("/").rstrip("/").split("/")
    if not scp:
        parts = [unquote(part) for part in parts]
    if host == "github.com":
        if len(parts) != 2 or any(not re.fullmatch(r"[a-zA-Z0-9_.-]+", part) for part in parts):
            return None
        parts = [part.lower() for part in parts]
    parts[-1] = parts[-1].removesuffix(".git")
    if any(part in {"", ".", ".."} or "/" in part or "\\" in part for part in parts):
        return None
    if port is not None and port != default_port:
        host = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    return host, "/".join(parts[:-1]), parts[-1]


def _is_public_recipe(repository: str) -> bool:
    return _normalized_repository(repository) == _PUBLIC_RECIPE_KEY


def _recipe_relative_path(relative: str, label: str) -> PurePosixPath:
    if "\\" in relative:
        raise ResolveError(f"{label} must use portable forward slashes")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or not pure.parts or any(part in {"", ".", ".."} for part in pure.parts):
        raise ResolveError(f"{label} must be a safe relative recipe path")
    return pure


def _recipe_file(recipe_root: Path, relative: str, label: str) -> Path:
    pure = _recipe_relative_path(relative, label)
    try:
        root = recipe_root.resolve(strict=True)
        candidate = (root / Path(*pure.parts)).resolve(strict=True)
    except OSError as exc:
        raise ResolveError(f"{label} is unavailable below {recipe_root}: {exc}") from exc
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ResolveError(f"{label} escapes the recipe checkout") from exc
    if not candidate.is_file():
        raise ResolveError(f"{label} is not a file: {candidate}")
    return candidate


def _load_contract(path: Path) -> dict[str, Any]:
    contract, _ = _read_json_bytes(path, "source-pin contract")
    _exact_keys(
        contract,
        {"schema", "id", "version", "authority", "recipe", "skills_registry", "content_hash"},
        "source-pin contract",
    )
    if contract.get("schema") != "ellmos.open-ocean-source-pins.v1":
        raise ResolveError(f"{path} has an unsupported source-pin schema")
    _string(contract.get("id"), "source-pin contract id")
    if contract.get("version") != "1.0.0":
        raise ResolveError(f"{path} has an unsupported source-pin version")
    if contract.get("authority") != {"kind": "integration-pin", "runtime_authority": False}:
        raise ResolveError(f"{path} has invalid source-pin authority")
    declared_hash = _sha256_pin(contract.get("content_hash"), "source-pin content_hash")
    observed_hash = canonical_hash(contract)
    if declared_hash != observed_hash:
        raise ResolveError(
            f"source-pin content_hash mismatch: declared {declared_hash}, observed {observed_hash}"
        )

    recipe = _object(contract.get("recipe"), "source-pin recipe")
    repository = _string(recipe.get("repository"), "recipe repository")
    if _normalized_repository(repository) is None:
        raise ResolveError(f"invalid recipe repository URL: {repository!r}")
    if _is_public_recipe(repository):
        catalog = recipe.get("modules_catalog")
        if not isinstance(catalog, dict) or "sha256" not in catalog:
            raise ResolveError("Im Quellenvertrag für marker fehlt der Modulkatalog-Pin (modules_catalog.sha256).")
        shipped, _ = _read_json_bytes(MARKER_SOURCE_PINS, "mitgelieferter Quellenvertrag für marker")
        if contract != shipped:
            raise ResolveError(
                f"Der öffentliche Quellenvertrag {path} weicht vom mit diesem Installer "
                f"mitgelieferten Vertrag {MARKER_SOURCE_PINS} ab. Aktualisiere den Installer "
                "oder pinne den mitgelieferten Vertrag mit --repin ... --write neu."
            )
    expected_recipe_keys = {"repository", "commit", "component_bindings", "skills_crosswalk"}
    if "modules_catalog" in recipe:
        expected_recipe_keys.add("modules_catalog")
        catalog = _object(recipe["modules_catalog"], "recipe modules_catalog")
        _exact_keys(catalog, {"path", "sha256"}, "recipe modules_catalog")
        _recipe_relative_path(_string(catalog.get("path"), "modules_catalog path"), "modules_catalog path")
        _sha256_pin(catalog.get("sha256"), "modules_catalog sha256")
    _exact_keys(recipe, expected_recipe_keys, "source-pin recipe")
    _git_commit(recipe.get("commit"), "recipe commit")
    bindings = _object(recipe.get("component_bindings"), "recipe component_bindings")
    _exact_keys(bindings, {"path", "content_hash"}, "recipe component_bindings")
    _string(bindings.get("path"), "component_bindings path")
    _sha256_pin(bindings.get("content_hash"), "component_bindings content_hash")
    crosswalk = _object(recipe.get("skills_crosswalk"), "recipe skills_crosswalk")
    _exact_keys(crosswalk, {"path", "sha256"}, "recipe skills_crosswalk")
    _string(crosswalk.get("path"), "skills_crosswalk path")
    _sha256_pin(crosswalk.get("sha256"), "skills_crosswalk sha256")

    registry = _object(contract.get("skills_registry"), "source-pin skills_registry")
    _exact_keys(registry, {"uri", "sha256"}, "source-pin skills_registry")
    registry_uri = _string(registry.get("uri"), "skills_registry uri")
    if not _PINNED_REPO_URI_RE.fullmatch(registry_uri):
        raise ResolveError(
            "skills_registry uri must pin owner/repository, a full commit, and a repository path"
        )
    _sha256_pin(registry.get("sha256"), "skills_registry sha256")
    return contract


def verify_source_pins(
    source_pins_path: Path,
    bundles_root: Path,
    skills_registry_path: Path,
    *,
    catalog_bytes: bytes | None = None,
    catalog_path: Path | None = None,
) -> SourcePinVerification:
    """Verify all pinned source inputs and return a compact receipt.

    The recipe checkout must be the repository root, have the exact immutable
    commit and origin declared by the contract, and be clean.  The provider
    binding and crosswalk are then checked inside that checkout, while the
    caller-supplied Skills Registry is checked by SHA-256; only CRLF line ends
    from a Windows checkout are tolerated. If the contract pins a module
    catalog, verify the caller's captured bytes before it parses them.
    """

    contract = _load_contract(source_pins_path)
    recipe_pin = contract["recipe"]
    registry_pin = contract["skills_registry"]
    catalog_pin = recipe_pin.get("modules_catalog")
    if catalog_pin is not None:
        if catalog_bytes is None:
            missing_path = catalog_path if catalog_path is not None else catalog_pin["path"]
            raise ResolveError(
                f"Modulkatalog {missing_path} fehlt. "
                f"Verwende mit --modules-catalog die Datei {catalog_pin['path']} "
                f"aus Rezept-Commit {recipe_pin['commit']}."
            )
        observed_catalog_sha = lf_normalized_sha256(catalog_bytes)
        if observed_catalog_sha != catalog_pin["sha256"]:
            selected_catalog = f" ({catalog_path})" if catalog_path is not None else ""
            raise ResolveError(
                f"SHA-256 des Modulkatalogs weicht ab{selected_catalog} (erwartet {catalog_pin['sha256']}, "
                f"tatsächlich {observed_catalog_sha}). Verwende mit --modules-catalog die Datei "
                f"{catalog_pin['path']} aus Rezept-Commit {recipe_pin['commit']}."
            )

    try:
        recipe_root = bundles_root.resolve(strict=True)
    except OSError as exc:
        raise ResolveError(f"recipe checkout does not exist: {bundles_root}") from exc
    if not recipe_root.is_dir():
        raise ResolveError(f"recipe checkout is not a directory: {recipe_root}")
    git_root = Path(_git(recipe_root, "rev-parse", "--show-toplevel")).resolve(strict=True)
    if git_root != recipe_root:
        raise ResolveError(
            f"bundles root must be the recipe repository root: got {recipe_root}, Git root is {git_root}"
        )
    dirty = _git(recipe_root, "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=all")
    if dirty:
        first = dirty.splitlines()[0]
        raise ResolveError(f"recipe checkout is not clean (first change: {first})")
    observed_commit = _git(recipe_root, "rev-parse", "HEAD")
    if observed_commit != recipe_pin["commit"]:
        raise ResolveError(
            f"recipe commit mismatch: expected {recipe_pin['commit']}, observed {observed_commit}"
        )
    observed_repository = _git(recipe_root, "remote", "get-url", "origin")
    observed_key = _normalized_repository(observed_repository, base=recipe_root)
    if observed_key is None or observed_key != _normalized_repository(
        recipe_pin["repository"], base=recipe_root
    ):
        raise ResolveError(
            "recipe origin mismatch: "
            f"expected {recipe_pin['repository']!r}, observed {observed_repository!r}"
        )

    binding_pin = recipe_pin["component_bindings"]
    binding_path = _recipe_file(recipe_root, binding_pin["path"], "component_bindings path")
    binding, _ = _read_json_bytes(binding_path, "provider binding")
    declared_binding_hash = _sha256_pin(
        binding.get("content_hash"), "provider binding content_hash"
    )
    observed_binding_hash = canonical_hash(binding)
    if declared_binding_hash != observed_binding_hash:
        raise ResolveError(
            "provider binding self-hash mismatch: "
            f"declared {declared_binding_hash}, observed {observed_binding_hash}"
        )
    if declared_binding_hash != binding_pin["content_hash"]:
        raise ResolveError(
            "provider binding content_hash mismatch: "
            f"expected {binding_pin['content_hash']}, observed {declared_binding_hash}"
        )
    sources = _object(binding.get("sources"), "provider binding sources")
    skills_source = _object(
        sources.get("registry:skills-components"),
        "provider binding registry:skills-components",
    )
    crosswalk_source = _object(
        sources.get("crosswalk:skills"),
        "provider binding crosswalk:skills",
    )
    observed_uri = skills_source.get("uri")
    if not isinstance(observed_uri, str) or (
        _canonical_skills_registry_uri(observed_uri) != _canonical_skills_registry_uri(registry_pin["uri"])
    ):
        raise ResolveError(
            "provider binding Skills Registry URI mismatch: "
            f"expected {registry_pin['uri']!r}, observed {observed_uri!r}"
        )
    if skills_source.get("sha256") != registry_pin["sha256"]:
        raise ResolveError(
            "provider binding Skills Registry SHA-256 mismatch: "
            f"expected {registry_pin['sha256']}, observed {skills_source.get('sha256')!r}"
        )

    crosswalk_pin = recipe_pin["skills_crosswalk"]
    expected_crosswalk_uri = f"repo://{crosswalk_pin['path']}"
    if crosswalk_source.get("uri") != expected_crosswalk_uri:
        raise ResolveError(
            "provider binding skills crosswalk URI mismatch: "
            f"expected {expected_crosswalk_uri!r}, observed {crosswalk_source.get('uri')!r}"
        )
    if crosswalk_source.get("sha256") != crosswalk_pin["sha256"]:
        raise ResolveError(
            "provider binding skills crosswalk SHA-256 mismatch: "
            f"expected {crosswalk_pin['sha256']}, observed {crosswalk_source.get('sha256')!r}"
        )
    crosswalk_path = _recipe_file(recipe_root, crosswalk_pin["path"], "skills_crosswalk path")
    try:
        crosswalk_bytes = crosswalk_path.read_bytes()
    except OSError as exc:
        raise ResolveError(f"cannot read skills crosswalk {crosswalk_path}: {exc}") from exc
    observed_crosswalk_hash = _sha256(crosswalk_bytes)
    if observed_crosswalk_hash != crosswalk_pin["sha256"]:
        raise ResolveError(
            "skills crosswalk SHA-256 mismatch: "
            f"expected {crosswalk_pin['sha256']}, observed {observed_crosswalk_hash}"
        )

    try:
        registry_bytes = skills_registry_path.read_bytes()
    except OSError as exc:
        raise ResolveError(f"cannot read Skills Registry {skills_registry_path}: {exc}") from exc
    observed_registry_hash = _registry_sha256(registry_bytes, registry_pin["sha256"])
    if observed_registry_hash != registry_pin["sha256"]:
        raise ResolveError(
            "Skills Registry SHA-256 mismatch: "
            f"expected {registry_pin['sha256']}, observed {observed_registry_hash}"
        )
    try:
        verified_registry = json.loads(registry_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ResolveError(f"Skills Registry is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(verified_registry, dict):
        raise ResolveError("Skills Registry is not a JSON object")

    final_dirty = _git(recipe_root, "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=all")
    final_commit = _git(recipe_root, "rev-parse", "HEAD")
    if final_dirty or final_commit != recipe_pin["commit"]:
        raise ResolveError("recipe checkout changed while source pins were being verified")

    receipt = {
        "status": "verified",
        "contract": str(source_pins_path.resolve(strict=True)),
        "content_hash": contract["content_hash"],
        "recipe": {
            "repository": recipe_pin["repository"],
            "commit": recipe_pin["commit"],
            "component_bindings_content_hash": binding_pin["content_hash"],
            "skills_crosswalk_sha256": crosswalk_pin["sha256"],
        },
        "skills_registry": {
            "uri": registry_pin["uri"],
            "sha256": registry_pin["sha256"],
        },
    }
    if catalog_pin is not None:
        receipt["recipe"]["modules_catalog"] = dict(catalog_pin)
    return SourcePinVerification(
        receipt=receipt, skills_registry=verified_registry,
        separate_marker_overlay=(
            _is_public_recipe(recipe_pin["repository"])
            and binding_pin["path"] == "marker/registry-bindings.json"
            and binding.get("schema") == "ellmos.component-registry-bindings.v1"
        ),
    )


def _committed_catalog_bytes(repo: Path, commit: str, path: str) -> bytes:
    """Read the Git blob directly, preserving all bytes including the final newline."""
    spec = f"{commit}:{path}"
    try:
        result = subprocess.run(
            ["git", "--no-replace-objects", "cat-file", "blob", spec],
            cwd=repo, capture_output=True, check=True,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
        )
        parse_catalog(result.stdout, path)
    except (OSError, subprocess.CalledProcessError, CatalogHandoffError) as exc:
        raise ResolveError(f"Modulkatalog {spec} konnte nicht aus dem Rezept-Commit gelesen werden: {exc}") from exc
    return result.stdout


def repin_source_pins(
    source_pins_path: Path,
    bundles_root: Path,
    skills_registry_path: Path,
    *,
    write: bool = False,
) -> dict[str, Any]:
    """Re-pin the contract to the current clean recipe checkout and registry bytes.

    An optional module catalog pin follows the declared path in the new commit.

    Check-only by default: the report says what would change.  With ``write`` the
    contract is rewritten atomically and immediately re-verified with
    :func:`verify_source_pins`, so a re-pin can never leave a contract behind that
    the gate itself would reject.  The recipe checkout must be clean, at its
    repository root and on the declared origin; the Skills Registry bytes must
    match the provider binding's own pin (the binding is the recipe's source of
    truth for the registry URI, this command only follows it).
    """

    contract = _load_contract(source_pins_path)
    recipe_pin = contract["recipe"]

    try:
        recipe_root = bundles_root.resolve(strict=True)
    except OSError as exc:
        raise ResolveError(f"recipe checkout does not exist: {bundles_root}") from exc
    git_root = Path(_git(recipe_root, "rev-parse", "--show-toplevel")).resolve(strict=True)
    if git_root != recipe_root:
        raise ResolveError(
            f"bundles root must be the recipe repository root: got {recipe_root}, Git root is {git_root}"
        )
    dirty = _git(recipe_root, "--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=all")
    if dirty:
        first = dirty.splitlines()[0]
        raise ResolveError(f"recipe checkout is not clean (first change: {first})")
    commit = _git(recipe_root, "rev-parse", "HEAD")
    observed_repository = _git(recipe_root, "remote", "get-url", "origin")
    observed_key = _normalized_repository(observed_repository, base=recipe_root)
    if observed_key is None or observed_key != _normalized_repository(
        recipe_pin["repository"], base=recipe_root
    ):
        raise ResolveError(
            "recipe origin mismatch: "
            f"expected {recipe_pin['repository']!r}, observed {observed_repository!r}"
        )

    binding_pin = recipe_pin["component_bindings"]
    binding_path = _recipe_file(recipe_root, binding_pin["path"], "component_bindings path")
    binding, _ = _read_json_bytes(binding_path, "provider binding")
    declared_binding_hash = _sha256_pin(binding.get("content_hash"), "provider binding content_hash")
    if declared_binding_hash != canonical_hash(binding):
        raise ResolveError("provider binding self-hash mismatch; refresh the recipe first")
    sources = _object(binding.get("sources"), "provider binding sources")
    skills_source = _object(
        sources.get("registry:skills-components"), "provider binding registry:skills-components"
    )
    registry_uri = _string(skills_source.get("uri"), "provider binding Skills Registry uri")
    if not _PINNED_REPO_URI_RE.fullmatch(registry_uri):
        raise ResolveError("provider binding Skills Registry uri is not an exact repo pin")
    try:
        registry_bytes = skills_registry_path.read_bytes()
    except OSError as exc:
        raise ResolveError(f"cannot read Skills Registry {skills_registry_path}: {exc}") from exc
    registry_sha = _registry_sha256(registry_bytes, skills_source.get("sha256"))
    if registry_sha != skills_source.get("sha256"):
        raise ResolveError(
            "Skills Registry bytes differ from the provider binding pin: "
            f"binding {skills_source.get('sha256')!r}, observed {registry_sha}"
        )
    crosswalk_pin = recipe_pin["skills_crosswalk"]
    crosswalk_path = _recipe_file(recipe_root, crosswalk_pin["path"], "skills_crosswalk path")
    try:
        crosswalk_sha = _sha256(crosswalk_path.read_bytes())
    except OSError as exc:
        raise ResolveError(f"cannot read skills crosswalk {crosswalk_path}: {exc}") from exc

    updated = json.loads(json.dumps(contract))
    updated["recipe"]["commit"] = commit
    updated["recipe"]["component_bindings"]["content_hash"] = declared_binding_hash
    updated["recipe"]["skills_crosswalk"]["sha256"] = crosswalk_sha
    updated["skills_registry"] = {"uri": registry_uri, "sha256": registry_sha}
    catalog_bytes = None
    if "modules_catalog" in recipe_pin:
        catalog_path = recipe_pin["modules_catalog"]["path"]
        catalog_bytes = _committed_catalog_bytes(recipe_root, commit, catalog_path)
        updated["recipe"]["modules_catalog"]["sha256"] = lf_normalized_sha256(catalog_bytes)
    updated["content_hash"] = canonical_hash(updated)
    changed = updated != contract

    report: dict[str, Any] = {
        "status": "unchanged" if not changed else ("updated" if write else "would-update"),
        "contract": str(source_pins_path.resolve(strict=True)),
        "previous": {
            "recipe_commit": recipe_pin["commit"],
            "component_bindings_content_hash": binding_pin["content_hash"],
            "skills_crosswalk_sha256": crosswalk_pin["sha256"],
            "skills_registry": dict(contract["skills_registry"]),
            "content_hash": contract["content_hash"],
        },
        "current": {
            "recipe_commit": commit,
            "component_bindings_content_hash": declared_binding_hash,
            "skills_crosswalk_sha256": crosswalk_sha,
            "skills_registry": dict(updated["skills_registry"]),
            "content_hash": updated["content_hash"],
        },
        "written": False,
    }
    if catalog_bytes is not None:
        report["previous"]["modules_catalog"] = dict(recipe_pin["modules_catalog"])
        report["current"]["modules_catalog"] = dict(updated["recipe"]["modules_catalog"])
    if changed and write:
        if _is_public_recipe(recipe_pin["repository"]):
            if source_pins_path.resolve() != MARKER_SOURCE_PINS.resolve():
                raise ResolveError(
                    f"Verwende --repin ... --write mit dem mitgelieferten Quellenvertrag {MARKER_SOURCE_PINS}."
                )
            source_pins_path = MARKER_SOURCE_PINS
        payload = (json.dumps(updated, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        tmp = source_pins_path.with_name(source_pins_path.name + ".tmp")
        tmp.write_bytes(payload)
        os.replace(tmp, source_pins_path)
        verify_source_pins(source_pins_path, bundles_root, skills_registry_path, catalog_bytes=catalog_bytes)
        report["written"] = True
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Re-pin the mile201 source-pin contract to the current clean recipe checkout "
            "and Skills Registry bytes. Check-only unless --write is given."
        )
    )
    parser.add_argument(
        "--repin",
        nargs=2,
        metavar=("RECIPE_ROOT", "SKILLS_REGISTRY"),
        required=True,
        help="recipe repository root (clean checkout at the target commit) and the registry components.json",
    )
    parser.add_argument("--contract", type=Path, default=DEFAULT_SOURCE_PINS)
    parser.add_argument("--write", action="store_true", help="atomically write and re-verify; default is check-only")
    args = parser.parse_args(argv)
    try:
        report = repin_source_pins(
            args.contract, Path(args.repin[0]), Path(args.repin[1]), write=args.write
        )
    except (SourcePinError, OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["status"] in {"unchanged", "updated"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
