# Local backup and restore (M5)

The directory backup tool creates **unencrypted private directories**. The portable backup tool creates unencrypted `.cyrnava` archives. Keep them outside every Git checkout and on storage you control. Checksums detect accidental changes; they do not authenticate a backup from another person. Restore only trusted local backups.

## Native desktop backup

Save your work and close every window before copying anything. Keep a separate verified copy of the entire `$XDG_DATA_HOME/cyrnava/native` tree and, when present, `$XDG_STATE_HOME/io.github._74Cerillion.CyrNava/drive`. The default roots are `~/.local/share` and `~/.local/state`. Preserve the system keyring separately. Verify directory membership, sizes and checksums against the stopped originals. Keep the previous program, recovery tools and checkpoints.

The native profile includes `workspace`, any additional generations under `workspaces`, browser drafts, settings and pairing records. When present, `active-workspace.json` selects the generation. Keep the pointer and continuation records intact. A portable or CLI workspace backup alone cannot replace a complete native profile backup. See [native maintenance](docs/native-installation.md#manual-source-updates-recovery-and-uninstall).

## Before backing up a standalone backend

1. Finish editing. Wait for image uploads to finish and **Saved** to appear.
2. Close the CyrNava browser tab, then stop **all backend processes**, including any Uvicorn reload supervisor, with Ctrl+C in their terminals. Stop Vite too for the simplest procedure.
3. Run backup only after a clean shutdown. It captures confirmed SQLite/filesystem data, not unsaved browser drafts.

M5 backends hold a shared Linux profile lock for their entire lifetime. The backup tool takes the exclusive lock and refuses to run while any cooperating backend remains open. This also prevents an M5 backend from starting during backup. Older CyrNava versions and external SQLite/file tools do not participate: stop those yourself. The lock is a guard, not a live-backup feature.

## Standalone backend data paths

The profile directory contains `engage.sqlite3` and `assets/`:

- If `XDG_DATA_HOME` is an absolute path: `$XDG_DATA_HOME/engage/`.
- Otherwise: `~/.local/share/engage/`.
- The CLI's `--data-dir` takes that **full profile directory**, including `engage`.
- The backend's `XDG_DATA_HOME` takes the **parent** of that directory.

A relative XDG value is ignored, consistent with the existing application. The v0.1.4 backup tool validates schemas **3, 4, 5 and 6**. You can back up a schema-3 profile before its first FF-018 startup. Older schemas must be upgraded to a supported version before this tool can validate them.

Historically, FF-018 added schema 4's two template tables in one transaction, without rewriting existing note/folder/asset rows. Keep the pre-upgrade backup: older application code rejects schema 4. To return to old code, restore that schema-3 backup into a separate new profile; there is no in-place downgrade. This implementation does not automatically upgrade or reinstall your everyday desktop application.

Historically, F-09 M2 added schema 5’s derived note projection, FTS5 index and synchronization triggers in the same migration transaction. Stop all backends before upgrading and retain the schema-3/4 backup: old code refuses schema 5. Restore the retained pre-upgrade backup to a separate profile if returning to old code. Search data is private and included in the complete database checksum. Read-only backup validation does **not** run FTS write commands or certify that its derived text matches current notes. If search is stale, use the [offline rebuild procedure](docs/search.md) on the runtime profile; never rebuild inside a retained backup. Physical SQLite corruption remains a restore/investigation problem.

## Schema 6 and recovery across versions

For the supported v0.1.3 to v0.1.4 native update, finish saving, close all windows and keep a separate verified stopped copy of the entire native profile and any Drive state. Preserve the system keyring. The updater takes its own backup and checkpoint, validates a portable archive, and migrates only a detached copy of the active workspace. It preserves the original and inactive generations. See [native maintenance](docs/native-installation.md#manual-source-updates-recovery-and-uninstall).

- Schema 6 adds `folder_templates`. The row contains a UUID, name, original versioned UTF-8 JSON, format version, revision and timestamps. Directory and portable backups carry these rows in the database. Both validators check the definition and the table layout. No separate template files are needed.
- A normal schema-6 backend refuses to open an active schema-5 workspace for editing. For independent recovery, create a verified backup while stopped and use **Import backup into a new workspace**. Keep the entire original profile, including all generations, application settings, browser drafts and recovery files. Export outstanding drafts and finish saving before switching. Portable backups exclude browser state.
- **Use a previous verified workspace** validates the selected generation. Schema 6 can be reselected directly. Selecting schema 3, 4 or 5 explicitly creates a portable backup and migrates a copy to a new generation with its own browser profile. Drafts remain in the original generation. Merely opening the application does not upgrade inactive generations.
- Portable import verifies the source, migrates privately, checks search, canonical records and asset bytes, retains a verified pre-migration archive, and publishes to a new destination. The native selection changes only after validation. If interrupted, preserve the journal, pending directory, backups and previous pointer. Inspect the selected generation before another attempt. Never force activation or reuse a failed destination.
- Directory restore preserves the original schema. To migrate a verified schema-5 directory backup offline, use the portable tool from `backend/` with new destinations outside the checkout. Set the three variables to separate, absolute private paths.

```sh
.venv/bin/python -m app.migration_cli backup --source "${VERIFIED_DIRECTORY:?}" --destination "${NEW_ARCHIVE:?}"
.venv/bin/python -m app.migration_cli restore --source "$NEW_ARCHIVE" --destination "${NEW_WORKSPACE:?}"
.venv/bin/python -m app.migration_cli inspect --source "$NEW_WORKSPACE"
```

### Rollback

Stop the newer application cleanly. Retain its complete profile and verify a separate schema-6 backup before any rollback. Restoring application binaries alone cannot restore an earlier database. Use the [paired selection procedure](docs/native-installation.md#manual-source-updates-recovery-and-uninstall) to return to the retained v0.1.3 and schema-5 pair. Changes made under either version stay in that workspace. Returning to schema 6 does not bring back edits made in the older workspace. To restore a backup separately, use matching v0.1.3 tools to restore a pre-migration archive into a fresh location and verify integrity, assets and saved content there. Never lower `user_version`, drop the new table, overwrite a profile, or point the older application at schema 6.

## Create a backup

From the repository root:

```bash
# Choose a private location outside Git. This creates only the parent directory.
BACKUP_PARENT="$HOME/Backups/engage"
mkdir -p "$BACKUP_PARENT"
BACKUP_PATH="$BACKUP_PARENT/workspace-$(date +%Y%m%d-%H%M%S).engage-backup"
cd backend
.venv/bin/python -m app.backup backup --destination "$BACKUP_PATH"
```

The default source follows the same XDG rules as the backend. To choose it explicitly:

```bash
.venv/bin/python -m app.backup backup \
  --data-dir "/absolute/path/to/profile/engage" \
  --destination "/absolute/private/backups/new-workspace.engage-backup"
```

The destination must **not exist**; its parent must exist. The tool never overwrites an existing backup, even an empty directory. Do not place the destination inside the source profile or vice versa. Symlink paths and paths inside the CyrNava checkout are rejected. Choose a location outside other checkouts too; the runtime guard knows this application's checkout, not every repository on your computer.

On success, the tool prints `Backup completed and validated` and exits 0. Errors exit 1 with a concise message. Do not treat a failed command as a usable backup.

### Exact contents and consistency

```text
new-workspace.engage-backup/
├── manifest.json
├── engage.sqlite3
├── assets/
│   └── <each asset UUID referenced by SQLite metadata>
└── .engage.lock  (cooperative lock file; no application content)
```

The complete SQLite file includes folder hierarchy, notes, native BlockNote JSON, IDs, timestamps, revisions, image metadata and ownership. Schema 4 also includes custom template definitions and their independent image snapshots in SQLite. Built-in templates are supplied by application code. All metadata-owned note image files are included, even if not yet referenced in a saved document. This preserves M4's conservative retention policy. Unowned crash debris, dependency environments, source code, unsaved browser drafts and browser preferences (including navigation collapse) are not part of the saved workspace and are not copied.

Before copying, the tool opens SQLite read-only and checks integrity, foreign keys, schema version, folder cycles, note JSON and image ownership. Every owned image must exist, match its recorded byte size, and pass the existing image-content validation. Stored bytes are copied unchanged; validation's normalized output is discarded. SHA-256 hashes of the database and each image go into the manifest.

For schemas 4 through 6, it also validates each template's native JSON and exact image snapshot membership, limits and raster contents. A damaged template image fails backup rather than being skipped. Template snapshots are covered by the database checksum; they do not require extra files or a new manifest format. Schema-3/4 backups are validated and restored without migration; only starting the new backend on a restored runtime profile upgrades its schema.

Copying happens in a new private staging directory beside the destination. The copy is revalidated before publication; an exclusive mkdir reserves the destination. No archive entries or manifest-supplied paths choose output files. New directories are 0700 and files 0600. The source profile stays offline and locked during copying. SQLite journal/WAL sidecars are rejected instead of being ignored: cleanly stop/recover the database first.

## Restore into a new profile

Keep the original profile and backup intact. Stop all backend processes. From `backend/`:

```bash
RESTORE_BASE="$HOME/.local/share/engage-restored"
mkdir -p "$RESTORE_BASE"
.venv/bin/python -m app.backup restore \
  --source "/absolute/private/backups/new-workspace.engage-backup" \
  --data-dir "$RESTORE_BASE/engage"
```

`$RESTORE_BASE/engage` must not already exist. There is no overwrite switch: use a genuinely new destination. Missing/invalid manifests or databases, missing/damaged images, broken relationships, changed checksums and unsafe paths are rejected before publication. Copying failures clean up the tool's staging/partial destination where possible and do not replace existing data.

For a schema-5 restore, complete the separate copy migration above before starting v0.1.4. For a compatible restored workspace, start the backend **with the parent path as XDG_DATA_HOME**:

```bash
XDG_DATA_HOME="$RESTORE_BASE" .venv/bin/python -m uvicorn app.main:app \
  --host 127.0.0.1 --port 8000 --no-access-log
```

In another terminal, from the repository's `frontend/`:

```bash
npm run dev
```

Open `http://127.0.0.1:5173`. Confirm the folders, notes, formatting, image positions and image rendering. Make an edit, wait for Saved, reload and confirm it persists. Original identifiers are preserved, so the browser's preferred-note ID can still work; if not, select the restored note from the tree. Changing the environment for this command does not move or replace the original profile.

For a schema-4 or schema-5 backup, also open **Manage templates** and create a test note from a restored custom template. Check its formatting and images; the restored template can remain usable even if its original source note was deleted before backup.

**A backup is verified for recovery only after a restore/open drill.** M5's automated drill performs that sequence in isolated temporary profiles and checks rendered BlockNote formatting plus image decoding.

## Failures and limits

- Backend running: stop every instance, then retry. Never bypass the lock or delete its file to force a backup.
- Missing/corrupt image or invalid DB: retain the original and any earlier good backup; investigate before retrying. The tool does not silently skip broken data or repair it.
- Existing destination: choose a new path. No original directory is removed automatically.
- Write/disk-full error: command fails. Check available storage and retry at a new path after reviewing any failed staging destination.
- Abrupt power loss/forced tool termination may leave a staging or incomplete newly reserved destination. It was not reported successful. Retain the intact source/backup, and review that failed destination before choosing another path. Crash-durable publication, encryption, scheduled/cloud backup and backup migration are outside M5.

Normal application use, backup and restore require no network. Installing Python/npm packages and the Playwright test browser may require network access once.
