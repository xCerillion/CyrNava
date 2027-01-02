"""Audit live files read-only. Only migrate a detached, verified checkpoint."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path


def selected(profile):
    selection = "workspace"
    pointer = profile / "active-workspace.json"
    if pointer.exists():
        value = json.loads(pointer.read_bytes())
        if value.get("version") != 1:
            raise ValueError("Unsupported workspace pointer")
        selection = value.get("workspace")
    if not isinstance(selection, str) or not re.fullmatch(
        r"workspace|workspaces/[0-9a-f]{32}", selection
    ):
        raise ValueError("Invalid workspace selection")
    return selection


def stage(application, profile, destination):
    """Use only the authenticated new runtime and a detached, stopped copy."""
    sys.path[:0] = [str(application), str(application / "backend")]
    from app.migration import content_fingerprint, inspect, migrate, pack, unpack

    from desktop.native.storage import successor

    source = selected(profile)
    target = successor(source)
    original = profile / source
    if inspect(original)["schema"] != 5:
        raise ValueError("Expected an active schema-5 workspace")
    archive = destination / "workspace.cyrnava"
    pack(original, archive)
    before = content_fingerprint(original)
    preview = destination / "archive-check"
    preview.mkdir(mode=0o700)
    if (
        unpack(archive, preview)["schema"] != 5
        or content_fingerprint(preview) != before
    ):
        raise ValueError("Portable backup contents differ")
    workspace = destination / "workspace"
    migrate(archive, workspace)
    if inspect(workspace)["schema"] != 6 or content_fingerprint(workspace) != before:
        raise ValueError("Staged records differ")
    with archive.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "status": "PASS",
        "source": source,
        "target": target,
        "records": before,
        "archive": checksum,
    }


def check(application, profile, expected=None):
    sys.path.insert(0, str(application / "backend"))
    sys.path.insert(0, str(application))
    from app.migration import SCHEMA, inspect

    if not profile.exists():
        return {"status": "PASS", "scope": "never-launched-empty-profile"}
    selection = selected(profile)
    if expected is not None and (expected not in (5, 6) or SCHEMA not in (expected, 6)):
        raise ValueError("Expected the migration-aware runtime")
    primary = profile / "workspace"
    workspaces = []
    # First-run import may leave an unused, empty initial directory.
    if primary.is_symlink():
        raise ValueError("Invalid default workspace")
    if primary.exists() and (selection == "workspace" or any(primary.iterdir())):
        workspaces.append(primary)
    generations = profile / "workspaces"
    if generations.exists():
        for entry in sorted(generations.iterdir()):
            # The unchanged recovery tool intentionally retains these beside
            # activated UUID workspaces. They are not extra workspace folders.
            if (
                re.fullmatch(r"migration-[0-9a-f]{32}\.json", entry.name)
                and entry.is_file()
            ):
                if json.loads(entry.read_bytes()).get("status") != "activated":
                    raise ValueError(
                        "Unfinished workspace recovery requires explicit review"
                    )
                continue
            if (
                re.fullmatch(r"pre-migration-[0-9a-f]{32}\.cyrnava", entry.name)
                and entry.is_file()
            ):
                continue
            if not re.fullmatch(r"[0-9a-f]{32}", entry.name) or not entry.is_dir():
                raise ValueError("Unexpected workspace generation")
            workspaces.append(entry)
    results = []
    for workspace in workspaces:
        summary = inspect(workspace)
        # This is an audit, never a migration or permission to upgrade in place.
        allowed = {expected or SCHEMA}
        if workspace != profile / selection and (SCHEMA == 6 or expected == 5):
            allowed.update(range(3, SCHEMA + 1))
        if SCHEMA not in (5, 6) or summary["schema"] not in allowed:
            raise ValueError("Incompatible workspace schema; data unchanged")
        results.append({"schema": summary["schema"], "counts": summary["counts"]})
    if SCHEMA == 6 and expected is not None:
        from desktop.native.storage import export_selection

        for workspace in workspaces:
            key = str(workspace.relative_to(profile))
            prior = export_selection(profile, key)
            if prior != key:
                suffix = "" if prior == "workspace" else "-" + Path(prior).name
                if (
                    not (profile / ("web-profile" + suffix)).is_dir()
                    or inspect(profile / prior)["schema"] != 5
                    or inspect(workspace)["schema"] != 6
                ):
                    raise ValueError("Invalid browser or workspace continuation")
    if not (profile / selection / "engage.sqlite3").is_file():
        raise ValueError("Selected workspace is missing")
    config = json.loads((profile / "desktop.json").read_bytes())
    port = config.get("port")
    if type(port) is not int or not 0 < port <= 65535:
        raise ValueError("Invalid persisted origin")
    return {
        "status": "PASS",
        "scope": "all-stopped-workspaces-read-only-domain-validation",
        "workspaces": results,
        "workspace_selection_sha256": hashlib.sha256(selection.encode()).hexdigest(),
        "origin_sha256": hashlib.sha256(
            f"http://127.0.0.1:{port}".encode()
        ).hexdigest(),
        "data_migrated": False,
        "GUI": "NOT EXECUTED",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("application", "profile", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--stage", type=Path)
    parser.add_argument("--expected", type=int)
    args = parser.parse_args()
    result = (
        stage(args.application, args.profile, args.stage)
        if args.stage
        else check(args.application, args.profile, args.expected)
    )
    with args.output.open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
