"""Offline migration faults with real SQLite, portable backup and pointer operations.

The test double supplies an already authenticated runtime. No dependency
download, desktop process or system policy is required for fault injection.
"""

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.migration import content_fingerprint, inspect
from tests.test_folder_templates import previous as schema_five


@pytest.fixture
def trial(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from desktop import install_engine as engine
    from desktop import native_operations as ops
    from desktop import native_profile_check as audit
    from desktop.native.storage import Profile, successor

    source, _, _, _ = schema_five.__wrapped__(tmp_path)
    root = tmp_path / "installation"
    profile = root / "client/profile"
    menu = root / "xdg/applications"
    menu.mkdir(parents=True)
    profile.mkdir(parents=True)
    shutil.copytree(source, profile / "workspace")
    app = engine.CANDIDATE_ID
    entry = menu / (app + ".desktop")
    entry.write_bytes(b"synthetic launcher")
    p = Profile(profile)
    p.remember_port(34422)
    (p.qt / "draft").write_bytes(b"synthetic unconfirmed edit")
    p.close()
    (profile / "workspace/.engage.lock").touch(mode=0o600)
    for path in [root, *root.rglob("*")]:
        path.chmod(0o700 if path.is_dir() else 0o600)
    before = ops.inventory(engine, profile)
    old = root / "releases" / ("0.1.3-" + "f" * 16)
    old.mkdir(mode=0o700, parents=True)
    receipt = {
        "profile": str(profile),
        "manifest_sha256": "a" * 64,
        "trust": {"mode": "source-online-reviewed-code"},
        "desktop_sha256": engine.digest(entry),
    }
    engine.durable(old / "installed.json", receipt)
    engine.durable(old / "manifest.json", {})
    initial = {
        "format": 1,
        "release": old.name,
        "receipt_sha256": engine.digest(old / "installed.json"),
    }
    engine.durable(root / "current.json", initial)
    archive = tmp_path / "fixture.zip"
    archive.write_bytes(b"synthetic")
    manifest_path = tmp_path / "manifest.json"
    files = {
        name: {"sha256": engine.digest(Path(ops.__file__).with_name(name))}
        for name in ("native_operations.py", "native_profile_check.py")
    }
    files[ops.IDENTITY] = {"sha256": "2" * 64}
    contract = {
        "format": 1,
        **{
            k + "_sha256": "1" * 64
            for k in ("application", "frontend", "runtime", "bootstrap")
        },
    }
    new = {
        "kind": "candidate",
        "app_id": app,
        "version": "0.1.4",
        "maintenance": ops.CONTRACT,
        "installation_mode": "source-online",
        "source_contract": contract,
        "target": "fixture",
        "apparmor": engine.APPARMOR_CONTRACT,
        "files": files,
        "expanded_bytes": 1,
        "archive_sha256": engine.digest(archive),
    }
    engine.durable(manifest_path, new)
    legacy = dict(
        new,
        version="0.1.3",
        maintenance=ops.LEGACY,
        source_contract=dict(contract, application_sha256="3" * 64),
    )
    monkeypatch.setattr(ops, "DISPLAY_RELEASE", ops.source_binding(legacy))
    monkeypatch.setattr(ops, "FOLDER_RELEASE", ops.source_binding(new))
    monkeypatch.setattr(engine, "deployment_paths", lambda *_: (profile, menu))
    monkeypatch.setattr(engine, "host_supported", lambda: None)
    monkeypatch.setattr(engine, "validate_manifest", lambda m: m)
    monkeypatch.setattr(engine, "validate_source_context", lambda *_: receipt["trust"])
    monkeypatch.setattr(engine, "installed", lambda *_: None)

    def verified(_engine, root, selection):
        path = root / "releases" / selection["release"]
        if path == old:
            return old, receipt, legacy
        return (
            path,
            engine.load(path / "installed.json"),
            engine.load(path / "manifest.json"),
        )

    monkeypatch.setattr(ops, "verified", verified)
    monkeypatch.setattr(engine, "extract", lambda *_: None)
    monkeypatch.setattr(
        engine, "setup_source_environment", lambda *_: {"provider_files": {}}
    )
    monkeypatch.setattr(
        engine,
        "run_operation",
        lambda release, *a, **kw: engine.durable(
            release / "backend-check.json", {"status": "PASS"}
        ),
    )

    def run_audit(_engine, _release, path, output, *args):
        if args and args[0] == "--stage":
            return audit.stage(tmp_path, path, args[1])
        return audit.check(tmp_path, path, int(args[1]) if args else None)

    monkeypatch.setattr(ops, "inspect_profile", run_audit)

    def update():
        return ops.update(
            engine, archive, manifest_path, root, disposable=True, _source_context=True
        )

    def recover():
        return ops.recover(engine, root, disposable=True)

    def unchanged():
        assert ops.inventory(engine, profile) == before
        assert engine.load(root / "current.json") == initial
        assert not (root / "transaction.json").exists()

    return SimpleNamespace(
        root=root,
        profile=profile,
        engine=engine,
        ops=ops,
        update=update,
        recover=recover,
        unchanged=unchanged,
        target=successor("workspace"),
        before=before,
    )


@pytest.mark.parametrize(
    "phase",
    [
        "backup-start",
        "backup-verified",
        "preparing-checkpoint",
        "checkpoint-verified",
        "installing-release",
        "release-installed",
        "staging-copy",
        "staged-verified",
        "browser-verified",
        "verified",
        "workspace-prepared",
        "publishing-workspaces",
        "publishing-web",
        "publishing-continuation",
        "workspace-selected",
        "activated",
    ],
)
def test_interrupted_pair(trial, phase, monkeypatch):
    checkpoint = trial.engine.journal_checkpoint

    def interrupt(root, journal, step):
        checkpoint(root, journal, step)
        if step == phase:
            raise InterruptedError(step)

    with monkeypatch.context() as patch:
        patch.setattr(trial.engine, "journal_checkpoint", interrupt)
        with pytest.raises(InterruptedError, match=phase):
            trial.update()
    assert (trial.root / "transaction.json").exists()
    trial.recover()
    trial.unchanged()
    with pytest.raises(FileNotFoundError):
        trial.recover()
    trial.unchanged()


def test_schema_pair_and_lost_continuation(trial):
    from desktop.native.storage import Profile

    result = trial.update()
    assert Path(result["portable_backup"]).is_file()
    original = trial.profile / "workspace"
    activated = trial.profile / trial.target
    assert inspect(original)["schema"] == 5 and inspect(activated)["schema"] == 6
    assert content_fingerprint(original) == content_fingerprint(activated)
    profile = Profile(trial.profile)
    assert profile.selection == trial.target and profile.export_selection == "workspace"
    assert (profile.qt / "draft").read_bytes() == b"synthetic unconfirmed edit"
    profile.selection = "workspaces/" + "f" * 32
    assert profile.export_selection == profile.selection
    profile.selection = trial.target
    assert profile.export_selection == "workspace"
    profile.close()
    marker = trial.profile / ("continuation-" + activated.name + ".json")
    marker.write_text('{"source":"workspaces/invalid"}')
    with pytest.raises(
        ValueError, match="Workspace pointer invalid; use backup and recovery"
    ):
        Profile(trial.profile)
    fallback = Profile(trial.profile, recovery=True)
    assert fallback.pointer_error
    pointer = trial.profile / "active-workspace.json"
    before = pointer.read_bytes()
    with pytest.raises(ValueError, match="continuation"):
        fallback.activate_workspace(trial.target)
    assert pointer.read_bytes() == before
    fallback.close()


@pytest.mark.parametrize(
    "fault", ["archive", "migration", "staged", "activation", "finalize"]
)
def test_fault_does_not_replace_saved_data(trial, monkeypatch, fault):
    from app import migration

    def fail(*args, **kwargs):
        raise InterruptedError(fault)

    with monkeypatch.context() as patch:
        if fault == "archive":
            patch.setattr(migration, "unpack", fail)
        elif fault == "migration":
            patch.setattr(migration.Database, "_upgrade_staged_v5", fail)
        elif fault == "staged":
            patch.setattr(migration, "verify_index", fail)
        elif fault == "activation":
            durable = trial.engine.durable

            def inject(path, value):
                if path.name == "current.json":
                    fail()
                durable(path, value)

            patch.setattr(trial.engine, "durable", inject)
        else:
            patch.setattr(trial.ops, "finish", fail)
        with pytest.raises(InterruptedError, match=fault):
            trial.update()
    trial.recover()
    trial.unchanged()


def test_combined_limit_checked_before_publication(trial, monkeypatch):
    real = trial.ops.select_workspace

    def limited(*args):
        with monkeypatch.context() as patch:
            patch.setattr(trial.ops, "MAX_FILES", len(trial.before["files"]) + 1)
            real(*args)

    monkeypatch.setattr(trial.ops, "select_workspace", limited)
    with pytest.raises(ValueError, match="capacity"):
        trial.update()
    assert not (trial.profile / trial.target).exists()
    trial.recover()
    trial.unchanged()


def test_refuse_lost_drive_state(trial):
    pair = trial.profile / "drive-pairs"
    pair.mkdir(mode=0o700)
    (pair / ("a" * 64 + ".json")).touch(mode=0o600)
    with pytest.raises(ValueError, match="Drive pairing"):
        trial.update()
    assert not (trial.root / "transaction.json").exists()


def test_recovery_refuses_unexplained_changes(trial, monkeypatch):
    def fail(*args):
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(trial.ops, "finish", fail)
        with pytest.raises(InterruptedError):
            trial.update()
    changed = trial.profile / trial.target / "assets" / "unexpected"
    changed.touch(mode=0o600)
    with pytest.raises(ValueError, match="changed"):
        trial.recover()
    assert changed.exists() and (trial.root / "transaction.json").exists()


def test_interruption_while_restoring_existing_pointer(trial, monkeypatch):
    e = trial.engine
    p = trial.profile / "active-workspace.json"
    e.durable(p, {"version": 1, "workspace": "workspace"})
    trial.before.update(trial.ops.inventory(e, trial.profile))

    def fail(*args):
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(trial.ops, "finish", fail)
        with pytest.raises(InterruptedError):
            trial.update()
    replace = trial.ops.os.replace

    def interrupt(src, dst):
        if Path(dst) == p:
            fail()
        replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(trial.ops.os, "replace", interrupt)
        with pytest.raises(InterruptedError):
            trial.recover()
    assert trial.ops.read_pointer(e, trial.profile) == trial.target
    trial.recover()
    trial.unchanged()


def test_recovery_refuses_changed_drive_inventory(trial, monkeypatch):
    def fail(*args):
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(trial.ops, "finish", fail)
        with pytest.raises(InterruptedError):
            trial.update()
    base = trial.root / "client/state" / trial.engine.CANDIDATE_ID / "drive"
    base.mkdir(mode=0o700, parents=True)
    changed = base / "changed.json"
    changed.touch(mode=0o600)
    with pytest.raises(ValueError, match="Drive state changed"):
        trial.recover()
    assert changed.exists() and (trial.root / "transaction.json").exists()


def test_historical_recovery_clones_without_redirecting_exports(trial):
    from desktop.native.storage import Profile

    trial.update()
    profile = Profile(trial.profile)
    snapshot = trial.ops.inventory(trial.engine, trial.profile / "workspace")
    profile.activate_workspace("workspace")
    assert profile.selection not in ("workspace", trial.target)
    assert profile.export_selection == profile.selection
    assert inspect(profile.data)["schema"] == 6
    assert trial.ops.inventory(trial.engine, trial.profile / "workspace") == snapshot
    profile.activate_workspace(trial.target)
    assert profile.export_selection == "workspace"
    profile.close()


def test_no_activation_if_checkpoint_is_changed(trial, monkeypatch):
    real = trial.ops.prepare_generation

    def change_copy(*args):
        result = real(*args)
        (args[-1] / "profile" / "desktop.json").write_text("{}")
        return result

    monkeypatch.setattr(trial.ops, "prepare_generation", change_copy)
    with pytest.raises(ValueError, match="checkpoint|[Rr]ecovery"):
        trial.update()
    assert trial.ops.read_pointer(trial.engine, trial.profile) == "workspace"
    assert (trial.root / "transaction.json").exists()


@pytest.mark.parametrize("phase", ["workspace-selected", "activated"])
@pytest.mark.parametrize("returning", [False, True])
def test_paired_rollback_interruption(trial, monkeypatch, phase, returning):
    e = trial.engine
    trial.update()

    def switch():
        trial.ops.rollback(
            e, trial.root, disposable=True, select_preserved_workspace=True
        )

    if returning:
        switch()
    before = trial.ops.inventory(e, trial.profile)
    active = e.load(trial.root / "current.json")
    checkpoint = e.journal_checkpoint

    def interrupt(root, journal, step):
        checkpoint(root, journal, step)
        if step == phase:
            raise InterruptedError(step)

    with monkeypatch.context() as patch:
        patch.setattr(e, "journal_checkpoint", interrupt)
        with pytest.raises(InterruptedError, match=phase):
            switch()
    assert e.load(trial.root / "transaction.json")["profile"] == str(trial.profile)
    trial.recover()
    assert e.load(trial.root / "current.json") == active
    assert trial.ops.inventory(e, trial.profile) == before
    switch()
    assert trial.ops.read_pointer(e, trial.profile) == (
        trial.target if returning else "workspace"
    )


def test_retained_legacy_name_conflict_releases_reader(trial):
    """A pending conflict response must not block a save in the migrated copy."""
    from app.database import Database, FolderConflict
    from app.folder_template_store import FolderTemplateStore

    original = Database(trial.profile / "workspace/engage.sqlite3")
    shelf = original.create_folder("Shelf", None)["id"]
    for _ in range(2):
        original.create_folder("Straße", shelf)
    trial.update()
    db = Database(trial.profile / trial.target / "engage.sqlite3")
    source = db.create_folder("Library", None)["id"]
    store = FolderTemplateStore(db)
    template = store.capture("Example", source, store.preview(source)["fingerprint"])
    with pytest.raises(FolderConflict) as pending:
        store.instantiate(template["id"], 1, "STRASSE", shelf, [])
    result = store.instantiate(template["id"], 1, "Available", None, [])
    assert result["created_folders"] == 1
    assert pending.value.__traceback__ is not None


def test_retained_capture_conflict_releases_reader(trial):
    """A rejected repeat capture must not hold up saves on the copied workspace."""
    from app.database import Database, FolderConflict
    from app.folder_template_store import FolderTemplateStore

    original = Database(trial.profile / "workspace/engage.sqlite3")
    source = original.create_folder("Library", None)["id"]
    trial.update()
    db = Database(trial.profile / trial.target / "engage.sqlite3")
    store = FolderTemplateStore(db)
    fingerprint = store.preview(source)["fingerprint"]
    for name in ("Alpha", "Beta"):
        store.capture(name, source, fingerprint)
    with pytest.raises(FolderConflict) as pending:
        store.capture("Alpha", source, fingerprint)
    assert db.create_folder("Available", None)["id"]
    assert pending.value.__traceback__ is not None
