# CyrNava v0.1.4 · Reusable folder templates

Build the same folder structure again without copying the contents of the original folders.

1. Select a folder, choose **Save folder as template** and review the hierarchy. Only names and relationships are saved.
2. Choose **New folder**, a destination and a saved **Starting structure**. Click and release the destination picker to browse and scroll. Press Escape to dismiss it without selecting a different location.
3. Enter the new root name, preview the tree and choose **Create**. A name conflict or failed transaction leaves the existing structure intact. If a response is interrupted, refresh and inspect the result before trying again.
4. Rename or remove saved structures in **Manage templates → Folder templates**. Existing folders and note templates remain independent.

## Before updating

Read the [installation instructions](https://github.com/xCerillion/CyrNava/blob/v0.1.4/README.md#fresh-installation) or [update guide](https://github.com/xCerillion/CyrNava/blob/v0.1.4/README.md#update-an-existing-installation). The supported direct update starts at the verified v0.1.3 source-online desktop installation. Earlier versions need separate review. Dependency versions are unchanged.

Wait for saved edits and uploads to finish, close CyrNava and verify a private backup of the full profile and Drive state. Keep your keyring, prior release and recovery tools. Allow space for multiple copies. The updater verifies a backup and migrates a copy of the active workspace to schema 6, preserving the schema-5 original and inactive generations. Check the selected workspace, saved content and preferences before resuming work.

## Recovery

An interrupted transaction blocks startup. Preserve the journal and use the [verified recovery procedure](https://github.com/xCerillion/CyrNava/blob/v0.1.4/docs/native-installation.md#manual-source-updates-recovery-and-uninstall). Cross-schema rollback requires explicitly selecting the retained application and its compatible workspace. Restoring a backup is separate. Each generation retains its own edits. No changes are automatically merged, synchronized or converted back to schema 5.
