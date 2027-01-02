# Folder template API

Folder templates store a snapshot of folder labels and relationships in the current
workspace. They never create notes, copy assets or stay connected to the source
or the resulting folders. The built-in registry is empty in this implementation.

These are local JSON requests under `/api/folder-templates`. Use the existing
CyrNava HTTP client and mutation tracking. Desktop session and origin checks
apply. Unknown mutation fields are rejected. Treat labels as plain text.

| Method | Relative path | Input | Success |
|---|---|---|---|
| GET | collection | None | 200 array of summaries, built-ins first, then custom sorted by name and ID |
| GET | `/{id}` | None | 200 summary plus `tree` |
| GET | `/capture-preview/{source_folder_id}` | Folder UUID | 200 `{tree, fingerprint}` |
| POST | collection | `{name, source_folder_id, fingerprint}` | 201 custom summary, revision 1 |
| PATCH | `/{id}` | `{name, revision}` | 200 renamed summary with incremented revision |
| DELETE | `/{id}` | `{revision}` in JSON body | 204 empty response |
| POST | `/{id}/folders` | `{revision, name, parent_id, ancestor_ids}` | 201 `{root_folder_id, parent_id, created_folders}` |

A summary has string `id` and `name`, boolean `builtin` and positive integer
`revision`. Use the opaque template ID as one encoded path segment. A preview
might return the following tree. The fingerprint is a separate 64-character
lowercase hexadecimal value. Return it unchanged when confirming capture.

```json
{
  "version": 1,
  "nodes": [
    {"name": "Library", "parent": null},
    {"name": "Reading", "parent": 0},
    {"name": "Reviews", "parent": 1}
  ]
}
```

The first node is the single root. Parent indexes refer to earlier nodes.
Capture uses the library's sibling ordering and a single read snapshot.
Confirmation rebuilds the snapshot under the SQLite write lock. A fingerprint
covers source folder identities, parents, labels and sort order. Replacing a folder
with an identically named one invalidates the preview. Document edits do not.
The saved tree contains no source identifiers, timestamps or fingerprint.
A repeat capture with an equivalent name and identical serialized tree conflicts.

## Creating folders

Read the definition and show the selected destination, new root name, tree and
count before confirmation. Send the displayed revision. The required
`parent_id` is either a folder UUID or explicit `null` for the workspace root.
`ancestor_ids` lists the selected destination's parents nearest first, excluding
the destination itself. It defaults to an empty list for workspace root or a
top-level destination. For a nested destination, derive it from the displayed
library snapshot using `ancestorIds(data, parent_id).slice(1)`. An incomplete or
changed chain cannot silently place folders under a moved destination.
Renaming the destination does not change its identity.

```json
{"revision": 1, "name": "Summer reading", "parent_id": null, "ancestor_ids": []}
```

The request replaces the template root label with `name`. Children receive
new UUIDs and retain their relative order. The count includes the root.
One immediate transaction checks the template and destination, then inserts
all rows parent-first. Failure rolls back the entire transaction.
Ordinary `POST /api/folders` retains existing naming behavior and accepts
optional `ancestor_ids`. The New folder dialog supplies this chain for every
non-root destination, including empty-folder creation. Older callers can omit it.

## Limits and conflicts

- One to 500 folders, at most 32 levels including the template root, 512 KiB
  of UTF-8 definition data and 1–200 characters per label or template name.
  Blank labels, control characters and malformed definitions are rejected.
  Limits apply to the template, not the depth of an existing destination.
- Compare trimmed NFC-normalized, case-folded labels among siblings. Keep
  the original display spelling. Do not merge, overwrite or add a suffix.
- Template operations enforce portable folder and template counts (20,000 per
  type) and check the 512 MiB SQLite size ceiling before committing growth.
  Ordinary backup validation still applies, including aggregate limits.
- 403 protects built-ins. 404 means the referenced template or folder is missing.
  409 signals a stale capture, stale revision, moved destination or name conflict.
  Refresh the affected view before another confirmation. 422 means invalid
  input, invalid structure or a limit violation. 503 indicates a local database
  error, including a write lock timeout. Do not automatically replay mutations.

## Handling an uncertain outcome

Disable duplicate submissions while a write is pending. A confirmed 201 followed
by a failed library refresh is a completed change. Keep the returned root ID and
offer **Refresh library**. On refresh select the root and expand its ancestors.

After a timeout, disconnect, restart or lost response, mark the operation
unconfirmed and refresh first. For creation, compare the intended destination,
root label and complete relative structure against `GET /api/tree`. For capture,
reload summaries and compare the saved definition to the preview. For rename
or delete, check the ID and revision or confirmed absence. If the result is
ambiguous, show the possible matches and ask the user to inspect them.
Never infer provenance from a name match or create a second copy automatically.
Only offer a new operation after review and fresh confirmation.

SQLite guarantees all-or-nothing local writes. There is no durable operation
ledger or exactly-once delivery guarantee. Another client may subsequently
move, rename or delete a result. Do not delete or overwrite anything to reconcile.

The dialog records only a change kind and a random marker in profile storage.
An interruption leaves a reminder to refresh the library or template inventory
and review the result before confirming a new write. This is advisory across
tabs and depends on browser storage surviving restart. If storage is unavailable,
the reminder lasts for this page only. The full preview stays in memory.
For lost capture replies with many namesakes, compare up to five definitions
and direct the user to inspect the remaining candidates in Manage templates.
