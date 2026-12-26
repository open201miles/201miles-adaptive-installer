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
