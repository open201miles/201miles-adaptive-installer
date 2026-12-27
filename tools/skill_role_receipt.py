"""Add an inert source proof for explicitly activated public skill roles.

A registry match alone is insufficient. Verify the pinned Git blobs against
the installed files. A missing proof never enables an agent or runs a starter.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

REPO = "https://github.com/open201miles/skills"
URI = re.compile(r"repo://open201miles/skills@([a-f0-9]{40})/registry/components\.json")
NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,79}")
KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}")
LIMIT = 64 * 1024


def _check(condition: Any) -> None:
    if not condition:
        raise ValueError("unverified skill role")


def _git(repo: Path, *args: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(
        ["git", "--no-replace-objects", *args], cwd=repo, check=True, capture_output=True,
        env=env, stdin=subprocess.DEVNULL, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def _path(value: Any) -> list[str]:
    _check(isinstance(value, str) and len(value) <= 512)
    parts = value.split("/")
    _check(all(re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", part) and part not in {".", ".."} for part in parts))
    return parts


def _plain(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    _check((stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
           and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _installed(repo: Path, commit: str, dest: Path, base: list[str], path: str) -> bytes:
    parts = _path(path)
    _check(parts[:len(base)] == base and len(parts) > len(base))
    file = dest
    for part in parts[len(base):-1]:
        file = file / part
        _plain(file, directory=True)
    file = file / parts[-1]
    _plain(file, directory=False)
    mode = _git(repo, "ls-tree", "-z", commit, "--", path)
    _check(mode.startswith((b"100644 blob ", b"100755 blob ")) and mode.endswith(b"\t" + path.encode() + b"\0"))
    oid = mode.split(b"\t")[0].split()[-1].decode("ascii")
    _check(0 < int(_git(repo, "cat-file", "-s", oid)) <= LIMIT)
    blob = _git(repo, "cat-file", "blob", oid).replace(b"\r\n", b"\n")
    with file.open("rb") as stream:
        raw = stream.read(2 * LIMIT + 1)
    _check(len(raw) <= 2 * LIMIT and b"\0" not in raw and raw.replace(b"\r\n", b"\n") == blob)
    blob.decode("utf-8")
    return blob


def _header(blob: bytes) -> dict:
    import yaml  # Already part of the GUI extra. Core-only installs keep the skill inert.

    lines = blob.decode("utf-8-sig").splitlines()
    _check(lines and lines[0] == "---")
    header = "\n".join(lines[1:lines.index("---", 1)])
    try:
        # Metadata is a plain value tree. No indirection or duplicate keys.
        class UniqueLoader(yaml.SafeLoader):
            def construct_mapping(self, node, deep=False):
                result = super().construct_mapping(node, deep)
                _check(len(result) == len(node.value))
                return result

        _check(not any(isinstance(t, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken)) for t in yaml.scan(header)))
        document = yaml.load(header, Loader=UniqueLoader)
    except yaml.YAMLError as exc:
        raise ValueError("unreadable skill metadata") from exc
    _check(isinstance(document, dict))
    return document


def _keys(items: Any) -> list[str]:
    _check(isinstance(items, list) and len(items) <= 32
           and all(isinstance(s, str) and KEY.fullmatch(s) for s in items) and len(set(items)) == len(items))
    return items


def _text(value: Any, limit: int) -> str:
    _check(isinstance(value, str) and value.strip() and len(value) <= limit and value.strip().isprintable())
    return value.strip()


def _receipt(repo: Path, skills: Path, component: Any, commit: str) -> dict | None:
    name = component.ref.removeprefix("skill:")
    _check(NAME.fullmatch(name) and component.ref == f"skill:{name}")
    path = component.detail["path"]
    parts = _path(path)
    _check(parts[0] == "skills" and parts[-2:] == [name, "SKILL.md"])
    dest = skills / name
    _plain(skills, directory=True)
    _plain(dest, directory=True)
    _plain(repo / ".git", directory=True)
    _check(_git(repo, "rev-parse", "--verify", "HEAD").strip().decode() == commit)
    origin = _git(repo, "config", "--local", "--no-includes", "--get-all", "remote.origin.url").decode().strip()
    _check(origin.removesuffix(".git") == REPO)
    header = _installed(repo, commit, dest, parts[:-1], path)
    doc = _header(header)
    if "roles" not in doc:
        return None
    _check(doc.get("name") == name and doc.get("visibility") == "public" and doc.get("status") == "active")
    _check(component.detail.get("status") == "active" and doc.get("category") == component.detail.get("category"))
    identity = f"{doc.get('type')}:{doc.get('category')}:{name}"
    _check(identity == component.detail.get("registry_id"))
    _check(isinstance(doc["roles"], list) and 0 < len(doc["roles"]) <= 64)
    roles = []
    seen = set()
    for role in doc["roles"]:
        _check(isinstance(role, dict))
        key, prompt = role["id"], role["prompt"]
        _check(isinstance(key, str) and KEY.fullmatch(key) and key not in seen)
        seen.add(key)
        _check(isinstance(prompt, str) and prompt.lower().endswith((".txt", ".md")))
        blob = _installed(repo, commit, dest, parts[:-1], prompt)
        _check(blob.strip())
        if "starter" in role:
            _installed(repo, commit, dest, parts[:-1], role["starter"])
        roles.append({
            "id": key, "label": _text(role["label"], 160), "prompt": prompt,
            "request": _text(role["request"], 4096), "modes": _keys(role["modes"]),
            "providers": _keys(role.get("providers", [])), "prompt_sha256": hashlib.sha256(blob).hexdigest(),
        })
    return {
        "schema": "mile201.installed-skill-roles.v1", "repository": REPO, "commit": commit,
        "component_id": identity, "path": path, "sha256": hashlib.sha256(header).hexdigest(), "roles": roles,
    }


def bind_skill_roles(components: list, activations: list[dict], repo: Path,
                     skills: Path, workspace: Path, pins: dict | None) -> None:
    """Attach the verified metadata to the installer receipt, never the rollback journal."""
    if not pins or pins.get("status") != "verified" or skills.absolute() != (workspace / "skills").absolute():
        return
    match = URI.fullmatch(pins.get("skills_registry", {}).get("uri", ""))
    if not match:
        return
    active = {a["ref"] for a in activations if a.get("action") in {
        "activated", "skipped-already-present", "skipped-exists",
    }}
    for component in components:
        if component.kind != "skill" or component.status != "resolved" or component.ref not in active:
            continue
        try:
            proof = _receipt(repo, skills, component, match[1])
            if proof:
                component.detail["role_binding"] = proof
        except (OSError, ValueError, TypeError, KeyError, ImportError, RecursionError, subprocess.SubprocessError):
            component.detail["role_binding_status"] = "unavailable"


# The public mile201 role profile installs instructions, never a tool tree.
PING = "skill:pingpong"
PROFILE = "roles-pingpong"
ROOT = "skills/infrastructure/pingpong/"
FILES = ("SKILL.md", "SKILL.en.md")


def _role_hashes(proof: dict, revision: str) -> dict[str, str]:
    _check(proof["schema"] == "mile201.installed-skill-roles.v1" and proof["repository"] == REPO
           and proof["component_id"] == "protocol:infrastructure:pingpong" and proof["commit"] == revision
           and proof["path"] == ROOT + FILES[0])
    role, = proof["roles"]
    _check(role["id"] == "pingpong" and role["prompt"] == ROOT + FILES[1] and "starter" not in role)
    _text(role["label"], 160)
    _text(role["request"], 4096)
    _keys(role["modes"])
    _keys(role["providers"])
    return {"SKILL.md": proof["sha256"], "SKILL.en.md": role["prompt_sha256"]}


def _registry_revision(pins: dict) -> str:
    registry = pins["skills_registry"]
    match = URI.fullmatch(registry["uri"])
    _check(pins["status"] == "verified" and match and re.fullmatch("[0-9a-f]{64}", registry["sha256"]))
    return match[1]


def prepare_pingpong(component: Any, repo: Path, pins: dict) -> tuple[dict, dict[str, bytes]]:
    """Read from Git objects, including on preview. Untracked files are never copied."""
    import tempfile

    try:
        revision = _registry_revision(pins)
        _check(component.status == "resolved" and component.detail["path"] == ROOT + FILES[0])
        blobs = {}
        with tempfile.TemporaryDirectory(prefix="ocean-role-") as directory:
            dest = Path(directory) / "pingpong"
            dest.mkdir()
            for parent in (repo, repo / ".git", repo / "skills", repo / "skills/infrastructure", repo / ROOT):
                _plain(parent, directory=True)
            for name in FILES:
                blobs[name] = _installed(repo, revision, repo / ROOT, ROOT.rstrip("/").split("/"), ROOT + name)
                (dest / name).write_bytes(blobs[name])
            proof = _receipt(repo, dest.parent, component, revision)
            _check(proof)
            _role_hashes(proof, revision)
            return proof, blobs
    except ImportError as exc:
        raise ValueError("Für roles-pingpong benötigt der Installer PyYAML.") from exc
    except (OSError, KeyError, TypeError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
        raise ValueError("skill:pingpong erfordert den geprüften Skills-Checkout am Registry-Pin.") from exc


def publish_pingpong(component: Any, prepared: tuple[dict, dict[str, bytes]], workspace: Path) -> list[dict]:
    import tempfile

    if __package__:
        from .fetch_place import _publish_exclusive
    else:  # direct transaction CLI
        from fetch_place import _publish_exclusive

    proof, blobs = prepared
    skills = workspace / "skills"
    skills.mkdir(exist_ok=True, parents=True)
    _plain(skills, directory=True)
    dest = skills / "pingpong"
    # Publish both files together. Never adopt or overwrite a racing destination.
    with tempfile.TemporaryDirectory(prefix=".pingpong-", dir=skills) as stage:
        candidate = Path(stage) / "pingpong"
        candidate.mkdir()
        for name in FILES:
            with (candidate / name).open("xb") as file:
                file.write(blobs[name])
        verify_pingpong_tree(candidate, _role_hashes(proof, proof["commit"]))
        _publish_exclusive(candidate, dest)
    component.detail["role_binding"] = proof
    return [{"ref": PING, "skill_name": "pingpong", "action": "activated", "detail": {"dest": str(dest)}}]


def pingpong_revision(tx: dict, workspace: Path | None = None) -> str | None:
    """Verify ownership before a managed swap. An unrelated directory is never a receipt."""
    try:
        skills = [c for c in tx["components"] if c.get("kind") == "skill" or c.get("ref") == PING]
        selected = (tx.get("composition") or {}).get("skill_profile") == PROFILE
        actions = [a for a in tx.get("activate", []) if a.get("ref") == PING or a.get("skill_name") == "pingpong"]
        if not skills and not selected and not actions:
            return None
        item, = skills
        detail = item["detail"]
        _check(selected and item["kind"] == "skill" and item["ref"] == PING and item["requirement"] == "optional"
               and item["status"] == "resolved" and detail["status"] == "active"
               and detail["registry_id"] == "protocol:infrastructure:pingpong"
               and detail["category"] == "infrastructure" and detail["path"] == ROOT + FILES[0]
               and "role_binding_status" not in detail and tx["verify"]["all_ok"] is True)
        revision = _registry_revision(tx["source_pins"])
        if workspace is not None or tx.get("apply") is True:
            action, = actions
            skills_dir = Path(tx["skills_dir"]) if workspace is None else workspace / "skills"
            _check(tx["schema"] == "ellmos.open-ocean-up-report.v1" and tx["apply"] is True
                   and tx["skills_dir"] == str(skills_dir) and action["ref"] == PING
                   and action["action"] == "activated" and action["skill_name"] == "pingpong"
                   and action["detail"] == {"dest": str(skills_dir / "pingpong")})
        if workspace is not None:
            verify_pingpong_tree(workspace / "skills" / "pingpong", _role_hashes(detail["role_binding"], revision))
        return revision
    except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError("skill:pingpong ist nicht vollständig belegt oder wurde lokal verändert.") from exc


def pingpong_hashes(install: dict) -> dict | None:
    tx = install["plan"]["transaction"]
    revision = pingpong_revision(tx)
    if revision:
        item, = [c for c in tx["components"] if c.get("kind") == "skill"]
        return _role_hashes(item["detail"]["role_binding"], revision)
    return None


def verify_pingpong_tree(dest: Path, hashes: dict | None) -> None:
    if os.path.lexists(dest.parent):
        _plain(dest.parent, directory=True)
    if hashes is None:
        _check(not os.path.lexists(dest))
        return
    _plain(dest, directory=True)
    _check(isinstance(hashes, dict) and set(hashes) == set(FILES) == {entry.name for entry in dest.iterdir()})
    for name, expected in hashes.items():
        path = dest / name
        _plain(path, directory=False)
        _check(path.stat().st_size <= LIMIT and hashlib.sha256(path.read_bytes()).hexdigest() == expected)
