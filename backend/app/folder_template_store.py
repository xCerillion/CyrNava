"""Local, folder-only snapshots. All writes run on one SQLite connection."""

import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4

from app import folder_templates as ft
from app.database import (
    FolderConflict,
    FolderNotFound,
    InvalidRelationship,
    check_destination,
)
from app.migration import MAX_DATABASE, MAX_FILES
from app.templates import ProtectedTemplate, TemplateNotFound

# Reserved application definitions. This milestone ships no presets.
BUILTINS: dict[str, dict] = {}


def _summary(row, builtin=False):
    return {k: row[k] for k in ("id", "name", "revision")} | {"builtin": builtin}


def _load(con, identifier, revision=None, *, editing=False):
    builtin = identifier in BUILTINS
    if builtin:
        if editing:
            raise ProtectedTemplate
        row = BUILTINS[identifier]
    else:
        row = con.execute(
            "SELECT * FROM folder_templates WHERE id=?", (identifier,)
        ).fetchone()
        if row is None:
            raise TemplateNotFound
    if revision is not None and row["revision"] != revision:
        raise FolderConflict("Template changed. Refresh the template list.")
    try:
        tree = (
            ft.validate_definition(row["name"], row["tree_json"])
            if builtin
            else ft.validate_record(row)
        )
    except ValueError:
        raise InvalidRelationship("Invalid saved folder template.") from None
    return _summary(row, builtin) | {"tree": tree}


def _snapshot(con, source):
    # Only folder fields enter the snapshot. The private fingerprint also
    # distinguishes replacement by a different folder with the same label.
    root = con.execute(
        "SELECT id, parent_id, name, sort_order FROM folders WHERE id=?", (source,)
    ).fetchone()
    if root is None:
        raise FolderNotFound
    nodes = []
    pending = [(root, None)]
    seen = set()
    digest = hashlib.sha256()
    while pending:
        row, parent = pending.pop()
        if row["id"] in seen:
            raise InvalidRelationship("Invalid source folder hierarchy.")
        seen.add(row["id"])
        digest.update(json.dumps(tuple(row), separators=(",", ":")).encode())
        index = len(nodes)
        nodes.append({"name": row["name"], "parent": parent})
        children = con.execute(
            """SELECT id, parent_id, name, sort_order FROM folders
               WHERE parent_id=? ORDER BY sort_order, name COLLATE NOCASE, id
               LIMIT ?""",
            (row["id"], ft.MAX_NODES + 1 - len(nodes) - len(pending)),
        ).fetchall()
        if len(nodes) + len(pending) + len(children) > ft.MAX_NODES:
            raise InvalidRelationship("Folder template exceeds 500 folders.")
        pending.extend((child, index) for child in reversed(children))
    raw = json.dumps(
        {"version": 1, "nodes": nodes}, ensure_ascii=False, separators=(",", ":")
    )
    try:
        tree = ft.validate_definition(root["name"], raw)
    except ValueError as error:
        raise InvalidRelationship(str(error)) from None
    return tree, raw, digest.hexdigest()


def _destination(con, parent_id, ancestors, name):
    # Match the confirmed breadcrumb by identity, including moves of an ancestor.
    check_destination(con, parent_id, ancestors)
    key = ft.comparison_key(name)
    # A conflict traceback can outlive the transaction. Release even a
    # partially consumed reader before the next save to this workspace.
    query = "SELECT name FROM folders WHERE parent_id IS ?"
    with closing(con.execute(query, (parent_id,))) as siblings:
        if any(ft.comparison_key(row["name"]) == key for row in siblings):
            raise FolderConflict("A folder with this name already exists here.")


def _check_database_size(con):
    # Includes dirty pages on this connection, before the transaction commits.
    pages = con.execute("PRAGMA page_count").fetchone()[0]
    page_size = con.execute("PRAGMA page_size").fetchone()[0]
    if pages * page_size > MAX_DATABASE:
        raise InvalidRelationship("This change exceeds the portable database limit.")


class FolderTemplateStore:
    def __init__(self, database):
        self.database = database

    def list(self):
        with self.database.connect() as con:
            custom = con.execute(
                """SELECT id, name, revision FROM folder_templates
                   ORDER BY name COLLATE NOCASE, id"""
            )
            return [_summary(row, True) for row in BUILTINS.values()] + [
                _summary(row) for row in custom
            ]

    def get(self, identifier):
        with self.database.connect() as con:
            return _load(con, identifier)

    def preview(self, source):
        with self.database.connect() as con:
            con.execute("BEGIN")
            tree, _, fingerprint = _snapshot(con, source)
            return {"tree": tree, "fingerprint": fingerprint}

    def capture(self, name, source, fingerprint):
        with self.database.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            _, raw, current = _snapshot(con, source)
            if current != fingerprint:
                raise FolderConflict("Folder structure changed. Preview again.")
            if (
                con.execute("SELECT count(*) FROM folder_templates").fetchone()[0]
                >= MAX_FILES
            ):
                raise InvalidRelationship("Portable template record limit reached.")
            # An identical capture may be a replay after a lost acknowledgement.
            # Compare canonical captures only. Never assume a match belongs to us.
            key = ft.comparison_key(name)
            query = "SELECT name FROM folder_templates WHERE tree_json=?"
            with closing(con.execute(query, (raw,))) as matches:
                if any(ft.comparison_key(row["name"]) == key for row in matches):
                    raise FolderConflict(
                        "Matching template already saved. Refresh the template list."
                    )
            identifier = ft.insert_template(con, name, raw)
            _check_database_size(con)
            return {"id": identifier, "name": name, "revision": 1, "builtin": False}

    def rename(self, identifier, revision, name):
        with self.database.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            _load(con, identifier, revision, editing=True)
            changed = con.execute(
                """UPDATE folder_templates SET name=?, revision=revision+1, updated_at=?
                   WHERE id=? AND revision=?""",
                (name, datetime.now(timezone.utc).isoformat(), identifier, revision),
            )
            if changed.rowcount != 1:
                raise sqlite3.IntegrityError("Template rename failed")
            _check_database_size(con)
            return {
                "id": identifier,
                "name": name,
                "revision": revision + 1,
                "builtin": False,
            }

    def delete(self, identifier, revision):
        with self.database.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            _load(con, identifier, revision, editing=True)
            changed = con.execute(
                "DELETE FROM folder_templates WHERE id=? AND revision=?",
                (identifier, revision),
            )
            if changed.rowcount != 1:
                raise sqlite3.IntegrityError("Template deletion failed")

    def instantiate(self, identifier, revision, name, parent_id, ancestors):
        with self.database.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            nodes = _load(con, identifier, revision)["tree"]["nodes"]
            _destination(con, parent_id, ancestors, name)
            if (
                con.execute("SELECT count(*) FROM folders").fetchone()[0] + len(nodes)
                > MAX_FILES
            ):
                raise InvalidRelationship("Portable folder record limit exceeded.")
            ids = [str(uuid4()) for _ in nodes]
            now = datetime.now(timezone.utc).isoformat()
            order = defaultdict(int)
            for i, node in enumerate(nodes):
                parent = node["parent"]
                changed = con.execute(
                    """INSERT INTO folders
                       (id, parent_id, name, sort_order, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        ids[i],
                        parent_id if i == 0 else ids[parent],
                        name if i == 0 else node["name"],
                        order[parent],
                        now,
                        now,
                    ),
                )
                if changed.rowcount != 1:
                    raise sqlite3.IntegrityError("Folder insertion failed")
                order[parent] += 1
            _check_database_size(con)
        return {
            "root_folder_id": ids[0],
            "parent_id": parent_id,
            "created_folders": len(ids),
        }
