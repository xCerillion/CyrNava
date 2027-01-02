"""Synthetic folder-only API, transaction and data preservation checks."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from app import folder_template_store as store
from app import migration
from app.backup import create_backup, restore_backup
from app.database import Database
from app.desktop_security import DesktopSession
from app.main import create_app
from app.search import verify_index
from fastapi.testclient import TestClient
from tests.test_backup import profile as populated
from tests.test_library import folder

API = "/api/folder-templates"


def preview(client, source):
    return client.get(f"{API}/capture-preview/{source}")


def capture(client, source, fingerprint, name="Reading list"):
    return client.post(
        API, json={"name": name, "source_folder_id": source, "fingerprint": fingerprint}
    )


def save(client, source):
    view = preview(client, source)
    assert view.status_code == 200, view.text
    saved = capture(client, source, view.json()["fingerprint"])
    assert saved.status_code == 201, saved.text
    return saved.json()


def create(client, identifier, name="Copy", parent=None, ancestors=(), revision=1):
    return client.post(
        f"{API}/{identifier}/folders",
        json={
            "revision": revision,
            "name": name,
            "parent_id": parent,
            "ancestor_ids": list(ancestors),
        },
    )


def remove(client, identifier, revision=1):
    return client.request("DELETE", f"{API}/{identifier}", json={"revision": revision})


def tree(client):
    return client.get("/api/tree").json()


@pytest.fixture
def sample(client):
    root = folder(client, "Research")["id"]
    folder(client, "Sources", root)
    branch = folder(client, "Drafts", root)["id"]
    folder(client, "日本語", branch)
    return root, save(client, root)["id"]


def test_root_nested_order_and_independent_ids(client, sample):
    root, tid = sample
    assert client.get(API).json() == [
        {"id": tid, "name": "Reading list", "builtin": False, "revision": 1}
    ]
    definition = client.get(f"{API}/{tid}").json()["tree"]
    assert definition == {
        "version": 1,
        "nodes": [
            {"name": "Research", "parent": None},
            {"name": "Drafts", "parent": 0},
            {"name": "日本語", "parent": 1},
            {"name": "Sources", "parent": 0},
        ],
    }
    top = folder(client, "Destination")["id"]
    middle = folder(client, "Inner", top)["id"]
    target = folder(client, "Nested", middle)["id"]
    seen = {f["id"] for f in tree(client)["folders"]}
    for name, parent, ancestors in [
        ("Copy", None, []),
        ("Other", None, []),
        ("Copy", target, [middle, top]),
    ]:
        result = create(client, tid, name, parent, ancestors)
        assert result.status_code == 201, result.text
        rid = result.json()["root_folder_id"]
        assert result.json() == {
            "root_folder_id": rid,
            "parent_id": parent,
            "created_folders": 4,
        }
        fresh = [f for f in tree(client)["folders"] if f["id"] not in seen]
        assert len(fresh) == 4 and all(UUID(f["id"]).version == 4 for f in fresh)
        ids = {f["name"]: f["id"] for f in fresh}
        assert ids[name] == rid
        assert {f["name"]: f["parent_id"] for f in fresh} == {
            name: parent,
            "Drafts": rid,
            "Sources": rid,
            "日本語": ids["Drafts"],
        }
        seen.update(ids.values())
        assert not tree(client)["notes"]
    assert preview(client, root).json()["tree"] == definition


def test_revision_lifecycle_and_generated_independence(client, sample):
    _, tid = sample
    rid = create(client, tid).json()["root_folder_id"]
    before = tree(client)
    path = f"{API}/{tid}"
    rename = {"name": "Updated", "revision": 1}
    changed = client.patch(path, json=rename)
    assert changed.json() == {
        "id": tid,
        "name": "Updated",
        "revision": 2,
        "builtin": False,
    }
    assert client.patch(path, json=rename).status_code == 409
    assert remove(client, tid).status_code == 409
    assert create(client, tid, "stale").status_code == 409
    assert tree(client) == before
    assert remove(client, tid, 2).status_code == 204
    assert tree(client) == before
    assert client.get(API).json() == []
    assert client.get(path).status_code == 404
    assert create(client, tid, "deleted", revision=2).status_code == 404
    assert (
        client.patch(f"/api/folders/{rid}", json={"name": "Ordinary"}).status_code
        == 200
    )
    assert folder(client, "Child", rid)["parent_id"] == rid


def test_protected_definition(monkeypatch, client, sample):
    root, _ = sample
    tid = "builtin:fixture"
    raw = json.dumps(preview(client, root).json()["tree"])
    monkeypatch.setitem(
        store.BUILTINS,
        tid,
        {"id": tid, "name": "Example", "revision": 1, "tree_json": raw},
    )
    assert client.get(API).json()[0]["builtin"]
    assert client.get(f"{API}/{tid}").json()["builtin"]
    assert (
        client.patch(f"{API}/{tid}", json={"name": "Bad", "revision": 1}).status_code
        == 403
    )
    assert remove(client, tid).status_code == 403
    assert create(client, tid, revision=2).status_code == 409
    assert create(client, tid).status_code == 201


@pytest.mark.parametrize(
    "action", ["rename", "add", "replace", "reorder", "move", "remove"]
)
def test_capture_never_accepts_stale_snapshot(client, database_path, sample, action):
    root, _ = sample
    child = next(f["id"] for f in tree(client)["folders"] if f["name"] == "Sources")
    receipt = preview(client, root).json()
    old = client.get(API).json()
    db = Database(database_path)
    if action == "rename":
        db.update_folder(child, {"name": "Changed"})
    elif action == "add":
        folder(client, "Child", child)
    elif action == "replace":
        db.update_folder(child, {"parent_id": None})
        folder(client, "Sources", root)
        assert preview(client, root).json()["tree"] == receipt["tree"]
    elif action == "reorder":
        with db.connect() as con:
            con.execute("UPDATE folders SET sort_order=-1 WHERE id=?", (child,))
    elif action == "move":
        db.update_folder(root, {"parent_id": folder(client, "New")["id"]})
    else:
        db.delete_folder(
            child,
            db.deletion_impact(child)
            | {
                "recursive": True,
                "expected_descendant_folders": 0,
                "expected_notes": 0,
                "impact_token": db.deletion_impact(child)["token"],
            },
        )
    assert capture(client, root, receipt["fingerprint"]).status_code == 409
    assert client.get(API).json() == old


def test_capture_uses_single_read_snapshot(client, database_path, sample, monkeypatch):
    root, _ = sample
    before = preview(client, root).json()
    with sqlite3.connect(database_path) as con:
        assert con.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    original = sqlite3.connect
    wrote = []

    class Interleaved(sqlite3.Connection):
        def execute(self, sql, *args):
            if "WHERE parent_id=? ORDER BY" in sql and not wrote:
                assert self.in_transaction
                with original(database_path) as writer:
                    writer.execute(
                        "UPDATE folders SET name='Late' WHERE name='Sources'"
                    )
                wrote.append(True)
            return super().execute(sql, *args)

    monkeypatch.setattr(
        sqlite3, "connect", lambda *a, **kw: original(*a, **kw, factory=Interleaved)
    )
    assert preview(client, root).json() == before and wrote
    assert capture(client, root, before["fingerprint"]).status_code == 409


def test_order_tracks_library_not_alphabetical_only(client, database_path, sample):
    root, _ = sample
    with Database(database_path).connect() as con:
        con.execute("UPDATE folders SET sort_order=-10 WHERE name='Sources'")
    tid = save(client, root)["id"]
    rid = create(client, tid).json()["root_folder_id"]
    assert [f["name"] for f in tree(client)["folders"] if f["parent_id"] == rid] == [
        "Sources",
        "Drafts",
    ]


def test_destination_checks_and_existing_duplicates(client, sample):
    _, tid = sample
    top = folder(client, "Top")["id"]
    target = folder(client, "Nested", top)["id"]
    other = folder(client, "Other")["id"]
    for _ in range(2):
        folder(client, "Straße", target)
    folder(client, "Résumé")
    assert create(client, tid, "STRASSE", target, [top]).status_code == 409
    assert create(client, tid, " RE\u0301SUME\u0301 ").status_code == 409
    assert create(client, tid, "Straße", other).status_code == 201
    assert create(client, tid, "New", str(uuid4())).status_code == 404
    assert create(client, tid, "New", None, [top]).status_code == 409
    assert (
        client.patch(f"/api/folders/{top}", json={"parent_id": other}).status_code
        == 200
    )
    assert create(client, tid, "New", target, [top]).status_code == 409
    assert create(client, tid, "New", target, [top, other]).status_code == 201
    deleted = folder(client, "Temporary")["id"]
    impact = client.get(f"/api/folders/{deleted}/deletion-impact").json()
    assert (
        client.request(
            "DELETE",
            f"/api/folders/{deleted}",
            json={
                "expected_descendant_folders": 0,
                "expected_notes": 0,
                "impact_token": impact["token"],
            },
        ).status_code
        == 204
    )
    assert create(client, tid, "New", deleted).status_code == 404


@pytest.mark.parametrize(
    "changes",
    [
        {"name": ""},
        {"name": "x" * 201},
        {"name": "\t"},
        {"name": "a\u0000b"},
        {"parent_id": "bad"},
        {"revision": True},
        {"revision": 0},
        {"ancestor_ids": [1]},
        {"nodes": []},
        {"tree_json": "{}"},
        {"revision": "1"},
    ],
)
def test_strict_creation_inputs(client, sample, changes):
    _, tid = sample
    before = tree(client)
    body = {"name": "Valid", "parent_id": None, "revision": 1}
    path = f"{API}/{tid}/folders"
    assert client.post(path, json=body | changes).status_code == 422
    assert (
        client.post(path, json={"name": "No destination", "revision": 1}).status_code
        == 422
    )
    assert tree(client) == before


def test_capture_rejects_invalid_inputs_and_excessive_structures(client, database_path):
    source = folder(client, "Selection")["id"]
    assert preview(client, str(uuid4())).status_code == 404
    assert capture(client, source, "x").status_code == 422
    assert capture(client, source, "0" * 64).status_code == 409
    assert (
        capture(
            client, source, preview(client, source).json()["fingerprint"], " " * 20
        ).status_code
        == 422
    )
    folder(client, "Café", source)
    folder(client, "Cafe\u0301", source)
    assert preview(client, source).status_code == 422
    deep = folder(client, "Deep")["id"]
    with Database(database_path).connect() as con:
        parent = deep
        for _ in range(32):
            child = str(uuid4())
            con.execute(
                "INSERT INTO folders VALUES(?,?,?,0,'now','now')",
                (child, parent, "Layer"),
            )
            parent = child
    assert preview(client, deep).status_code == 422
    assert preview(client, parent).status_code == 200
    wide = folder(client, "Wide")["id"]
    with Database(database_path).connect() as con:
        con.executemany(
            "INSERT INTO folders VALUES(?,?,?,0,'now','now')",
            [(str(uuid4()), wide, str(i)) for i in range(499)],
        )
    assert len(preview(client, wide).json()["tree"]["nodes"]) == 500
    folder(client, "One more", wide)
    assert preview(client, wide).status_code == 422
    assert client.get(API).json() == []


def test_definition_revalidated_inside_transaction(client, database_path, sample):
    _, tid = sample
    before = tree(client)
    with Database(database_path).connect() as con:
        con.execute("UPDATE folder_templates SET tree_json='{}' WHERE id=?", (tid,))
    assert client.get(f"{API}/{tid}").status_code == 422
    assert create(client, tid).status_code == 422
    assert tree(client) == before


def race(a, b):
    start = Barrier(2, timeout=8)

    def run(action):
        start.wait()
        return action().status_code

    with ThreadPoolExecutor(2) as pool:
        return sorted(pool.map(run, [a, b]))


def test_concurrent_creation_and_rename(client, sample):
    _, tid = sample
    before = len(tree(client)["folders"])
    assert race(
        lambda: create(client, tid, "ABC"), lambda: create(client, tid, "abc")
    ) == [201, 409]
    assert len(tree(client)["folders"]) == before + 4

    def rename(name):
        return client.patch(f"{API}/{tid}", json={"name": name, "revision": 1})

    assert race(lambda: rename("One"), lambda: rename("Two")) == [200, 409]
    assert client.get(f"{API}/{tid}").json()["revision"] == 2
    assert create(client, tid, "Unrelated").status_code == 409


def test_concurrent_deletion_and_creation_serialize(client, sample):
    _, tid = sample
    before = len(tree(client)["folders"])
    status = race(lambda: create(client, tid), lambda: remove(client, tid))
    assert status in ([201, 204], [204, 404])
    assert len(tree(client)["folders"]) == before + (4 if 201 in status else 0)
    assert client.get(API).json() == []


@pytest.mark.parametrize("label", ["Copy", "日本語", "Sources"])
@pytest.mark.parametrize("mode", ["ABORT", "IGNORE"])
def test_failed_first_middle_last_insert_is_atomic(
    client, database_path, sample, label, mode
):
    _, tid = sample
    before = tree(client)
    message = "ABORT,'synthetic rejection'" if mode == "ABORT" else "IGNORE"
    with Database(database_path).connect() as con:
        con.execute(f"""CREATE TRIGGER refuse BEFORE INSERT ON folders
                   WHEN NEW.name='{label}' BEGIN SELECT RAISE({message}); END""")
    response = create(client, tid)
    assert response.status_code == 503 and "synthetic rejection" not in response.text
    assert tree(client) == before
    with Database(database_path).connect() as con:
        con.execute("DROP TRIGGER refuse")
    assert create(client, tid).status_code == 201


def test_failed_commit_preserves_previous_state(client, database_path, sample):
    _, tid = sample
    before = tree(client)
    with Database(database_path).connect() as con:
        con.execute("""CREATE TABLE injected (
            invalid TEXT REFERENCES folders(id) DEFERRABLE INITIALLY DEFERRED)""")
        con.execute("""CREATE TRIGGER deferred AFTER INSERT ON folders
        BEGIN INSERT INTO injected VALUES ('missing'); END""")
    assert create(client, tid).status_code == 503
    assert tree(client) == before
    with Database(database_path).connect() as con:
        assert con.execute("SELECT count(*) FROM injected").fetchone()[0] == 0


def test_locked_database_is_bounded(client, database_path, sample):
    _, tid = sample
    before = tree(client)
    with Database(database_path).connect() as locked:
        locked.execute("BEGIN IMMEDIATE")
        response = create(client, tid)
        assert response.status_code == 503
        assert str(database_path) not in response.text
    assert tree(client) == before


def test_lost_acknowledgement_reconcile_without_duplicate(client, sample, monkeypatch):
    _, tid = sample
    original = store.FolderTemplateStore.instantiate

    def lose_after_commit(*args, **kwargs):
        original(*args, **kwargs)
        raise ConnectionError("synthetic response interruption")

    with monkeypatch.context() as patch:
        patch.setattr(store.FolderTemplateStore, "instantiate", lose_after_commit)
        with pytest.raises(ConnectionError):
            create(client, tid)
    committed = tree(client)
    assert len(committed["folders"]) == 8
    assert len([f for f in committed["folders"] if f["name"] == "Copy"]) == 1
    assert create(client, tid).status_code == 409
    assert tree(client) == committed


def test_document_and_asset_exclusion_backup_and_restore(tmp_path):
    source, db, note, asset = populated.__wrapped__(tmp_path)
    root = next(f for f in db.tree()["folders"] if f["parent_id"] is None)

    def snapshot():
        with sqlite3.connect(db.path) as con:
            return {
                table: con.execute(f"SELECT * FROM {table} ORDER BY 1,2").fetchall()
                for table in (
                    "notes",
                    "assets",
                    "templates",
                    "template_images",
                    "note_search_documents",
                )
            }

    before_image = (source / "assets" / asset["id"]).read_bytes()
    with TestClient(create_app(db.path)) as client:
        note_template = client.post(
            "/api/templates",
            json={
                "name": "Document",
                "source_note_id": note,
                "source_revision": db.get(note)["revision"],
            },
        )
        assert note_template.status_code == 201
        before = snapshot()
        assert before["template_images"]
        existing = tree(client)
        receipt = preview(client, root["id"]).json()
        saved = save(client, root["id"])
        tid = saved["id"]
        definition = client.get(f"{API}/{tid}").json()
        assert (
            receipt["tree"]
            == definition["tree"]
            == {
                "version": 1,
                "nodes": [
                    {"name": "Course", "parent": None},
                    {"name": "Nested", "parent": 0},
                ],
            }
        )
        with db.connect() as con:
            raw = con.execute("SELECT tree_json FROM folder_templates").fetchone()[0]
            assert json.loads(raw) == receipt["tree"]
            assert receipt["fingerprint"] not in raw
            assert all(
                value not in raw
                for value in (note, asset["id"], root["id"], root["created_at"])
            )
        assert create(client, tid).status_code == 201
        assert snapshot() == before
        assert all(f in tree(client)["folders"] for f in existing["folders"])
        assert tree(client)["notes"] == existing["notes"]
        assert (source / "assets" / asset["id"]).read_bytes() == before_image
        with db.connect() as con:
            verify_index(con)
    migration.pack(source, tmp_path / "portable.cyrnava")
    migration.migrate(tmp_path / "portable.cyrnava", tmp_path / "restored")
    create_backup(source, tmp_path / "directory")
    restore_backup(tmp_path / "directory", tmp_path / "other")
    for target in (tmp_path / "restored", tmp_path / "other"):
        assert migration.content_fingerprint(source) == migration.content_fingerprint(
            target
        )
        assert (target / "assets" / asset["id"]).read_bytes() == before_image
        with TestClient(create_app(target / "engage.sqlite3")) as restored:
            assert restored.get(f"{API}/{tid}").json() == definition
            assert create(restored, tid, "After restore").status_code == 201


def test_desktop_boundary(database_path):
    origin = "http://127.0.0.1:31987"
    session = DesktopSession(origin)
    headers = {"X-CyrNava-Session": session.token, "Origin": origin}
    with TestClient(
        create_app(database_path, desktop_session=session), base_url=origin
    ) as client:
        for method, path in [
            ("GET", API),
            ("GET", f"{API}/example"),
            ("GET", f"{API}/capture-preview/{uuid4()}"),
            ("POST", API),
            ("DELETE", f"{API}/example"),
            ("PATCH", f"{API}/example"),
            ("POST", f"{API}/example/folders"),
        ]:
            assert (
                client.request(method, path, headers={"Origin": origin}).status_code
                == 401
            )
            assert (
                client.request(
                    method,
                    path,
                    headers=headers | {"Origin": "https://invalid.example"},
                ).status_code
                == 403
            )
        res = client.get(API, headers=headers)
        assert res.status_code == 200 and res.json() == []
        assert (
            res.headers["cache-control"] == "no-store" and session.token not in res.text
        )
        invalid = client.post(
            API, headers=headers, json={"name": "synthetic-private-value"}
        )
        assert (
            invalid.status_code == 422 and "synthetic-private-value" not in invalid.text
        )
    assert not session.active


def test_lost_capture_response_is_reconciled_with_saved_definition(client, monkeypatch):
    root = folder(client, "Books")["id"]
    view = preview(client, root).json()
    original = store.FolderTemplateStore.capture

    def lose_reply(*args):
        original(*args)
        raise ConnectionError("synthetic response interruption")

    with monkeypatch.context() as patch:
        patch.setattr(store.FolderTemplateStore, "capture", lose_reply)
        with pytest.raises(ConnectionError):
            capture(client, root, view["fingerprint"])
    (saved,) = client.get(API).json()
    detail = client.get(f"{API}/{saved['id']}").json()
    assert detail["tree"] == view["tree"] and saved["name"] == "Reading list"
    assert capture(client, root, view["fingerprint"]).status_code == 409
    assert (
        capture(client, root, view["fingerprint"], " READING LIST ").status_code == 409
    )
    assert client.get(API).json() == [saved]
    assert capture(client, root, view["fingerprint"], "Another copy").status_code == 201


def test_concurrent_same_capture_serializes(client):
    source = folder(client, "Books")["id"]
    token = preview(client, source).json()["fingerprint"]

    def action():
        return capture(client, source, token)

    assert race(action, action) == [201, 409]
    assert len(client.get(API).json()) == 1


def test_portable_size_guard_rolls_back_growth(client, database_path, monkeypatch):
    source = folder(client, "Large")["id"]
    with Database(database_path).connect() as con:
        con.executemany(
            "INSERT INTO folders VALUES(?,?,?,0,'now','now')",
            [(str(uuid4()), source, str(i) + "x" * 190) for i in range(200)],
        )
    view = preview(client, source).json()
    with monkeypatch.context() as patch:
        patch.setattr(store, "MAX_DATABASE", database_path.stat().st_size)
        assert capture(client, source, view["fingerprint"]).status_code == 422
    assert client.get(API).json() == []
    tid = save(client, source)["id"]
    before = tree(client)
    with monkeypatch.context() as patch:
        patch.setattr(store, "MAX_DATABASE", database_path.stat().st_size)
        assert create(client, tid).status_code == 422
    assert tree(client) == before
    assert create(client, tid).json()["created_folders"] == 201


def test_portable_record_limits(client, sample, monkeypatch):
    root, tid = sample
    view = preview(client, root).json()
    before = tree(client)
    monkeypatch.setattr(store, "MAX_FILES", 1)
    assert capture(client, root, view["fingerprint"], "Second").status_code == 422
    assert create(client, tid).status_code == 422
    assert len(client.get(API).json()) == 1 and tree(client) == before


def test_empty_folder_confirmation_rechecks_destination_inside_write(client):
    parent = folder(client, "Archive")["id"]
    branch = folder(client, "Reading")["id"]
    dest = folder(client, "Shelf", branch)["id"]
    request = {"name": "Books", "parent_id": dest, "ancestor_ids": [branch]}
    assert client.patch(
        f"/api/folders/{branch}", json={"parent_id": parent}
    ).status_code == 200
    before = tree(client)
    assert client.post("/api/folders", json=request).status_code == 409
    assert tree(client) == before
    request["ancestor_ids"] = [branch, parent]
    assert client.post("/api/folders", json=request).status_code == 201
    assert folder(client, "Books", dest)["parent_id"] == dest
