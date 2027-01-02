"""Schema 6 workspace folder definitions. No live folder or document references."""

import json
import sqlite3
import unicodedata
from datetime import datetime, timezone
from uuid import UUID, uuid4

MAX_BYTES = 512 * 1024
MAX_NODES = 500
MAX_DEPTH = 32

CREATE_TABLE = """
    CREATE TABLE folder_templates (
        id TEXT PRIMARY KEY NOT NULL,
        name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
        tree_json TEXT NOT NULL CHECK (
            typeof(tree_json) = 'text' AND
            length(CAST(tree_json AS BLOB)) BETWEEN 1 AND 524288 AND
            json_valid(tree_json)
        ),
        format_version INTEGER NOT NULL CHECK (format_version = 1),
        revision INTEGER NOT NULL CHECK (
            typeof(revision) = 'integer' AND revision >= 1
        ),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
"""


def validate_label(value):
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 200
        or not value.strip()
        or any(unicodedata.category(c) in ("Cc", "Cs") for c in value)
    ):
        raise ValueError("Invalid folder template label")
    return value


def comparison_key(label):
    text = unicodedata.normalize("NFC", label.strip())
    return unicodedata.normalize("NFC", text.casefold())


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate definition field")
    return result


def validate_definition(name, tree_json):
    """Check original UTF-8 bytes. Parent offsets are zero-based, root depth is 1."""
    validate_label(name)
    if (
        not isinstance(tree_json, str)
        or len(tree_json) > MAX_BYTES
        or len(tree_json.encode("utf-8")) > MAX_BYTES
    ):
        raise ValueError("Invalid folder template size")
    try:
        tree = json.loads(tree_json, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        raise ValueError("Invalid folder template JSON") from None
    if (
        not isinstance(tree, dict)
        or tree.keys() != {"version", "nodes"}
        or type(tree["version"]) is not int
        or tree["version"] != 1
        or not isinstance(tree["nodes"], list)
        or not 1 <= len(tree["nodes"]) <= MAX_NODES
    ):
        raise ValueError("Invalid folder template definition")

    depths = []
    seen = set()
    for index, node in enumerate(tree["nodes"]):
        if not isinstance(node, dict) or node.keys() != {"name", "parent"}:
            raise ValueError("Invalid folder template node")
        label, parent = node["name"], node["parent"]
        validate_label(label)
        if index == 0 and parent is None:
            depth = 1
        elif type(parent) is int and 0 <= parent < index:
            depth = depths[parent] + 1
        else:
            raise ValueError("Expected a single root and parent-first nodes")
        if depth > MAX_DEPTH:
            raise ValueError("Folder template is too deep")
        depths.append(depth)
        # Normalize only comparison keys. Keep the original labels and JSON bytes.
        key = (parent, comparison_key(label))
        if key in seen:
            raise ValueError("Duplicate sibling folder label")
        seen.add(key)
    return tree


def insert_template(connection, name, tree_json):
    """Persist a definition within the caller's transaction."""
    validate_definition(name, tree_json)
    identifier = str(uuid4())
    now = datetime.now(timezone.utc).isoformat()
    changed = connection.execute(
        """INSERT INTO folder_templates
           (id, name, tree_json, format_version, revision, created_at, updated_at)
           VALUES (?, ?, ?, 1, 1, ?, ?)""",
        (identifier, name, tree_json, now, now),
    )
    if changed.rowcount != 1:
        raise sqlite3.IntegrityError("Template insertion failed")
    return identifier


def validate_saved(connection):
    for row in connection.execute("SELECT * FROM folder_templates"):
        validate_record(row)


def validate_record(row):
    if (
        not isinstance(row["id"], str)
        or str(UUID(row["id"])) != row["id"]
        or type(row["format_version"]) is not int
        or row["format_version"] != 1
        or type(row["revision"]) is not int
        or row["revision"] < 1
    ):
        raise ValueError("Invalid folder template metadata")
    for field in ("created_at", "updated_at"):
        stamp = row[field]
        if not isinstance(stamp, str) or datetime.fromisoformat(stamp).tzinfo is None:
            raise ValueError("Invalid folder template timestamp")
    return validate_definition(row["name"], row["tree_json"])
