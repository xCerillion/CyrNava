import { useEffect, useMemo, useRef, useState } from 'react';
import { ApiError } from '../http';
import { capturePreview, changeTemplate, compareChange, compareCreation, createStructure, definition, listStructures } from '../folderTemplates';
import { clearFolderChange, markFolderChange, pendingFolderChange } from '../folderTemplates';
import type { Capture, Change, Creation, Definition, Structure } from '../folderTemplates';
import type { DirectoryData } from '../library';
import type { TemplateSummary } from '../templates';
import { visibleRows } from '../tree';
import { Icon } from './Icon';

export type FolderState = { mode: 'create'; parent: string | null } | { mode: 'capture'; source: string } | { mode: 'manage' };

interface Props {
  state: FolderState;
  data: DirectoryData;
  refresh: () => Promise<DirectoryData>;
  onClose: (notice?: string) => void;
  onCreated: (id: string, tree?: DirectoryData) => void;
  onNotes: () => void;
}

function Preview({ tree, root }: { tree: Structure; root?: string }) {
  const children = tree.nodes.map((): number[] => []);
  tree.nodes.forEach(({ parent }, i) => { if (parent !== null) children[parent].push(i); });
  function branch(i: number, depth: number): React.ReactNode {
    const label = <><Icon name="folder" />{i === 0 && root !== undefined ? root || 'Folder name' : tree.nodes[i].name}</>;
    return <li key={i}>{children[i].length ? <details open>
      <summary>{label}</summary>
      <ul className={depth >= 6 ? 'deep' : undefined}>{children[i].map((child) => branch(child, depth + 1))}</ul>
    </details> : <span>{label}</span>}</li>;
  }
  return <section className="structure-preview" aria-label="Hierarchy preview">
    <div><strong>Preview</strong><span>{tree.nodes.length} {tree.nodes.length === 1 ? 'folder' : 'folders'}</span></div>
    <ul tabIndex={0} aria-label="Folder hierarchy">{branch(0, 0)}</ul>
  </section>;
}

// Only construct the full path for the active destination. A workspace can be
// much deeper than a template and may have thousands of nested destinations.
function destinations(data: DirectoryData) {
  const rows = visibleRows({ folders: data.folders, notes: [] }, new Set(), true);
  return rows.map(({ item, depth }) => <option key={item.value.id} value={item.value.id}>
    {'  '.repeat(Math.min(10, depth))}{depth > 0 ? '↳ ' : ''}{item.kind === 'folder' && item.value.name}
  </option>);
}
function breadcrumb(data: DirectoryData, parent: string | null) {
  const folders = new Map(data.folders.map((folder) => [folder.id, folder]));
  const parts = [];
  let current = parent;
  while (current && parts.length <= folders.size) {
    const folder = folders.get(current);
    if (!folder) return null;
    parts.push(folder.name); current = folder.parent_id;
  }
  return current ? null : ['Workspace root', ...parts.reverse()].join(' / ');
}

const message = (error: unknown) => error instanceof Error ? error.message : 'Cannot read folder templates.';
type Review = { kind: 'create'; plan: Creation } | Change;
export function FolderDialog({ state, data, refresh, onClose, onCreated, onNotes }: Props) {
  const create = state.mode === 'create';
  const manage = state.mode === 'manage';
  const source = state.mode === 'capture' ? state.source : '';
  const modal = useRef<HTMLDialogElement>(null);
  const [snapshot, setSnapshot] = useState(data);
  const [parent, setParent] = useState(create ? state.parent : null);
  const options = useMemo(() => create && destinations(snapshot), [create, snapshot]);
  const location = useMemo(() => breadcrumb(snapshot, parent), [snapshot, parent]);
  const [rows, setRows] = useState<TemplateSummary[]>();
  const [selected, setSelected] = useState('');
  const [item, setItem] = useState<Definition>();
  const [preview, setPreview] = useState<Capture>();
  const [input, setInput] = useState<string>();
  const [error, setError] = useState('');
  const [readError, setReadError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [stale, setStale] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [review, setReview] = useState<Review>();
  const [attempt, setAttempt] = useState(0);
  const pending = useRef(false);
  const [checked, setChecked] = useState(false);
  const marker = useRef('');
  const checking = useRef<AbortController | null>(null);
  const [interrupted, setInterrupted] = useState(pendingFolderChange);
  const [inspection, setInspection] = useState('');
  const duplicates = useMemo(() => {
    const names = new Set<string>();
    const repeats = new Set<string>();
    for (const row of rows ?? []) {
      if (names.has(row.name)) repeats.add(row.name);
      names.add(row.name);
    }
    return repeats;
  }, [rows]);
  const current = rows?.find((row) => row.id === selected);
  const tree = preview?.tree ?? item?.tree;
  const name = input ?? (create ? item?.tree.nodes[0].name : item?.name) ?? '';
  const locked = busy || !!review;
  const canSubmit = !interrupted && !locked && !stale && !!name.trim() && !confirm &&
    (source ? !!preview : manage ? item && !item.builtin && name !== item.name : !!location && (!selected || !!item));

  useEffect(() => {
    const dialog = modal.current!;
    dialog.showModal();
    dialog.querySelector<HTMLElement>('input, select')?.focus();
    return () => { checking.current?.abort(); dialog.close(); };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    async function read() {
      if (source) {
        const result = await capturePreview(source, signal);
        if (!signal.aborted) setPreview(result);
      } else {
        const result = await listStructures(signal);
        if (!signal.aborted) setRows(result);
      }
    }
    void read().catch((problem) => { if (!signal.aborted) setReadError(message(problem)); });
    return () => controller.abort();
  }, [source, attempt]);
  useEffect(() => {
    if (!current) return;
    const controller = new AbortController();
    void definition(current, controller.signal).then((result) => {
      if (!controller.signal.aborted) setItem(result);
    }).catch((problem) => { if (!controller.signal.aborted) setReadError(message(problem)); });
    return () => controller.abort();
  }, [current]);

  function choose(id: string) {
    setSelected(id); setItem(undefined); setReadError(''); if (!stale) setError(''); setNotice(''); setConfirm(false);
    if (manage) setInput(undefined);
  }
  async function run(action: () => Promise<void>) {
    if (pending.current) return;
    pending.current = true; setBusy(true); setError(''); setNotice('');
    try { await action(); }
    catch (problem) { setError(message(problem)); }
    finally { pending.current = false; setBusy(false); }
  }
  async function reload() {
    if (create) setSnapshot(await refresh());
    setRows(undefined); setItem(undefined); setPreview(undefined); setReadError('');
    setConfirm(false); setStale(false); setAttempt((value) => value + 1);
    if (manage) choose('');
  }
  async function inspectInterruption() {
    if (interrupted?.startsWith('create/')) {
      const latest = await refresh();
      setSnapshot(latest);
      setInspection('Library refreshed · ' + latest.folders.length + ' folders. Check the destination before continuing.');
    } else {
      const latest = await listStructures();
      if (!source) {
        choose(''); setRows(latest);
      }
      setInspection('Inventory refreshed · ' + latest.length + ' folder templates. Check Manage templates before continuing.');
    }
  }
  async function reconcile(operation: Review) {
    setReview(operation);
    setChecked(false);
    checking.current = new AbortController();
    try {
      const result = operation.kind === 'create' ? compareCreation(operation.plan, await refresh()) : await compareChange(operation, checking.current.signal);
      setChecked(true);
      setError('Outcome unconfirmed. ' + result + ' Inspect before starting another operation.');
    } catch { setError('Outcome unconfirmed. Refresh failed. Check again before starting another operation.'); }
  }
  async function submit(operation: Review) {
    const prior = pendingFolderChange();
    if (prior) { setInspection(''); setInterrupted(prior); return; }
    marker.current = markFolderChange(operation.kind);
    let root: string | undefined;
    let updated: TemplateSummary | undefined;
    try {
      if (operation.kind === 'create') root = await createStructure(operation.plan);
      else updated = await changeTemplate(operation);
    } catch (problem) {
      const rejected = problem instanceof ApiError && (
        (problem.status >= 400 && problem.status < 500 && problem.status !== 408) ||
        (problem.status === 503 && problem.message === 'Local database unavailable'));
      if (!rejected) {
        await reconcile(operation); return;
      }
      clearFolderChange(marker.current);
      setError(problem.message);
      setConfirm(false);
      if ([403, 404, 409].includes(problem.status) || (source && problem.status === 422)) setStale(true);
      return;
    }
    clearFolderChange(marker.current);
    // Past this point only reads can fail. Never offer a replay of the write.
    if (root) {
      try { onCreated(root, await refresh()); }
      catch { onCreated(root); }
      return;
    }
    const completed = operation.kind === 'capture' ? 'Folder template saved.' :
      operation.kind === 'delete' ? 'Folder template deleted.' : 'Folder template renamed.';
    try {
      const result = await listStructures();
      if (!manage) { onClose(completed); return; }
      choose(updated?.id ?? ''); setRows(result); setNotice(completed);
    } catch { onClose(completed + ' Refresh failed. Reopen Manage templates to reload the list.'); }
  }
  function save() {
    if (!canSubmit) return;
    if (create) return submit({ kind: 'create', plan: { name, parent, snapshot, template: item } });
    if (preview) return submit({ kind: 'capture', source, preview, name });
    if (item) return submit({ kind: 'rename', item, name });
  }
  const title = create ? 'New folder' : manage ? 'Manage templates' : 'Save folder as template';
  const showName = !manage || !!item;
  const field = <div>
    <label htmlFor="structure-name">{create ? 'Name' : 'Template name'}</label>
    <input id="structure-name" value={name} maxLength={200} required disabled={locked || confirm || (manage && item?.builtin)}
      onChange={(event) => setInput(event.target.value)} />
  </div>;
  return <dialog ref={modal} className="folder-dialog" aria-labelledby="folder-title"
    onCancel={(event) => { event.preventDefault(); if (!pending.current || review) onClose(); }}>
    <h2 id="folder-title">{title}</h2>
    <form onSubmit={(event) => { event.preventDefault(); if (canSubmit) void run(async () => save()); }}>
      {manage && <div className="template-switch">
        <button type="button" className="secondary" disabled={busy} onClick={onNotes}>Note templates</button>
        <button type="button" aria-pressed="true" disabled>Folder templates</button>
      </div>}
      {create && <>
        {field}
        <div><label htmlFor="structure-parent">Destination folder</label>
          <select id="structure-parent" disabled={locked} value={parent ?? ''} onChange={(event) => setParent(event.target.value || null)}>
            <option value="">Workspace root</option>
            {!location && <option disabled value={parent!}>Unavailable destination</option>}
            {options}
          </select>
          {parent && <p className="hint">{location ?? 'Destination unavailable. Choose a new location.'}</p>}
        </div>
      </>}
      {!source && <div>
        <label htmlFor="structure-list">{create ? 'Starting structure' : 'Available folder templates'}</label>
        <select id="structure-list" disabled={locked || !rows} value={selected} onChange={(event) => choose(event.target.value)}>
          <option value="">{create ? 'Empty folder' : 'Select a template'}</option>
          {selected && !current && <option disabled value={selected}>Template unavailable</option>}
          {rows?.map((row) => <option key={row.id} value={row.id}>{row.name}{duplicates.has(row.name) ? ' · ' + row.id.slice(-8) : ''}{row.builtin ? ' (built-in)' : ''}</option>)}
        </select>
        {rows?.length === 0 && <p className="hint">No folder templates yet. Select a folder and choose Save folder as template.</p>}
      </div>}
      {!create && showName && field}
      {source && <p>Only the folder structure is saved. Notes, images and settings stay in the workspace.</p>}
      {manage && item?.builtin && <p>Built-in templates cannot be renamed or deleted.</p>}
      {tree && <Preview key={selected} tree={tree} root={create ? name : undefined} />}
      {!readError && (source ? !preview : !rows || (current && !item)) && <p role="status">Loading templates…</p>}
      {interrupted && <div>
        <p role="alert">A previous folder change was interrupted. Refresh and review before continuing.</p>
        {inspection ? <>
          <p role="status">{inspection}</p>
          <button type="button" className="secondary" disabled={busy} onClick={() => {
            clearFolderChange(interrupted); setInterrupted(pendingFolderChange());
          }}>I reviewed the previous change</button>
        </> : <button type="button" className="secondary" disabled={busy}
          onClick={() => void run(inspectInterruption)}>Check previous change</button>}
      </div>}
      {notice && <p role="status">{notice}</p>}
      {readError && <p role="alert">{readError}</p>}
      {error && <p role="alert">{error}</p>}
      {confirm && !review && <p>Delete “{item?.name}”? Previously created folders will remain unchanged.</p>}
      <div className="dialog-actions">
        {review ? <button type="button" disabled={busy} onClick={() => void run(() => reconcile(review))}>Check again</button>
          : (readError || stale || manage) && <button type="button" className="secondary" disabled={busy}
            onClick={() => void run(reload)}>{manage ? 'Refresh templates' : 'Refresh preview'}</button>}
        {manage && item && !item.builtin && !review && !interrupted && (confirm ? <>
          <button type="button" className="danger" disabled={busy || stale}
            onClick={() => void run(() => submit({ kind: 'delete', item }))}>Delete template permanently</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => setConfirm(false)}>Keep template</button>
        </> : <button type="button" className="danger" disabled={busy || stale} onClick={() => setConfirm(true)}>Delete template</button>)}
        <button type="button" className="secondary" disabled={busy && !review} onClick={() => {
          if (review && !busy && checked) clearFolderChange(marker.current);
          onClose();
        }}>{manage ? 'Close templates' : review ? 'Close' : 'Cancel'}</button>
        {showName && !confirm && !review && (!manage || !item?.builtin) && <button type="submit" disabled={!canSubmit}>
          {create ? 'Create' : manage ? 'Rename template' : 'Save template'}
        </button>}
      </div>
    </form>
  </dialog>;
}
