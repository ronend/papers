import { useState, type FormEvent } from 'react';
import { addTags, type PaperDocument } from './api';

interface Props {
  /** The documents on screen. Only these are tagged, even if others were picked before a filter hid them. */
  documents: PaperDocument[];
  picked: ReadonlySet<string>;
  known: string[];
  busy: boolean;
  onBusy: (busy: boolean) => void;
  onPick: (picked: ReadonlySet<string>) => void;
  /** Called after trying, even if it failed, because some documents may have changed. */
  onDone: () => void;
}

const count = (n: number) => (n === 1 ? '1 document' : `${n} documents`);

/** Selects all documents, and adds tags to the selected ones. */
export function BulkTags({ documents, picked, known, busy, onBusy, onPick, onDone }: Props) {
  const [draft, setDraft] = useState('');
  const [error, setError] = useState('');
  const [done, setDone] = useState('');
  const ids = documents.map((d) => d.documentId).filter((id) => picked.has(id));
  const all = ids.length === documents.length;

  function clear() {
    onPick(new Set());
    setDraft('');
    setError('');
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    const tags = draft.split(',').map((tag) => tag.trim()).filter(Boolean);
    if (busy || !tags.length) return;
    onBusy(true);
    setError('');
    setDone('');
    try {
      await addTags(ids, tags);
      clear();
      setDone(`Tagged ${count(ids.length)}.`);
    } catch (e) {
      setError((e as Error).message);
    }
    onBusy(false);
    onDone();
  }

  return (
    <div className="bulk">
      <label className="check pick">
        <input
          type="checkbox" checked={all} disabled={busy}
          ref={(box) => { if (box) box.indeterminate = ids.length > 0 && !all; }}
          onChange={() => (all ? clear() : onPick(new Set(documents.map((d) => d.documentId))))}
        />
        {ids.length ? `${ids.length} selected` : 'Select all'}
      </label>
      {ids.length > 0 && (
        <form className="edit" aria-label="Tag the selected documents" onSubmit={save} onKeyDown={(e) => e.key === 'Escape' && !busy && clear()}>
          <input
            aria-label="Tags to add" placeholder="Separate tags with commas" list="known-tags" required autoComplete="off"
            readOnly={busy} value={draft} onChange={(e) => setDraft(e.target.value)}
          />
          <datalist id="known-tags">{known.map((tag) => <option key={tag} value={tag} />)}</datalist>
          <button className="small primary" disabled={busy}>Add tags</button>
          <button type="button" className="small" disabled={busy} onClick={clear}>Cancel</button>
        </form>
      )}
      <span role="status" className="muted">{busy ? 'Tagging…' : ids.length === 0 && done}</span>
      {error && ids.length > 0 && <p role="alert" className="bad wide">{error}</p>}
    </div>
  );
}
