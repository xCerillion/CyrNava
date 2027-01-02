"""Synthetic definition, schema transition and offline recovery tests."""

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from app import folder_templates as ft
from app import migration as m
from app.assets import AssetStore
from app.backup import BackupError, create_backup, restore_backup, validate_profile
from app.database import Database
from app.search import SearchIndexError, verify_index
from app.search_index import rebuild
from app.templates import TemplateStore
from tests.test_backup import profile as populated
from tests.test_migration import fingerprint


def definition(*names):
    return json.dumps(
        {
            "version": 1,
            "nodes": [
                {"name": name, "parent": None if i == 0 else 0}
                for i, name in enumerate(names)
            ],
        },
        ensure_ascii=False,
    )


TREE = definition("Library", "Café", "日本語")


@pytest.fixture
def previous(tmp_path):
    source, db, note, asset = populated.__wrapped__(tmp_path)
    TemplateStore(db, AssetStore(db)).capture("Picture", note, db.get(note)["revision"])
    with db.connect() as con:
        con.execute("DROP TABLE folder_templates")
        con.execute("PRAGMA user_version=5")
    return source, db, note, asset


def rows(db, table):
    with sqlite3.connect(db.path) as con:
        return con.execute(f"SELECT * FROM {table} ORDER BY 1,2").fetchall()


def test_initialization_and_unicode_roundtrip(database_path):
    db = Database(database_path)
    db.initialize()
    name = "  Références  "
    with db.connect() as con:
        identifier = ft.insert_template(con, name, TREE)
        assert con.execute("PRAGMA user_version").fetchone()[0] == 6
    db.initialize()
    assert rows(db, "folder_templates")[0][:5] == (identifier, name, TREE, 1, 1)
    assert db.tree() == {"notes": [], "folders": []}


@pytest.mark.parametrize(
    "name,raw",
    [
        ("x", definition()),
        ("", TREE),
        ("  ", TREE),
        ("x" * 201, TREE),
        ("x", definition("x" * 201)),
        ("x", definition("\n")),
        ("x", definition("  ")),
        ("x", definition("a\x00b")),
        ("x", definition("root", "Café", "CAFE\u0301")),
        ("x", definition("root", "Straße", " STRASSE ")),
        ("x", TREE.replace('"parent": null', '"parent": 0')),
        *[
            ("x", TREE.replace('"parent": 0', '"parent": ' + p, 1))
            for p in ("null", "-1", "false", "0.0", "1", "2", "999", '"0"')
        ],
        ("x", TREE.replace('"version": 1', '"version": true')),
        ("x", TREE.replace('"version": 1', '"version": 2')),
        ("x", TREE.replace('"version": 1', '"version": 1, "version": 1')),
        ("x", TREE.replace('"name":', '"id": 1, "name":')),
        ("x", TREE.replace('"name":', '"title":')),
        ("x", TREE.replace('"nodes":', '"extra": null, "nodes":')),
        ("x", TREE.replace("Café", r"\ud800")),
        ("x", "[]"),
        ("x", "{"),
        ("x", "[" * 2000),
        ("x", None),
    ],
)
def test_bad_definition_never_persists(database_path, name, raw):
    db = Database(database_path)
    db.initialize()
    with db.connect() as con:
        with pytest.raises(ValueError):
            ft.insert_template(con, name, raw)
        assert con.total_changes == 0


def test_exact_limits():
    ft.validate_definition("x" * 200, definition("y" * 200))
    boundary = TREE + " " * (524288 - len(TREE.encode()))
    ft.validate_definition("T", boundary)
    with pytest.raises(ValueError):
        ft.validate_definition("T", boundary + " ")
    ft.validate_definition("T", definition(*map(str, range(500))))
    with pytest.raises(ValueError):
        ft.validate_definition("T", definition(*map(str, range(501))))
    nodes = [{"name": "same", "parent": i - 1 if i else None} for i in range(33)]
    ft.validate_definition("T", json.dumps({"version": 1, "nodes": nodes[:32]}))
    with pytest.raises(ValueError):
        ft.validate_definition("T", json.dumps({"version": 1, "nodes": nodes}))


def test_migrate_picture_and_safe_restore_of_previous_generation(previous, tmp_path):
    source, old, note, asset = previous
    before = fingerprint(source)
    directory, archive = tmp_path / "v5", tmp_path / "v5.cyrnava"
    create_backup(source, directory)
    m.pack(source, archive)
    with pytest.raises(RuntimeError, match="schema 5"):
        old.initialize()
    new = tmp_path / "active"
    m.migrate(archive, new)
    db = Database(new / "engage.sqlite3")
    db.initialize()
    db.initialize()
    assert m.inspect(new)["schema"] == 6
    assert rows(old, "template_images")
    for table in (
        "folders",
        "notes",
        "assets",
        "templates",
        "template_images",
        "note_search_documents",
    ):
        assert rows(db, table) == rows(old, table)
    assert (new / "assets" / asset["id"]).read_bytes() == (
        source / "assets" / asset["id"]
    ).read_bytes()
    assert db.search("Evidence")["total"] == 1
    with db.connect() as con:
        verify_index(con)
        ft.insert_template(con, "Saved", TREE)
    db.update(note, db.get(note)["revision"], {"title": "New changes"})
    after = fingerprint(new)
    rollback = tmp_path / "recovered-v5"
    restore_backup(directory, rollback)
    assert m.inspect(rollback)["schema"] == 5
    assert m.content_fingerprint(rollback) == m.content_fingerprint(source)
    assert fingerprint(new) == after and fingerprint(source) == before
    assert db.get(note)["title"] == "New changes"
    assert (
        next(tmp_path.glob("pre-migration-*.cyrnava")).read_bytes()
        == archive.read_bytes()
    )


def test_both_backup_formats_preserve_template_and_search(tmp_path):
    source, db, _, _ = populated.__wrapped__(tmp_path)
    initial = m.content_fingerprint(source)
    with db.connect() as con:
        ft.insert_template(con, "Saved", TREE)
    assert m.content_fingerprint(source) != initial
    before = rows(db, "folder_templates")
    rebuild(source)
    create_backup(source, tmp_path / "copy")
    restore_backup(tmp_path / "copy", tmp_path / "directory")
    m.pack(source, tmp_path / "copy.cyrnava")
    m.migrate(tmp_path / "copy.cyrnava", tmp_path / "portable")
    for kind in ("directory", "portable"):
        target = tmp_path / kind
        assert m.content_fingerprint(target) == m.content_fingerprint(source)
        assert rows(Database(target / "engage.sqlite3"), "folder_templates") == before


@pytest.mark.parametrize("bad", ["definition", "timestamp", "id", "missing"])
def test_damaged_storage_refused(tmp_path, bad):
    source, db, _, _ = populated.__wrapped__(tmp_path)
    with db.connect() as con:
        ft.insert_template(con, "Saved", TREE)
        con.execute(
            {
                "definition": "UPDATE folder_templates SET tree_json='{}'",
                "timestamp": "UPDATE folder_templates SET updated_at='bad'",
                "id": "UPDATE folder_templates SET id='bad'",
                "missing": "DROP TABLE folder_templates",
            }[bad]
        )
    before = fingerprint(source)
    with pytest.raises((ValueError, RuntimeError)):
        db.initialize()
    with pytest.raises(BackupError):
        validate_profile(source)
    with pytest.raises(BackupError):
        m.pack(source, tmp_path / "bad.cyrnava")
    assert not (tmp_path / "bad.cyrnava").exists()
    assert fingerprint(source) == before


def test_stale_index_fails_before_upgrade(previous, tmp_path):
    source, db, _, _ = previous
    with db.connect() as con:
        con.execute("UPDATE note_search_documents SET indexed_revision=99")
    before = fingerprint(source)
    m.pack(source, tmp_path / "old.cyrnava")
    with pytest.raises(SearchIndexError):
        m.migrate(tmp_path / "old.cyrnava", tmp_path / "never")
    assert not (tmp_path / "never").exists()
    assert fingerprint(source) == before
    rebuild(source)
    assert m.inspect(source)["schema"] == 5


def test_database_transaction_rollback_and_retry(previous, tmp_path, monkeypatch):
    source, _, _, _ = previous
    archive = tmp_path / "safe.cyrnava"
    m.pack(source, archive)
    before = fingerprint(source)
    original = sqlite3.connect

    class RefuseVersion(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql == "PRAGMA user_version = 6":
                assert self.in_transaction
                assert self.execute("SELECT * FROM folder_templates").fetchall() == []
                raise sqlite3.OperationalError("synthetic failure")
            return super().execute(sql, *args)

    with monkeypatch.context() as patch:
        patch.setattr(
            sqlite3,
            "connect",
            lambda *a, **kw: original(
                *a,
                **kw,
                factory=RefuseVersion
                if a[0] != Path(":memory:")
                else sqlite3.Connection,
            ),
        )
        with pytest.raises(sqlite3.OperationalError, match="synthetic failure"):
            m.migrate(archive, tmp_path / "new")
    assert not (tmp_path / "new").exists()
    staged = next(tmp_path.glob(".migration-*"))
    assert m.inspect(staged)["schema"] == 5
    assert fingerprint(source) == before
    m.migrate(archive, tmp_path / "new")
    assert m.inspect(tmp_path / "new")["schema"] == 6


def test_process_exit_before_commit_leaves_schema_five(previous, tmp_path):
    source, _, _, _ = previous
    before = fingerprint(source)
    archive = tmp_path / "original.cyrnava"
    m.pack(source, archive)
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import os, sys
from pathlib import Path
from app.database import Database
from app.migration import migrate
original = Database._create_schema
def interrupt(con, version):
    original(con, version)
    if version == 5 and con.in_transaction:
        os._exit(77)
Database._create_schema = staticmethod(interrupt)
migrate(Path(sys.argv[1]), Path(sys.argv[2]))
""",
            str(archive),
            str(tmp_path / "inactive"),
        ],
        cwd=Path(__file__).resolve().parents[1],
        timeout=15,
    )
    assert result.returncode == 77
    assert not (tmp_path / "inactive").exists()
    copy = next(tmp_path.glob(".migration-*"))
    with sqlite3.connect(copy / "engage.sqlite3") as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 5
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='folder_templates'"
        ).fetchone()
    assert m.content_fingerprint(copy) == m.content_fingerprint(source)
    assert fingerprint(source) == before


def test_selected_old_generation_is_copied_only_on_request(
    previous, tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from desktop.native.storage import Profile
    from desktop.native_profile_check import check

    source, _, _, _ = previous
    root = tmp_path / "native"
    active = Profile(root)
    active.remember_port(18080)
    Database(active.database).initialize()
    (active.data / "assets").mkdir()
    older = "workspaces/" + "a" * 32
    (root / "workspaces").mkdir()
    source.rename(root / older)
    active.close()
    original = fingerprint(root / older)
    current = Profile(root)
    try:
        assert current.selection == "workspace"
        assert check(Path(__file__).resolve().parents[2], root)["status"] == "PASS"
        assert fingerprint(root / older) == original
        with monkeypatch.context() as patch:

            def fail(*args, **kwargs):
                raise BackupError("synthetic failure")

            patch.setattr(m, "migrate", fail)
            with pytest.raises(BackupError):
                current.activate_workspace(older)
        assert current.selection == "workspace"
        assert not (root / "active-workspace.json").exists()
        current.activate_workspace(older)
        assert current.selection not in ("workspace", older)
        assert m.inspect(current.data)["schema"] == 6
        assert m.content_fingerprint(current.data) == m.content_fingerprint(
            root / older
        )
        assert fingerprint(root / older) == original
        assert check(Path(__file__).resolve().parents[2], root)["status"] == "PASS"
    finally:
        current.close()


def test_legacy_schema_postcondition_rolls_back(tmp_path):
    from search_helpers import remove_search_schema

    source, db, _, _ = populated.__wrapped__(tmp_path)
    with db.connect() as con:
        remove_search_schema(con)
        con.execute("PRAGMA user_version=4")
        con.execute("CREATE INDEX extra ON folders(name)")
    before = m.content_fingerprint(source)
    with pytest.raises(RuntimeError, match="Unexpected workspace schema"):
        db.initialize()
    with db.connect() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 4
        assert not con.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE name IN ('folder_templates','note_search')"
        ).fetchall()
    assert m.content_fingerprint(source) == before


@pytest.mark.parametrize("version", [5, 6])
def test_empty_table_with_wrong_shape_cannot_be_certified(tmp_path, version):
    source, db, _, _ = populated.__wrapped__(tmp_path)
    with db.connect() as con:
        con.execute("DROP TABLE folder_templates")
        con.execute("CREATE TABLE folder_templates(name TEXT)")
        con.execute(f"PRAGMA user_version={version}")
    with pytest.raises(BackupError, match="Unexpected database schema"):
        create_backup(source, tmp_path / "backup")
    with pytest.raises(BackupError, match="Unexpected database schema"):
        m.inspect(source)
    assert not (tmp_path / "backup").exists()


def test_asset_bytes_rechecked_after_migration(previous, tmp_path):
    import io

    from PIL import Image

    source, _, _, asset = previous
    archive = tmp_path / "old.cyrnava"
    m.pack(source, archive)
    original = fingerprint(source)

    def replace(stage):
        if stage == "upgraded":
            image = next(tmp_path.glob(".migration-*")) / "assets" / asset["id"]
            # Change colour and preserve decoded validity, format and exact size.
            before = image.read_bytes()
            for color in ("red", "green", "cyan", "yellow", "magenta", "white"):
                buf = io.BytesIO()
                Image.new("RGB", (24, 18), color).save(buf, format="PNG")
                if len(buf.getvalue()) == len(before) and buf.getvalue() != before:
                    image.write_bytes(buf.getvalue())
                    return
            pytest.fail("No same-size synthetic PNG")

    with pytest.raises(BackupError, match="Post-migration validation"):
        m.migrate(archive, tmp_path / "new", checkpoint=replace)
    assert not (tmp_path / "new").exists()
    assert fingerprint(source) == original


def test_first_import_empty_default_only(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from desktop.native.storage import Profile
    from desktop.native_profile_check import check

    root = tmp_path / "profile"
    current = Profile(root)
    try:
        current.remember_port(18080)
        selection = "workspaces/" + "b" * 32
        generation = root / selection
        Database(generation / "engage.sqlite3").initialize()
        (generation / "assets").mkdir()
        current.activate_workspace(selection)
        app = Path(__file__).resolve().parents[2]
        assert check(app, root)["status"] == "PASS"
        (root / "workspace" / "partial").touch()
        with pytest.raises(BackupError):
            check(app, root)
    finally:
        current.close()


def test_original_archive_cannot_change_during_migration(previous, tmp_path):
    source, _, _, _ = previous
    before = fingerprint(source)
    archive = tmp_path / "input.cyrnava"
    m.pack(source, archive)

    def replace(stage):
        if stage == "upgraded":
            archive.write_bytes(b"changed after unpack")

    with pytest.raises(BackupError, match="Recovery backup copy"):
        m.migrate(archive, tmp_path / "destination", checkpoint=replace)
    assert not (tmp_path / "destination").exists()
    assert fingerprint(source) == before
