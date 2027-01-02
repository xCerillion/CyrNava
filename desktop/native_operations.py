"""N3 stopped-client transactions. Stdlib only; called by the shared installer.

No downloads, host-policy loading, in-place migration, data purge or automatic
rollback. All profile/browser bytes are checkpointed before changing selection.
"""

import base64
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import uuid
from pathlib import Path

CONTRACT = {
    "format": 1,
    "schema": 6,
    "document_format": 1,
    "profile_format": 1,
    "portable_backup_format": 2,
}
LEGACY = dict(CONTRACT, schema=5)
MAX_PROFILE = 4 * 1024**3
MAX_FILES = 50000


def version_key(value):
    core, _, suffix = value.partition("-")
    return (
        tuple(map(int, core.split("."))),
        not bool(suffix),
        tuple((0, int(p)) if p.isdecimal() else (1, p) for p in suffix.split(".")),
    )


def inventory(engine, root):
    """Hash an owned, private, link-free stopped profile without opening Qt/SQLite."""
    engine.checked_path(root)
    if not root.exists():
        return {"exists": False, "files": {}, "directories": [], "bytes": 0}
    root = engine.private_directory(root)
    result = {"exists": True, "files": {}, "directories": [], "bytes": 0}

    def failed(error):
        raise error

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=failed):
        for name in sorted(dirs + files):
            p = engine.checked_path(Path(directory) / name)
            info = p.lstat()
            engine.require(
                info.st_uid == os.getuid()
                and not info.st_mode & 0o077
                and info.st_dev == root.stat().st_dev,
                "Unsafe profile owner, permissions or mount",
            )
            relative = str(p.relative_to(root))
            if stat.S_ISDIR(info.st_mode):
                result["directories"].append(relative)
            else:
                engine.regular(p)
                result["bytes"] += info.st_size
                engine.require(
                    len(result["files"]) < MAX_FILES and result["bytes"] <= MAX_PROFILE,
                    "Stopped profile exceeds bounded checkpoint capacity",
                )
                result["files"][relative] = {
                    "sha256": engine.digest(p),
                    "bytes": info.st_size,
                }
    result["directories"].sort()
    return result


@contextlib.contextmanager
def stopped(engine, profile):
    """Use the existing GUI/backend locks; never initialize or migrate user data."""
    with contextlib.ExitStack() as stack:
        if profile.exists():
            inventory(engine, profile)
            locks = [profile / ".instance.lock"]
            locks += sorted(profile.glob("workspace/.engage.lock"))
            locks += sorted(profile.glob("workspaces/*/.engage.lock"))
            for path in locks:
                if not path.exists():
                    continue
                stream = stack.enter_context(engine.regular(path, 1024).open("rb"))
                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ValueError(
                        "Save and close all CyrNava processes first"
                    ) from None
        yield


def verified(engine, root, active):
    """Verify retained releases too; no temporary active-pointer substitution."""
    engine.require(active.get("format") == 1, "Invalid release selection")
    name = engine.member_name(active.get("release", ""))
    engine.require(
        re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9.]+)?-[0-9a-f]{16}", name),
        "Invalid release selection",
    )
    engine.require((root / "releases" / name).is_dir(), "Retained release missing")
    release = engine.private_directory(root / "releases" / name)
    engine.require(
        engine.digest(engine.regular(release / "installed.json"))
        == active.get("receipt_sha256"),
        "Retained receipt changed",
    )
    receipt = engine.load(release / "installed.json")
    manifest = engine.validate_manifest(engine.load(release / "manifest.json"))
    engine.require(
        receipt["root"] == str(root)
        and receipt["release"] == name
        and receipt["manifest_sha256"] == engine.digest(release / "manifest.json"),
        "Retained deployment identity changed",
    )
    for relative, info in manifest["files"].items():
        engine.require(
            engine.digest(engine.regular(release / relative)) == info["sha256"],
            "Retained application changed",
        )
    engine.require(receipt["provider_files"], "Provider inventory missing")
    for relative, checksum in receipt["provider_files"].items():
        engine.member_name(relative)
        engine.require(
            relative.startswith(".venv/")
            and engine.digest(engine.regular(release / relative)) == checksum,
            "Retained dependency changed",
        )
    return release, receipt, manifest


# Reviewed source contract and shipped application inventory for each side.
# Never regenerate these from a supplied installation or update archive.
FF027_PAIR = (
    (
        "0.1.0",
        "3d0d569b1836d7bc8c1327166bc06e910ebd55297b03970e76e0e5f7a395b78e",
        "629a520d4d0b78b7304a1c5ca07584ea894e6d3ce4ef48d761df37116cc46290",
    ),
    (
        "0.1.1",
        "619b4eeddd3682b4c3a226a9a96ac73df1c89fddd35253990f6994c7fe1870fa",
        "a1a262424e60c4ad7c1674e4bc2ced1c1d36a0eb4a6bd9515e9bc3cd9a42ac99",
    ),
)
IDENTITY_RELEASE = (
    "0.1.2",
    "9c1926af31c715152b77fc8cc0cdd115a95ba335f46eb686b37501d25ca98975",
    "6cc4de1cab4aef8a190bf458d3756d27b9c9a5e26282b840f3e6a29ef2a358a1",
)
DISPLAY_RELEASE = (
    "0.1.3",
    "639310380b3ea2fa0ccdba652a064cc35ca3b5c71bf52a32c5ed97a23621ec26",
    "23bf158acf93e9e7e8f3a983094ab08d7981fa87b36f7d4802b4392e0689ee75",
)
FOLDER_RELEASE = (
    "0.1.4",
    "f51570f78e0b5b4d00e46dac02ded021754e1c5b90a19ec0ed9cf4e081bb33b4",
    "3f171e04fea9b4a826790b6f3003f3369bd0ac0ef99b7d858d74834b412f050f",
)
IDENTITY = "application/desktop/native/build_identity.py"


def source_binding(manifest):
    def pin(value):
        data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(data).hexdigest()

    # build_identity is generated differently for candidate and stable.
    # Compare it byte-for-byte below. Frontend source is in source_contract.
    application = {
        name: info
        for name, info in manifest["files"].items()
        if name.startswith("application/")
        and name != IDENTITY
        and not name.startswith("application/frontend/dist/")
    }
    return (
        manifest.get("version"),
        pin(manifest.get("source_contract")),
        pin(application),
    )


def compatible(engine, old, new):
    """Bind both application inventories, version, and storage contracts."""
    transition = old.get("maintenance") == LEGACY and new.get("maintenance") == CONTRACT
    if transition:
        engine.require(
            old.get("installation_mode") == "source-online"
            and source_binding(old) == DISPLAY_RELEASE
            and source_binding(new) == FOLDER_RELEASE
            and old.get("apparmor") == engine.APPARMOR_CONTRACT,
            "Only the reviewed schema-5 v0.1.3 to schema-6 transition is supported",
        )
    engine.require(
        new.get("maintenance") == CONTRACT
        or (old.get("maintenance") == new.get("maintenance") == LEGACY),
        "Unsupported maintenance contract",
    )
    engine.require(
        old["app_id"] == new["app_id"]
        and old["kind"] == new["kind"]
        and old["target"] == new["target"]
        and old.get("apparmor") == new.get("apparmor")
        and old.get("n1_receipt_sha256") == new.get("n1_receipt_sha256"),
        "Update changed deployment or security identity",
    )
    source_mode = old.get("installation_mode") == "source-online"
    engine.require(
        source_mode == (new.get("installation_mode") == "source-online"),
        "Installation trust-mode transition requires separate review",
    )
    reviewed = False
    if source_mode:
        if old.get("source_contract") != new.get("source_contract"):
            pair = (source_binding(old), source_binding(new))
            engine.require(
                IDENTITY in old["files"]
                and (
                    transition
                    or (
                        old.get("maintenance") == new.get("maintenance") == LEGACY
                        and (
                            pair == FF027_PAIR
                            or (pair[0] in FF027_PAIR and pair[1] == IDENTITY_RELEASE)
                            or pair == (IDENTITY_RELEASE, DISPLAY_RELEASE)
                        )
                    )
                ),
                "Unreviewed source inputs for this update",
            )
            reviewed = True
        engine.require(
            old.get("source_contract", {}).get("format") == 1
            and all(
                engine.hash_string(old["source_contract"].get(k + "_sha256"))
                for k in ("application", "frontend", "runtime", "bootstrap")
            ),
            "Source update changed application, frontend, runtime or bootstrap inputs",
        )
    for name, info in old["files"].items():
        if reviewed and name.startswith("application/") and name != IDENTITY:
            # Both complete inventories are already pinned above.
            continue
        if source_mode and name.startswith("application/frontend/dist/"):
            # Only locally generated output may vary. Reviewed source/lock inputs
            # must match above; backend/storage/bootstrap equality stays strict.
            continue
        if name.startswith("application/") or name in {
            "requirements.lock",
            "dependencies.json",
            "launch.py",
            "cyrnava-native",
            "apparmor_support.py",
            "system_schemas.py",
        }:
            engine.require(
                new["files"].get(name) == info, "Unsupported data/Qt/bootstrap change"
            )


def inspect_profile(engine, release, profile, output, *options):
    """Run unchanged domain auditors in the verified target environment, no GUI."""
    helper = Path(__file__).with_name("native_profile_check.py")
    engine.require(helper.is_file(), "Verified profile auditor missing")
    print("N3: read-only stopped-profile audit", flush=True)
    with (output.with_suffix(".private.log")).open("xb") as log:
        try:
            subprocess.run(
                [
                    release / ".venv/bin/python",
                    "-B",
                    "-I",
                    helper,
                    "--application",
                    release / "application",
                    "--profile",
                    profile,
                    "--output",
                    output,
                    *options,
                ],
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                timeout=120,
                check=True,
                env=dict(
                    os.environ, PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(release / "tmp")
                ),
            )
        except subprocess.SubprocessError as error:
            raise ValueError(
                "Operation failed: stopped-profile-audit; retain private log"
            ) from error
    record = engine.load(output)
    engine.require(record.get("status") == "PASS", "Stopped profile validation failed")
    return record


def copy_inventory(engine, profile, before, copy):
    copy.mkdir(mode=0o700)
    for name in before["directories"]:
        (copy / name).mkdir(parents=True, mode=0o700, exist_ok=True)
    for name in before["files"]:
        target = copy / name
        with (
            engine.regular(profile / name).open("rb") as src,
            target.open("xb") as dst,
        ):
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        target.chmod(0o600)
    engine.require(
        inventory(engine, copy) == before, "Profile checkpoint verification failed"
    )
    for directory, _, _ in os.walk(copy, topdown=False):
        engine.sync_directory(Path(directory))


def state_base(engine, root, app_id, disposable):
    state = (
        root / "client/state"
        if disposable
        else Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    )
    engine.require(state.is_absolute(), "Absolute state directory required")
    return engine.checked_path(state / app_id)


def drive_binding(engine, root, profile, disposable):
    base = state_base(
        engine, root, engine.CANDIDATE_ID if disposable else engine.APP_ID, disposable
    )
    drive = engine.checked_path(base / "drive")
    pairs = profile / "drive-pairs"
    if pairs.exists():
        for pin in pairs.iterdir():
            engine.require(
                re.fullmatch(r"[0-9a-f]{64}\.json", pin.name)
                and pin.is_file()
                and (drive / pin.name).is_file(),
                "Drive pairing or export state missing. Verify the state location before proceeding.",
            )
    return {
        "path": str(drive),
        "hash": digest_inventory(engine, drive) if drive.exists() else None,
    }


def verify_drive(engine, root, profile, disposable, journal):
    if "drive_binding" in journal:
        engine.require(
            drive_binding(engine, root, profile, disposable)
            == journal["drive_binding"],
            "Drive state changed. Preserve both copies for review.",
        )


def publication_backup(
    engine,
    root,
    profile,
    before,
    release,
    desktop,
    app_id,
    identifier,
    *,
    disposable=False,
):
    """Make a private copy while holding the installation and profile locks."""
    state = state_base(engine, root, app_id, disposable)
    drive = engine.checked_path(state / "drive")
    base = (
        engine.checked_path(root.parent / (root.name + "-recovery"))
        if disposable
        else state
    )
    for data in (profile, root, drive):
        engine.require(
            not (base / "backups").is_relative_to(data)
            and not data.is_relative_to(base / "backups"),
            "Backup must be separate from live data",
        )
    remote = inventory(engine, drive)
    parent = engine.private_directory(base / "backups")
    engine.require(
        shutil.disk_usage(parent).free
        >= before["bytes"] + remote["bytes"] + engine.HEADROOM,
        "Insufficient space for verified stopped backup",
    )
    dest = parent / identifier
    dest.mkdir(mode=0o700)
    print("N3: preserving private backup at", dest, flush=True)
    for name, path, snapshot in (("native", profile, before), ("drive", drive, remote)):
        if snapshot["exists"]:
            copy_inventory(engine, path, snapshot, dest / name)
        engine.require(
            inventory(engine, path) == snapshot, "Data changed during backup"
        )
    for path in (
        root / "current.json",
        release / "installed.json",
        release / "manifest.json",
        desktop,
    ):
        copy = dest / path.name
        engine.atomic(copy, engine.regular(path).read_bytes())
        engine.require(
            engine.digest(path) == engine.digest(copy), "Backup metadata mismatch"
        )
    engine.durable(dest / "verified.json", {"native": before, "drive": remote})
    engine.sync_directory(dest)
    engine.sync_directory(parent)
    print("N3: verified complete stopped backup", flush=True)
    return dest, drive, remote


def checkpoint(engine, root, profile, before, identifier):
    parent = engine.private_directory(root / "checkpoints")
    destination = parent / identifier
    destination.mkdir(mode=0o700)
    if before["exists"]:
        copy = destination / "profile"
        copy_inventory(engine, profile, before, copy)
    engine.durable(destination / "manifest.json", before)
    engine.sync_directory(destination)
    engine.sync_directory(parent)
    return destination


def finish(engine, root, journal):
    """Keep the completed transaction and checkpoints; remove only its live marker."""
    target = root / ("completed-" + journal["id"] + ".json")
    engine.require(not target.exists(), "Completed transaction already present")
    os.replace(root / "transaction.json", target)
    engine.sync_directory(root)


def digest_inventory(engine, path):
    record = (
        inventory(engine, path)
        if path.is_dir()
        else engine.digest(engine.regular(path))
    )
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


def policy_check(engine, root, disposable):
    # --check reacquires the installation lock. Run it before taking our lock
    # and bind its result to the same verified selection inside the lock.
    pin = engine.digest(engine.regular(root / "current.json"))
    current = engine.load(root / "current.json")
    release, _, manifest = verified(engine, root, current)
    engine.installed(release)
    engine.require(
        manifest.get("apparmor") == engine.APPARMOR_CONTRACT,
        "Required native policy missing",
    )
    if not disposable:
        result = subprocess.run(
            [root / "cyrnava-native", "--check"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=120,
        )
        engine.require(
            result.returncode == 0,
            "Native AppArmor bootstrap check failed. Keep the installation unchanged.",
        )
    return pin


def read_pointer(engine, profile):
    path = profile / "active-workspace.json"
    if not path.exists():
        return "workspace"
    row = engine.load(engine.regular(path, 1024))
    name = row.get("workspace")
    engine.require(
        row == {"version": 1, "workspace": name}
        and type(row["version"]) is int
        and isinstance(name, str)
        and re.fullmatch(r"workspace|workspaces/[0-9a-f]{32}", name),
        "Invalid native workspace pointer",
    )
    return name


def browser_path(selection):
    return (
        "web-profile"
        if selection == "workspace"
        else "web-profile-" + Path(selection).name
    )


def preflight_workspace(engine, root, profile, before):
    source = read_pointer(engine, profile)
    for f in (
        profile / ".instance.lock",
        profile / source / ".engage.lock",
        profile / source / "engage.sqlite3",
    ):
        engine.require(
            f.is_file(), "Active workspace or lock missing. Review the stopped profile."
        )
    engine.require(
        (profile / browser_path(source)).is_dir(),
        "Active browser storage is missing. Check the profile.",
    )
    engine.require(
        profile.stat().st_dev == root.stat().st_dev,
        "Migration requires a single filesystem for staging and data",
    )
    engine.require(
        shutil.disk_usage(root).free >= before["bytes"] * 7 + engine.HEADROOM,
        "Insufficient migration staging space",
    )
    return source


def move_retained(engine, src, dst):
    engine.checked_path(src)
    engine.checked_path(dst)
    engine.require(
        src.exists() and not dst.exists(),
        "Unexpected retained path. Keep the journal for review.",
    )
    os.rename(src, dst)
    engine.sync_directory(src.parent)
    engine.sync_directory(dst.parent)


def prepare_generation(engine, root, profile, release, journal, audit, saved):
    source = read_pointer(engine, profile)
    engine.journal_checkpoint(root, journal, "staging-copy")
    stage = engine.private_directory(audit / "staged")
    record = inspect_profile(
        engine, release, saved / "profile", audit / "migration.json", "--stage", stage
    )
    target = record["target"]
    engine.require(
        record["source"] == source
        and re.fullmatch(r"workspaces/[0-9a-f]{32}", target)
        and engine.digest(stage / "workspace.cyrnava") == record["archive"],
        "Migration or portable backup verification failed",
    )
    engine.journal_checkpoint(root, journal, "staged-verified")
    incoming = engine.private_directory(audit / "incoming")
    engine.private_directory(incoming / "workspaces")
    move_retained(engine, stage / "workspace", incoming / target)
    browser = browser_path(target)
    old = saved / "profile" / browser_path(source)
    copy_inventory(engine, old, inventory(engine, old), incoming / browser)
    marker = "continuation-" + Path(target).name + ".json"
    engine.durable(incoming / marker, {"source": source})
    engine.atomic(incoming / "desktop.json", (profile / "desktop.json").read_bytes())
    engine.durable(
        incoming / "active-workspace.json", {"version": 1, "workspace": target}
    )
    inspect_profile(engine, release, incoming, audit / "detached.json")
    names = [
        target if (profile / "workspaces").exists() else "workspaces",
        browser,
        marker,
    ]
    engine.require(
        not any(
            (profile / name).exists()
            for name in [*names, "web-cache-" + Path(target).name]
        ),
        "Continuation already exists. Use explicit retained-release recovery.",
    )
    journal["parts"] = {
        name: digest_inventory(engine, incoming / name) for name in names
    }
    journal["target_workspace"] = target
    engine.journal_checkpoint(root, journal, "browser-verified")
    return target


def check_delta(engine, profile, journal, incoming):
    # Project the current state back to the exact initial inventory. Ignore
    # only known transaction entries after verifying their complete contents.
    before = journal["profile_inventory"]
    live = inventory(engine, profile)
    target = journal["target_workspace"]
    parts = journal.get("parts", {})
    if parts:
        engine.require(
            re.fullmatch(r"workspaces/[0-9a-f]{32}", target)
            and set(parts)
            == {
                target if "workspaces" in before["directories"] else "workspaces",
                browser_path(target),
                "continuation-" + Path(target).name + ".json",
            },
            "Invalid generation journal",
        )
    for name, expected in parts.items():
        here = profile / name
        there = incoming / name
        engine.require(
            here.exists() != there.exists()
            and digest_inventory(engine, here if here.exists() else there) == expected,
            "Staged workspace changed. Preserve both generations for review.",
        )
        if here.exists():
            prefix = name + "/"
            live["directories"] = [
                d for d in live["directories"] if d != name and not d.startswith(prefix)
            ]
            for key in list(live["files"]):
                if key == name or key.startswith(prefix):
                    live["bytes"] -= live["files"].pop(key)["bytes"]
    pointer = "active-workspace.json"
    if read_pointer(engine, profile) == target:
        engine.require(
            engine.digest(profile / pointer) == journal["pointer_hash"],
            "Workspace pointer changed",
        )
        live["bytes"] -= live["files"].pop(pointer)["bytes"]
        if pointer in before["files"]:
            live["files"][pointer] = before["files"][pointer]
            live["bytes"] += before["files"][pointer]["bytes"]
    engine.require(
        live == before, "Unexplained profile changes. Preserve the journal for review."
    )


def select_workspace(engine, root, profile, journal, audit, runtime, schema):
    incoming = engine.private_directory(audit / "incoming")
    target = journal["target_workspace"]
    pointer = "active-workspace.json"
    engine.durable(incoming / pointer, {"version": 1, "workspace": target})
    journal["pointer_hash"] = engine.digest(incoming / pointer)
    projected = inventory(engine, incoming)
    initial = journal["profile_inventory"]
    engine.require(
        initial["bytes"] + projected["bytes"] <= MAX_PROFILE
        and len(initial["files"]) + len(projected["files"]) <= MAX_FILES,
        "Combined generation exceeds checkpoint capacity",
    )
    engine.journal_checkpoint(root, journal, "workspace-prepared")
    check_delta(engine, profile, journal, incoming)
    for name in journal.get("parts", {}):
        move_retained(engine, incoming / name, profile / name)
        engine.journal_checkpoint(
            root, journal, "publishing-" + name.split("-")[0].split("/")[0]
        )
    os.replace(incoming / pointer, profile / pointer)
    engine.sync_directory(profile)
    engine.sync_directory(incoming)
    engine.journal_checkpoint(root, journal, "workspace-selected")
    inspect_profile(
        engine, runtime, profile, audit / "selected.json", "--expected", str(schema)
    )
    check_delta(engine, profile, journal, incoming)


def restore_workspace(engine, root, profile, journal):
    audit = engine.checked_path(root / "maintenance" / journal["id"])
    incoming = audit / "incoming"
    check_delta(engine, profile, journal, incoming)
    pointer = "active-workspace.json"
    saved = root / "checkpoints" / journal["id"] / "profile"
    engine.require(
        inventory(engine, saved) == journal["profile_inventory"],
        "Checkpoint changed. Recovery stopped.",
    )
    if read_pointer(engine, profile) == journal["target_workspace"]:
        if (saved / pointer).exists():
            engine.atomic(
                audit / "restore-pointer.json", (saved / pointer).read_bytes()
            )
            os.replace(audit / "restore-pointer.json", profile / pointer)
            engine.sync_directory(profile)
            engine.sync_directory(audit)
        else:
            move_retained(engine, profile / pointer, audit / "recovered-pointer.json")
    for name in journal.get("parts", {}):
        if (profile / name).exists():
            move_retained(engine, profile / name, incoming / name)
    engine.require(
        inventory(engine, profile) == journal["profile_inventory"],
        "Profile recovery incomplete",
    )


def update(
    engine,
    archive,
    manifest_path,
    root,
    *,
    disposable=False,
    candidate_sha256=None,
    signature=None,
    key=None,
    fingerprint=None,
    reinstall=False,
    _source_context=None,
):
    engine.host_supported()
    root = engine.checked_path(root)
    profile, applications = engine.deployment_paths(root, disposable)
    manifest_pin = engine.digest(engine.regular(manifest_path))
    new = engine.validate_manifest(engine.load(manifest_path))
    engine.require(
        (new.get("installation_mode") == "source-online")
        == (_source_context is not None),
        "Source-online update requires the explicit source entry point",
    )
    if _source_context is not None:
        engine.validate_source_context(_source_context, archive, manifest_path)
    migrating = (
        not reinstall
        and _source_context is not None
        and source_binding(new) == FOLDER_RELEASE
    )
    prechecked = policy_check(engine, root, disposable) if migrating else None
    with engine.installation_lock(root), stopped(engine, profile):
        engine.require(
            not (root / "transaction.json").exists(),
            "Interrupted transaction retained; recover first",
        )
        active = engine.load(root / "current.json")
        old_release, old_receipt, old = verified(engine, root, active)
        engine.installed(old_release)
        engine.require(
            old_receipt["profile"] == str(profile), "Data-root identity changed"
        )
        compatible(engine, old, new)
        if migrating and old.get("maintenance") == CONTRACT:
            raise ValueError(
                "Already installed. Use the verified distribution check or an explicit exact-artifact reinstall."
            )
        if migrating:
            engine.require(
                engine.digest(root / "current.json") == prechecked
                and old.get("maintenance") == LEGACY,
                "Installation changed after preflight",
            )
        engine.require(
            migrating
            or old.get("maintenance") != LEGACY
            or new.get("maintenance") != CONTRACT,
            "Schema changes require the verified migration transaction",
        )
        for helper in ("native_operations.py", "native_profile_check.py"):
            engine.require(
                helper in new["files"]
                and engine.digest(Path(__file__).with_name(helper))
                == new["files"][helper]["sha256"],
                "Maintenance helper differs from authenticated manifest",
            )
        engine.require(
            new["kind"] == ("candidate" if disposable else "release"),
            "Deployment kind mismatch",
        )
        if _source_context is not None:
            engine.require(
                old_receipt["trust"].get("mode") == "source-online-reviewed-code",
                "Source updates cannot silently replace signed/archive trust",
            )
            trust = engine.validate_source_context(
                _source_context, archive, manifest_path
            )
        elif disposable:
            engine.require(
                engine.hash_string(candidate_sha256)
                and engine.digest(manifest_path) == candidate_sha256,
                "Explicit reviewed candidate manifest checksum required",
            )
            trust = {
                "mode": "disposable-checksum-only",
                "production_signature": "NOT VERIFIED",
            }
        else:
            engine.require(
                signature and key and fingerprint, "Owner-trusted signature required"
            )
            engine.require(
                old_receipt["trust"].get("primary") == fingerprint,
                "Signing key transition requires separate trust approval",
            )
            trust = engine.verify_signature(
                manifest_path, signature, key, fingerprint, root
            )
        engine.require(
            engine.digest(manifest_path) == manifest_pin
            and engine.load(manifest_path) == new,
            "Manifest changed during authentication",
        )
        same = engine.digest(manifest_path) == old_receipt["manifest_sha256"]
        engine.require(
            same
            if reinstall
            else version_key(new["version"]) > version_key(old["version"]),
            "Use explicit same-artifact reinstall; downgrade or changed same-version update refused",
        )
        engine.require(
            not reinstall or same, "Reinstall requires the exact installed artifact"
        )
        engine.require(
            engine.digest(engine.regular(archive, engine.MAX_ARCHIVE))
            == new["archive_sha256"],
            "Archive checksum mismatch",
        )
        before = inventory(engine, profile)
        required = (
            (0 if reinstall else new["expanded_bytes"] * 4)
            + before["bytes"] * 2
            + engine.HEADROOM
        )
        engine.require(
            shutil.disk_usage(root).free >= required,
            "Insufficient update/checkpoint headroom",
        )
        identifier = uuid.uuid4().hex
        desktop = applications / (new["app_id"] + ".desktop")
        expected_desktop = (
            old_receipt.get("desktop_sha256")
            or hashlib.sha256(
                engine.desktop_entry(
                    old_release, old["app_id"], disposable, native="apparmor" in old
                )
            ).hexdigest()
        )
        engine.require(
            engine.digest(engine.regular(desktop)) == expected_desktop,
            "Changed desktop entry preserved",
        )
        audit = engine.private_directory(root / "maintenance") / identifier
        audit.mkdir(mode=0o700)
        if migrating:
            preflight_workspace(engine, root, profile, before)
            inspect_profile(
                engine, old_release, profile, audit / "before.json", "--expected", "5"
            )
        else:
            inspect_profile(engine, old_release, profile, audit / "before.json")
        journal = {
            "format": 3,
            "id": identifier,
            "operation": "reinstall" if reinstall else "update",
            "root": str(root),
            "before": active,
            "after": None,
            "profile": str(profile),
            "profile_inventory": before,
            "desktop": str(desktop),
            "desktop_sha256": expected_desktop,
        }
        if migrating:
            journal["transition"] = "5-to-6"
            journal["drive_binding"] = drive_binding(engine, root, profile, disposable)
            engine.journal_checkpoint(root, journal, "backup-start")
        backup = None
        if (
            _source_context is not None
            and (not disposable or migrating)
            and not reinstall
        ):
            backup = publication_backup(
                engine,
                root,
                profile,
                before,
                old_release,
                desktop,
                old["app_id"],
                identifier,
                disposable=disposable,
            )
            engine.require(
                shutil.disk_usage(root).free >= required,
                "Insufficient space after backup",
            )
        if migrating:
            verify_drive(engine, root, profile, disposable, journal)
            engine.journal_checkpoint(root, journal, "backup-verified")
        engine.journal_checkpoint(root, journal, "preparing-checkpoint")
        saved = checkpoint(engine, root, profile, before, identifier)
        journal["checkpoint"] = str(saved)
        engine.journal_checkpoint(root, journal, "checkpoint-verified")
        if reinstall:
            journal["after"] = active
            engine.journal_checkpoint(root, journal, "verified-reinstall")
        else:
            release = (
                root / "releases" / (new["version"] + "-" + new["archive_sha256"][:16])
            )
            engine.require(
                not release.exists(),
                "Existing version retained; explicit recovery required",
            )
            if migrating:
                journal["installing"] = release.name
                engine.journal_checkpoint(root, journal, "installing-release")
            release.mkdir(mode=0o700)
            engine.extract(archive, release, new)
            engine.atomic(
                release / "manifest.json", engine.regular(manifest_path).read_bytes()
            )
            engine.require(
                engine.digest(release / "manifest.json") == manifest_pin,
                "Manifest changed during staging",
            )
            (release / "tmp").mkdir(mode=0o700)
            providers = (
                engine.setup_source_environment(release)
                if _source_context is not None
                else engine.setup_environment(release)
            )
            engine.run_operation(
                release,
                "synthetic-backend",
                [
                    release / ".venv/bin/python",
                    "-B",
                    "-I",
                    release / "backend_check.py",
                    release,
                ],
                timeout=90,
            )
            engine.require(
                engine.load(release / "backend-check.json").get("status") == "PASS",
                "Synthetic security/data check failed",
            )
            if migrating:
                engine.journal_checkpoint(root, journal, "release-installed")
                prepare_generation(
                    engine, root, profile, release, journal, audit, saved
                )
            else:
                inspect_profile(engine, release, profile, audit / "target.json")
            engine.require(
                inventory(engine, profile) == before,
                "Profile changed while staging; no activation",
            )
            if backup:
                dest, drive, remote = backup
                engine.require(
                    inventory(engine, drive)
                    == inventory(engine, dest / "drive")
                    == remote
                    and inventory(engine, dest / "native") == before,
                    "Backup or Drive state changed while staging. Stop for review.",
                )
            if migrating:
                engine.require(
                    inventory(engine, saved / "profile") == before,
                    "Verified checkpoint changed. Preserve the transaction.",
                )
                verify_drive(engine, root, profile, disposable, journal)
            receipt = {
                "format": 1,
                "root": str(root),
                "release": release.name,
                "manifest_sha256": engine.digest(release / "manifest.json"),
                "profile": str(profile),
                "trust": trust,
                "provider_files": providers["provider_files"],
                "desktop_sha256": expected_desktop,
                "previous": active,
            }
            if migrating:
                receipt["continuation"] = {
                    "5": read_pointer(engine, profile),
                    "6": journal["target_workspace"],
                }
            engine.durable(release / "installed.json", receipt)
            engine.sync_directory(root / "releases")
            journal["after"] = {
                "format": 1,
                "release": release.name,
                "receipt_sha256": engine.digest(release / "installed.json"),
            }
            engine.journal_checkpoint(root, journal, "verified")
            if migrating:
                verified(engine, root, journal["after"])
                select_workspace(engine, root, profile, journal, audit, release, 6)
                engine.require(
                    inventory(engine, drive) == remote
                    and inventory(engine, saved / "profile") == before,
                    "Recovery state changed. Preserve the transaction.",
                )
            engine.durable(
                root / "current.json", dict(journal["after"], previous=active)
            )
        engine.journal_checkpoint(root, journal, "activated")
        verify_drive(engine, root, profile, disposable, journal)
        finish(engine, root, journal)
        return {
            "status": "PASS",
            "scope": "N3 stopped-client " + journal["operation"],
            "release": journal["after"]["release"],
            "checkpoint": str(saved),
            "profile_bytes_unchanged": not migrating,
            "original_workspace_preserved": True,
            "portable_backup": str(audit / "staged/workspace.cyrnava")
            if migrating
            else None,
            "native_GUI": "NOT EXECUTED",
            "previous_release_retained": True,
            "private_backup": str(backup[0]) if backup else None,
            "host_policy_changed": False,
        }


def recover(engine, root, *, disposable=False):
    root = engine.checked_path(root)
    profile, _ = engine.deployment_paths(root, disposable)
    with engine.installation_lock(root), stopped(engine, profile):
        journal = engine.load(root / "transaction.json", limit=32 * 1024**2)
        engine.require(
            journal.get("format") == 3 and journal["root"] == str(root),
            "Wrong maintenance journal",
        )
        engine.require(
            journal["operation"]
            in {"update", "reinstall", "rollback", "uninstall", "restore-installation"},
            "Unsupported recovery operation",
        )
        if journal["operation"] in {"uninstall", "restore-installation"}:
            engine.require(
                inventory(engine, profile) == journal["profile_inventory"],
                "Data changed; automatic recovery refused",
            )
            apply_targets(
                engine, root, disposable, journal["targets"], direction="before"
            )
            engine.journal_checkpoint(root, journal, "recovered")
            finish(engine, root, journal)
            return {
                "status": "PASS",
                "scope": "N3 registration transaction recovery",
                "profile_unchanged": True,
            }
        before = journal["before"]
        if journal.get("transition") or "target_workspace" in journal:
            engine.require(
                journal.get("profile") == str(profile) and "drive_binding" in journal,
                "Wrong migration profile. Preserve the journal.",
            )
        verified(engine, root, before)
        engine.require(
            re.fullmatch(r"[0-9a-f]{32}", journal["id"]),
            "Invalid transaction identifier",
        )
        if "target_workspace" not in journal:
            engine.require(
                inventory(engine, profile) == journal["profile_inventory"],
                "Data changed; automatic binary recovery refused",
            )
        current = engine.load(root / "current.json")
        engine.require(
            {k: current.get(k) for k in ("format", "release", "receipt_sha256")}
            in [
                {k: s.get(k) for k in ("format", "release", "receipt_sha256")}
                for s in (before, journal.get("after"))
                if s
            ],
            "Changed selection preserved",
        )
        verify_drive(engine, root, profile, disposable, journal)
        if "target_workspace" in journal:
            restore_workspace(engine, root, profile, journal)
        engine.durable(root / "current.json", before)
        if "installing" in journal:
            name = journal["installing"]
            engine.require(
                re.fullmatch(r"0\.1\.4-[0-9a-f]{16}", name)
                and before["release"].startswith("0.1.3-")
                and journal.get("transition") == "5-to-6",
                "Unexpected staged release. Manual review required.",
            )
            staged = root / "releases" / name
            if staged.exists():
                move_retained(
                    engine,
                    staged,
                    root / "maintenance" / journal["id"] / "interrupted-release",
                )
        journal["recovery"] = "previous-selection-restored-with-unchanged-data"
        engine.journal_checkpoint(root, journal, "recovered")
        finish(engine, root, journal)
        return {
            "status": "PASS",
            "scope": "N3 interrupted activation recovery",
            "profile_unchanged": True,
            "staged_release_and_checkpoint": "RETAINED",
        }


def encoded(data):
    return base64.b64encode(data).decode() if data is not None else None


def apply_targets(engine, root, disposable, targets, *, direction):
    """Validate the entire exact activation set before any change; no tree deletion."""
    _, applications = engine.deployment_paths(root, disposable)
    allowed = {
        root / n
        for n in (
            "current.json",
            "launch.py",
            "cyrnava-native",
            "apparmor-profile",
            "uninstalled.json",
        )
    }
    allowed.add(
        applications
        / ((engine.CANDIDATE_ID if disposable else engine.APP_ID) + ".desktop")
    )
    engine.require(len(targets) <= len(allowed), "Unexpected activation target count")
    paths = set()
    for target in targets:
        path = engine.checked_path(Path(target["path"]))
        engine.require(
            path in allowed and path not in paths, "Unexpected activation target"
        )
        paths.add(path)
        current = engine.regular(path).read_bytes() if path.exists() else None
        engine.require(
            encoded(current) in (target["before"], target["after"]),
            "Changed activation target preserved",
        )
        engine.require(
            target["mode"] in {0o600, 0o644, 0o700}, "Unsafe activation permissions"
        )
    for target in targets:
        path = Path(target["path"])
        current = engine.regular(path).read_bytes() if path.exists() else None
        engine.require(
            encoded(current) in (target["before"], target["after"]),
            "Activation target changed during transaction; preserved",
        )
        wanted = target[direction]
        if wanted is None:
            if path.exists():
                path.unlink()
                engine.sync_directory(path.parent)
        else:
            data = base64.b64decode(wanted, validate=True)
            engine.atomic(path, data, target["mode"])


def uninstall(engine, root, *, disposable=False):
    """Remove exact launch/desktop activation; retain version payloads and all data.

    Retaining payloads is deliberate: explicit reinstall can reuse verified bytes
    without a network/signing operation. No implicit purge or disk-reclaim claim.
    """
    engine.host_supported()
    root = engine.checked_path(root)
    profile, applications = engine.deployment_paths(root, disposable)
    with engine.installation_lock(root), stopped(engine, profile):
        engine.require(
            not (root / "transaction.json").exists(),
            "Interrupted transaction retained; recover first",
        )
        engine.require(
            not (root / "uninstalled.json").exists(),
            "Existing uninstall record preserved",
        )
        active = engine.load(root / "current.json")
        release, receipt, manifest = verified(engine, root, active)
        engine.installed(release)
        engine.require(receipt["profile"] == str(profile), "Data-root identity changed")
        desktop = applications / (manifest["app_id"] + ".desktop")
        expected = (
            receipt.get("desktop_sha256")
            or hashlib.sha256(
                engine.desktop_entry(
                    release,
                    manifest["app_id"],
                    disposable,
                    native="apparmor" in manifest,
                )
            ).hexdigest()
        )
        engine.require(
            engine.digest(engine.regular(desktop)) == expected,
            "Changed desktop entry preserved",
        )
        before = inventory(engine, profile)
        engine.require(
            shutil.disk_usage(root).free >= before["bytes"] * 2 + engine.HEADROOM,
            "Insufficient checkpoint headroom",
        )
        targets = []
        for path in [
            desktop,
            root / "launch.py",
            *(
                [root / "cyrnava-native", root / "apparmor-profile"]
                if "apparmor" in manifest
                else []
            ),
            root / "current.json",
        ]:
            targets.append(
                {
                    "path": str(path),
                    "before": encoded(engine.regular(path).read_bytes()),
                    "after": None,
                    "mode": stat.S_IMODE(path.stat().st_mode),
                }
            )
        saved = {
            "format": 1,
            "active": active,
            "profile": str(profile),
            "profile_inventory": before,
            "targets": targets,
        }
        targets = [
            *targets,
            {
                "path": str(root / "uninstalled.json"),
                "before": None,
                "after": encoded(
                    (json.dumps(saved, sort_keys=True, indent=2) + "\n").encode()
                ),
                "mode": 0o600,
            },
        ]
        journal = {
            "format": 3,
            "id": uuid.uuid4().hex,
            "operation": "uninstall",
            "root": str(root),
            "profile_inventory": before,
            "targets": targets,
        }
        engine.journal_checkpoint(root, journal, "prepared-uninstall")
        checkpoint(engine, root, profile, before, journal["id"])
        apply_targets(engine, root, disposable, targets, direction="after")
        engine.journal_checkpoint(root, journal, "unregistered")
        finish(engine, root, journal)
        return {
            "status": "PASS",
            "scope": "N3 data-preserving uninstall",
            "program_activation": "REMOVED",
            "profile_backups_and_versions": "RETAINED",
            "host_policy": "UNCHANGED; separate exact removal only",
            "disk_reclaim_claimed": False,
        }


def restore_installation(engine, root, *, disposable=False, reuse_preserved_data=False):
    engine.host_supported()
    root = engine.checked_path(root)
    profile, _ = engine.deployment_paths(root, disposable)
    engine.require(reuse_preserved_data, "Explicit reuse of preserved data required")
    with engine.installation_lock(root), stopped(engine, profile):
        engine.require(
            not (root / "transaction.json").exists(),
            "Interrupted transaction retained; recover first",
        )
        saved = engine.load(root / "uninstalled.json", limit=32 * 1024**2)
        verified(engine, root, saved["active"])
        engine.require(
            saved["profile"] == str(profile)
            and inventory(engine, profile) == saved["profile_inventory"],
            "Preserved data changed; explicit recovery review required",
        )
        targets = [dict(t, before=None, after=t["before"]) for t in saved["targets"]]
        targets += [
            {
                "path": str(root / "uninstalled.json"),
                "before": encoded((root / "uninstalled.json").read_bytes()),
                "after": None,
                "mode": 0o600,
            }
        ]
        journal = {
            "format": 3,
            "id": uuid.uuid4().hex,
            "operation": "restore-installation",
            "root": str(root),
            "profile_inventory": saved["profile_inventory"],
            "targets": targets,
        }
        engine.journal_checkpoint(root, journal, "prepared-restore-installation")
        apply_targets(engine, root, disposable, targets, direction="after")
        engine.journal_checkpoint(root, journal, "restored-installation")
        finish(engine, root, journal)
        return {
            "status": "PASS",
            "scope": "N3 reinstall retained identical release",
            "profile_bytes_unchanged": True,
            "GUI": "NOT EXECUTED",
        }


def rollback(engine, root, *, disposable=False, select_preserved_workspace=False):
    """Never switch data generations by implication of a binary rollback."""
    engine.host_supported()
    root = engine.checked_path(root)
    profile, applications = engine.deployment_paths(root, disposable)
    prechecked = (
        policy_check(engine, root, disposable) if select_preserved_workspace else None
    )
    with engine.installation_lock(root), stopped(engine, profile):
        engine.require(
            not (root / "transaction.json").exists(),
            "Interrupted transaction retained; recover first",
        )
        current = engine.load(root / "current.json")
        release, _receipt, manifest = verified(engine, root, current)
        engine.installed(release)
        previous = current.get("previous")
        engine.require(
            isinstance(previous, dict), "No verified prior release selection"
        )
        retained, prior_receipt, old_manifest = verified(engine, root, previous)
        cross = {
            manifest.get("maintenance", {}).get("schema"),
            old_manifest.get("maintenance", {}).get("schema"),
        } == {5, 6}
        engine.require(
            cross == select_preserved_workspace,
            "Different database schemas. Review both generations and explicitly select the preserved workspace. Newer edits will not follow.",
        )
        # A second explicit rollback may select the retained newer binary.
        if manifest.get("installation_mode") == "source-online" and version_key(
            manifest["version"]
        ) < version_key(old_manifest["version"]):
            compatible(engine, manifest, old_manifest)
        elif manifest.get("maintenance") in (CONTRACT, LEGACY):
            compatible(engine, old_manifest, manifest)
        else:
            compatible(engine, manifest, old_manifest)
        before = inventory(engine, profile)
        engine.require(
            shutil.disk_usage(root).free >= before["bytes"] * 2 + engine.HEADROOM,
            "Insufficient rollback checkpoint headroom",
        )
        identifier = uuid.uuid4().hex
        audit = engine.private_directory(root / "maintenance") / identifier
        audit.mkdir(mode=0o700)
        if cross:
            runtime = release if manifest["maintenance"] == CONTRACT else retained
            receipt = _receipt if runtime == release else prior_receipt
            engine.require(
                engine.digest(root / "current.json") == prechecked
                and prior_receipt["profile"] == _receipt["profile"] == str(profile)
                and prior_receipt["trust"]["mode"]
                == _receipt["trust"]["mode"]
                == "source-online-reviewed-code"
                and receipt.get("continuation") is not None,
                "Unverified workspace continuation",
            )
            pair = receipt["continuation"]
            source = pair[str(manifest["maintenance"]["schema"])]
            target = pair[str(old_manifest["maintenance"]["schema"])]
            engine.require(
                read_pointer(engine, profile) == source
                and isinstance(target, str)
                and re.fullmatch(r"workspace|workspaces/[0-9a-f]{32}", target)
                and (profile / browser_path(target)).is_dir(),
                "Select the exact retained workspace pair before rollback",
            )
            desktop = applications / (manifest["app_id"] + ".desktop")
            engine.require(
                engine.digest(engine.regular(desktop)) == receipt["desktop_sha256"],
                "Changed desktop entry preserved",
            )
            inspect_profile(
                engine,
                runtime,
                profile,
                audit / "before.json",
                "--expected",
                str(manifest["maintenance"]["schema"]),
            )
            drive_guard = drive_binding(engine, root, profile, disposable)
            pair_backup = publication_backup(
                engine,
                root,
                profile,
                before,
                release,
                desktop,
                manifest["app_id"],
                identifier,
                disposable=disposable,
            )
        else:
            inspect_profile(engine, release, profile, audit / "before.json")
        journal = {
            "format": 3,
            "id": identifier,
            "operation": "rollback",
            "root": str(root),
            "profile": str(profile),
            "before": current,
            "after": previous,
            "profile_inventory": before,
        }
        engine.journal_checkpoint(root, journal, "preparing-checkpoint")
        saved = checkpoint(engine, root, profile, before, identifier)
        journal["checkpoint"] = str(saved)
        engine.journal_checkpoint(root, journal, "verified")
        engine.require(
            inventory(engine, profile) == before, "Data changed before rollback"
        )
        selection = {k: previous[k] for k in ("format", "release", "receipt_sha256")}
        selection["previous"] = {
            k: current[k] for k in ("format", "release", "receipt_sha256")
        }
        if cross:
            journal["target_workspace"] = target
            journal["drive_binding"] = drive_guard
            verify_drive(engine, root, profile, disposable, journal)
            engine.require(
                inventory(engine, pair_backup[0] / "native") == before
                and inventory(engine, pair_backup[0] / "drive") == pair_backup[2],
                "Backup changed",
            )
            select_workspace(
                engine,
                root,
                profile,
                journal,
                audit,
                runtime,
                old_manifest["maintenance"]["schema"],
            )
        verify_drive(engine, root, profile, disposable, journal)
        engine.durable(root / "current.json", selection)
        engine.journal_checkpoint(root, journal, "activated")
        finish(engine, root, journal)
        return {
            "status": "PASS",
            "scope": "Explicit retained application and workspace selection. Edits remain in their respective generations."
            if cross
            else "N3 compatible binary rollback only",
            "profile_bytes_unchanged": not cross,
            "database_rollback": "NOT PERFORMED",
            "GUI": "NOT EXECUTED",
            "checkpoint": str(saved),
        }
