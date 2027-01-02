import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { FolderDialog } from './FolderDialog';
import { compareChange, compareCreation, pendingFolderChange } from '../folderTemplates';
import type { Definition, Structure } from '../folderTemplates';

const tree: Structure = { version: 1, nodes: [{ name: 'Archive', parent: null }, { name: 'Art', parent: 0 }] };
const row = { name: 'Library', id: 'custom:one', revision: 2, builtin: false };
const item: Definition = { ...row, tree };
const preview = { tree, fingerprint: 'b'.repeat(64) };
const data = { notes: [], folders: [] };
const props = { data, refresh: async () => data, onClose: vi.fn(), onNotes: vi.fn(), onCreated: vi.fn() };
const respond = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
beforeEach(() => { vi.clearAllMocks(); vi.stubGlobal('fetch', vi.fn()); });

it('compares complete ordered structures in the intended parent, including duplicate ordinary roots', () => {
  const folder = (id: string, name: string, parent_id: string | null = null) =>
    ({ id, name, parent_id, sort_order: 0, created_at: '', updated_at: '' });
  const plan = { snapshot: data, parent: null, name: 'Copy' };
  const current = { ...data, folders: [folder('a', 'Copy'), folder('b', 'Copy'), folder('c', 'Art', 'b')] };
  expect(compareCreation({ ...plan, name: ' Copy ' }, current)).toContain('2 matching names · 1 matching structures');
  expect(compareCreation({ ...plan, template: item }, current)).toContain('b matches');
  current.folders.push(folder('d', 'Other', 'c'));
  expect(compareCreation({ ...plan, template: item }, current)).toContain('0 matching structures');
});

it('bounds ambiguous capture reads and differentiates candidate definitions', async () => {
  const rows = Array.from({ length: 7 }, (_, i) => ({ ...row, id: 'item' + i }));
  vi.mocked(fetch).mockResolvedValueOnce(respond(rows));
  for (const candidate of rows) vi.mocked(fetch).mockResolvedValueOnce(respond({ ...candidate,
    tree: candidate.id === 'item1' ? tree : { ...tree, nodes: tree.nodes.slice(0, 1) } }));
  const result = await compareChange({ kind: 'capture', name: row.name, preview, source: 'f' }, new AbortController().signal);
  expect(result).toContain('7 matching names · 1 matching structures');
  expect(result).toContain('item1 matches'); expect(result).toContain('Only the first five');
  expect(fetch).toHaveBeenCalledTimes(6);
});

it('checks rename by identity, exact revision and name and delete by absence', async () => {
  const signal = new AbortController().signal;
  vi.mocked(fetch).mockResolvedValueOnce(respond([{ ...row, name: 'Spring', revision: 3 }]))
    .mockResolvedValueOnce(respond([{ ...row, name: 'Spring', revision: 4 }])).mockResolvedValueOnce(respond([]));
  const rename = { kind: 'rename' as const, item, name: 'Spring' };
  expect(await compareChange(rename, signal)).toContain('matches');
  expect(await compareChange(rename, signal)).toContain('Review');
  expect(await compareChange({ kind: 'delete', item }, signal)).toContain('absent');
});

it('protects built-ins in management and ignores obsolete detail responses', async () => {
  const fixed = { ...row, id: 'builtin:test', builtin: true, name: 'Example' };
  let finish!: (response: Response) => void;
  vi.mocked(fetch).mockResolvedValueOnce(respond([row, fixed]))
    .mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }))
    .mockResolvedValueOnce(respond({ ...fixed, tree }));
  render(<FolderDialog {...props} state={{ mode: 'manage' }} />);
  await screen.findByText('Example (built-in)');
  const select = screen.getByLabelText('Available folder templates');
  fireEvent.change(select, { target: { value: row.id } });
  fireEvent.change(select, { target: { value: fixed.id } });
  expect(await screen.findByLabelText('Template name')).toBeDisabled();
  finish(respond(item));
  await waitFor(() => expect(screen.getByLabelText('Template name')).toHaveValue('Example'));
  expect(screen.queryByRole('button', { name: /Delete|Rename/ })).toBeNull();
  expect(fetch).toHaveBeenCalledWith('/api/folder-templates/builtin%3Atest', expect.anything());
});

it('requires a fresh preview after source invalidation and identifies confirmed database refusals', async () => {
  vi.mocked(fetch).mockResolvedValueOnce(respond(preview))
    .mockResolvedValueOnce(respond({ detail: 'Invalid structure' }, 422))
    .mockResolvedValueOnce(respond({ ...preview, fingerprint: 'e'.repeat(64) }))
    .mockResolvedValueOnce(respond({ detail: 'Local database unavailable' }, 503));
  render(<FolderDialog {...props} state={{ mode: 'capture', source: 'f' }} />);
  await screen.findByText('2 folders');
  fireEvent.change(screen.getByLabelText('Template name'), { target: { value: row.name } });
  const save = screen.getByText('Save template'); fireEvent.click(save);
  await screen.findByText('Invalid structure'); expect(save).toBeDisabled();
  fireEvent.click(screen.getByText('Refresh preview'));
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  await screen.findByText('Local database unavailable');
  expect(pendingFolderChange()).toBeNull(); expect(save).toBeEnabled();
  expect(JSON.parse(vi.mocked(fetch).mock.lastCall![1]!.body as string)).toEqual({
    source_folder_id: 'f', name: row.name, fingerprint: 'e'.repeat(64),
  });
});

it('keeps an interrupted write warning across remount without storing source data or replaying', async () => {
  vi.mocked(fetch).mockResolvedValueOnce(respond(preview)).mockReturnValueOnce(new Promise(() => {}))
    .mockResolvedValueOnce(respond([]));
  const view = render(<FolderDialog {...props} state={{ mode: 'capture', source: 'f' }} />);
  await screen.findByText('2 folders');
  fireEvent.change(screen.getByLabelText('Template name'), { target: { value: row.name } });
  fireEvent.click(screen.getByText('Save template'));
  expect(pendingFolderChange()).toMatch(/^capture\/[a-f0-9-]{36}$/);
  view.unmount();
  render(<FolderDialog {...props} state={{ mode: 'create', parent: null }} />);
  await screen.findByText(/No folder templates/);
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Books' } });
  expect(screen.getByText('Create')).toBeDisabled();
  vi.mocked(fetch).mockRejectedValueOnce(new Error('Offline')).mockResolvedValueOnce(respond([row]));
  fireEvent.click(screen.getByText('Check previous change'));
  await screen.findByText(/Cannot reach/);
  expect(screen.queryByText('I reviewed the previous change')).toBeNull();
  expect(screen.getByText('Create')).toBeDisabled();
  fireEvent.click(screen.getByText('Check previous change'));
  fireEvent.click(await screen.findByText('I reviewed the previous change'));
  expect(screen.getByText('Create')).toBeEnabled(); expect(fetch).toHaveBeenCalledTimes(5);
  expect(vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
});

it('renders the supported limit with long Unicode labels and a 32-level branch', async () => {
  const nodes = Array.from({ length: 500 }, (_, i) => ({ name: '語'.repeat(190) + i, parent: i ? Math.min(30, i - 1) : null }));
  vi.mocked(fetch).mockResolvedValueOnce(respond({ ...preview, tree: { version: 1, nodes } }));
  const { container } = render(<FolderDialog {...props} state={{ mode: 'capture', source: 'f' }} />);
  await screen.findByText('500 folders');
  expect(container.querySelectorAll('li')).toHaveLength(500);
  expect(container.querySelectorAll('details')).toHaveLength(31);
});

it('requires a library refresh after ambiguous ordinary creation even without persistent storage', async () => {
  const storage = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('No storage'); });
  const refresh = vi.fn().mockRejectedValueOnce(new Error('Offline')).mockRejectedValueOnce(new Error('Cannot read library'))
    .mockResolvedValue(data);
  vi.mocked(fetch).mockResolvedValueOnce(respond([])).mockRejectedValueOnce(new Error('Lost')).mockResolvedValueOnce(respond([]));
  const create = <FolderDialog {...props} refresh={refresh} state={{ mode: 'create', parent: null }} />;
  try {
    const first = render(create);
    await screen.findByText(/No folder templates/);
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Spring' } });
    fireEvent.click(screen.getByText('Create')); await screen.findByText(/Outcome unconfirmed/);
    first.unmount(); render(create);
    fireEvent.click(screen.getByText('Check previous change')); await screen.findByText('Cannot read library');
    expect(screen.queryByText('I reviewed the previous change')).toBeNull();
    fireEvent.click(screen.getByText('Check previous change'));
    fireEvent.click(await screen.findByText('I reviewed the previous change'));
    expect(refresh).toHaveBeenCalledTimes(3); expect(pendingFolderChange()).toBeNull();
  } finally { storage.mockRestore(); }
});
