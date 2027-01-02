import { request } from './http';
import { createFolder } from './library';
import type { DirectoryData, Folder } from './library';
import type { TemplateSummary } from './templates';
import { ancestorIds } from './tree';

export interface Structure {
  version: 1;
  nodes: { name: string; parent: number | null }[];
}
export interface Definition extends TemplateSummary { tree: Structure }
export interface Capture { fingerprint: string; tree: Structure }
export interface Creation {
  name: string;
  parent: string | null;
  snapshot: DirectoryData;
  template?: Definition;
}

const base = '/api/folder-templates';
const path = (id: string) => base + '/' + encodeURIComponent(id);
const invalid = () => new Error('Unexpected folder template response. Refresh and review.');
function valid(row: TemplateSummary) {
  return row && typeof row.id === 'string' && !!row.id && typeof row.name === 'string' &&
    typeof row.builtin === 'boolean' && Number.isInteger(row.revision) && row.revision > 0;
}
function checkTree(tree: Structure) {
  if (tree?.version !== 1 || !Array.isArray(tree.nodes) || !tree.nodes.length || tree.nodes.length > 500) throw invalid();
  const depth: number[] = [];
  tree.nodes.forEach(({ name, parent }, i) => {
    if (typeof name !== 'string' || (i === 0 ? parent !== null :
      parent === null || !Number.isInteger(parent) || parent < 0 || parent >= i)) throw invalid();
    depth[i] = parent === null ? 1 : depth[parent] + 1;
    if (depth[i] > 32) throw invalid();
  });
}

export async function listStructures(signal?: AbortSignal) {
  const rows = await request<TemplateSummary[]>(base, {}, signal);
  if (!Array.isArray(rows) || !rows.every(valid)) throw invalid();
  return rows;
}

export async function definition(row: TemplateSummary, signal?: AbortSignal) {
  const item = await request<Definition>(path(row.id), {}, signal);
  if (!valid(item) || item.id !== row.id || item.revision !== row.revision ||
      item.builtin !== row.builtin || item.name !== row.name) throw new Error('Template changed. Refresh templates and review.');
  checkTree(item.tree);
  return item;
}

export async function capturePreview(source: string, signal: AbortSignal) {
  const result = await request<Capture>(base + '/capture-preview/' + encodeURIComponent(source), {}, signal);
  checkTree(result.tree);
  if (!/^[a-f0-9]{64}$/.test(result.fingerprint)) throw invalid();
  return result;
}

export type Change =
  | { kind: 'capture'; source: string; preview: Capture; name: string }
  | { kind: 'rename'; item: Definition; name: string }
  | { kind: 'delete'; item: Definition };

export async function changeTemplate(change: Change) {
  if (change.kind === 'delete') {
    const result = await request<void>(path(change.item.id), {
      method: 'DELETE', body: JSON.stringify({ revision: change.item.revision }),
    });
    if (result !== undefined) throw invalid();
    return;
  }
  const result = change.kind === 'capture'
    ? await request<TemplateSummary>(base, { method: 'POST', body: JSON.stringify({
      name: change.name, source_folder_id: change.source, fingerprint: change.preview.fingerprint,
    }) })
    : await request<TemplateSummary>(path(change.item.id), { method: 'PATCH',
      body: JSON.stringify({ name: change.name, revision: change.item.revision }) });
  if (!valid(result) || result.builtin || result.name !== change.name || (change.kind === 'capture'
    ? result.revision !== 1 : result.id !== change.item.id || result.revision !== change.item.revision + 1)) throw invalid();
  return result;
}

export async function createStructure({ name, parent, snapshot, template }: Creation) {
  if (!template) {
    const result = parent ? await createFolder(name, parent, ancestorIds(snapshot, parent).slice(1))
      : await createFolder(name, null);
    if (!result?.id || result.parent_id !== parent) throw invalid();
    return result.id;
  }
  const result = await request<{ root_folder_id: string; created_folders: number; parent_id: string | null }>(
    path(template.id) + '/folders', { method: 'POST', body: JSON.stringify({
      revision: template.revision, name, parent_id: parent, ancestor_ids: ancestorIds(snapshot, parent).slice(1),
    }) });
  if (typeof result?.root_folder_id !== 'string' || !result.root_folder_id || result.parent_id !== parent ||
    result.created_folders !== template.tree.nodes.length) throw invalid();
  return result.root_folder_id;
}

// Only a candidate match. Even an identical tree cannot prove who created it.
export function compareCreation(plan: Creation, current: DirectoryData) {
  const children = new Map<string | null, Folder[]>();
  for (const folder of current.folders) {
    const list = children.get(folder.parent_id) ?? [];
    list.push(folder); children.set(folder.parent_id, list);
  }
  const roots = (children.get(plan.parent) ?? []).filter((row) => row.name === (plan.template ? plan.name : plan.name.trim()));
  const expected = plan.template?.tree.nodes ?? [{ name: plan.name, parent: null }];
  const matches = roots.filter((root) => {
    const actual = [root];
    const offsets = new Map<number, number>();
    for (let i = 1; i < expected.length; i++) {
      const parent = expected[i].parent!;
      const offset = offsets.get(parent) ?? 0;
      const child = children.get(actual[parent].id)?.[offset];
      if (child?.name !== expected[i].name) return false;
      actual.push(child); offsets.set(parent, offset + 1);
    }
    return actual.every((node, i) => (children.get(node.id)?.length ?? 0) === (offsets.get(i) ?? 0));
  });
  const moved = ancestorIds(plan.snapshot, plan.parent).join('/') !== ancestorIds(current, plan.parent).join('/');
  return (moved ? 'Destination moved or missing. ' : '') + '“' + plan.name + '” at this destination · ' +
    roots.length + ' matching names · ' + matches.length + ' matching structures. ' +
    roots.slice(0, 5).map((row) => row.id.slice(-8) + (matches.includes(row) ? ' matches.' : ' differs.')).join(' ');
}

export async function compareChange(change: Change, signal: AbortSignal) {
  const rows = await listStructures(signal);
  if (change.kind !== 'capture') {
    const row = rows.find((item) => item.id === change.item.id);
    if (!row) return 'The selected template is absent.';
    const same = change.kind === 'rename' && row.revision === change.item.revision + 1 && row.name === change.name;
    return 'Current template “' + row.name + '” · revision ' + row.revision +
      (same ? ' matches the proposed rename.' : '. Review this version.');
  }
  const candidates = rows.filter((row) => !row.builtin && row.name === change.name);
  // A name is not unique. Bound both work and response size on large inventories.
  const checked = await Promise.all(candidates.slice(0, 5).map(async (row) => {
    const { tree } = await definition(row, signal);
    const expected = change.preview.tree.nodes;
    const match = tree.nodes.length === expected.length && tree.nodes.every((node, i) =>
      node.name === expected[i].name && node.parent === expected[i].parent);
    return { row, match };
  }));
  return '“' + change.name + '” · ' + candidates.length + ' matching names · ' +
    checked.filter((entry) => entry.match).length + ' matching structures. ' +
    checked.map(({ row, match }) => row.id.slice(-8) + (match ? ' matches.' : ' differs.')).join(' ') +
    (candidates.length > checked.length ? ' Only the first five checked. Review the rest in Manage templates.' : '');
}

// One small warning in this web profile, never a request body or replay queue.
// The library and template inventory remain authoritative after a restart.
const markerKey = 'cyrnava.folder-change.v1';
let volatileMarker: string | null = null;
export function pendingFolderChange() {
  if (volatileMarker) return volatileMarker;
  try { return localStorage.getItem(markerKey); } catch { return null; }
}
export function markFolderChange(kind: 'create' | Change['kind']) {
  const marker = kind + '/' + crypto.randomUUID();
  try { localStorage.setItem(markerKey, marker); } catch { volatileMarker = marker; }
  return marker;
}
export function clearFolderChange(marker: string) {
  if (volatileMarker === marker) volatileMarker = null;
  try { if (localStorage.getItem(markerKey) === marker) localStorage.removeItem(markerKey); } catch { /* Keep the warning. */ }
}
