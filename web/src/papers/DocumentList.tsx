import { useEffect, useState, type MouseEvent } from 'react';
import { go, useParams, withParams } from '../url';
import { isWaiting, listDocuments, readAgain, type DocumentList as Result, type PaperDocument } from './api';
import { BulkTags } from './BulkTags';
import { day, statusText, words } from './format';

const OPERATORS = { contains: 'contains', eq: 'is', lt: 'is before / under', gt: 'is after / over' };

/** The API query for the filters in the page address. */
function toQuery(params: URLSearchParams): string {
  const query = new URLSearchParams();
  const [q, type, subject, tag, state, field, value] = ['q', 'type', 'subject', 'tag', 'state', 'field', 'value'].map((name) => params.get(name)?.trim());
  if (q) query.set('q', q);
  if (type) query.append('filter', `doc_type:eq:${type}`);
  if (subject) query.append('filter', `subject:eq:${subject}`);
  if (tag) query.append('filter', `tag:eq:${tag}`);
  if (state !== 'all') query.append('filter', `state:eq:${state || 'current'}`);
  if (field && value) query.append('filter', `${field}:${params.get('op') ?? 'contains'}:${value}`);
  return query.toString();
}

export function DocumentList({ version, onUpload }: { version: number; onUpload: () => void }) {
  const params = useParams();
  const query = toQuery(params);
  const filtered = query !== toQuery(new URLSearchParams());
  const [result, setResult] = useState<Result>();
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let timer = 0;
    let current = true;
    const load = () =>
      listDocuments(new URLSearchParams(query)).then(
        (next) => {
          if (!current) return;
          setResult(next);
          setError('');
          if (next.documents.some(isWaiting)) timer = window.setTimeout(load, 3000);
        },
        (e: Error) => current && setError(e.message),
      );
    timer = window.setTimeout(load, filtered ? 250 : 0); // wait for a pause in typing
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [query, filtered, version, attempt]);

  const [retryError, setRetryError] = useState('');
  function retry(id: string) {
    setRetryError('');
    readAgain(id).then(() => setAttempt((a) => a + 1), (e: Error) => setRetryError(e.message));
  }

  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const [tagging, setTagging] = useState(false);
  function pick(id: string, on: boolean) {
    const next = new Set(picked);
    if (on) next.add(id);
    else next.delete(id);
    setPicked(next);
  }

  const set = (changes: Record<string, string>) => go(withParams(changes), true);
  const get = (name: string) => params.get(name) ?? '';
  // Keep a chosen option in its menu even if no document has it any more.
  const options = (found: string[] = [], chosen: string, text = words) =>
    (chosen && !found.includes(chosen) ? [chosen, ...found] : found).map((key) => (
      <option key={key} value={key}>{text(key)}</option>
    ));

  return (
    <>
      <search className="filters">
        <input
          type="search" className="wide" placeholder="Search documents…" aria-label="Search documents"
          value={get('q')} onChange={(e) => set({ q: e.target.value })}
        />
        <select aria-label="Type" value={get('type')} onChange={(e) => set({ type: e.target.value })}>
          <option value="">All types</option>
          {options(result?.filters.docTypes, get('type'))}
        </select>
        {(get('subject') || (result && result.filters.subjects.length > 0)) && (
          <select aria-label="Subject" value={get('subject')} onChange={(e) => set({ subject: e.target.value })}>
            <option value="">All subjects</option>
            {options(result?.filters.subjects, get('subject'), (subject) => subject)}
          </select>
        )}
        {(get('tag') || (result && result.filters.tags.length > 0)) && (
          <select aria-label="Tag" value={get('tag')} onChange={(e) => set({ tag: e.target.value })}>
            <option value="">All tags</option>
            {options(result?.filters.tags, get('tag'), (tag) => tag)}
          </select>
        )}
        <select aria-label="Status" value={get('state')} onChange={(e) => set({ state: e.target.value })}>
          <option value="">Current</option>
          <option value="archived">Archived</option>
          <option value="all">Current and archived</option>
        </select>
        <select
          aria-label="Field" value={get('field')}
          onChange={(e) => set(e.target.value ? { field: e.target.value } : { field: '', op: '', value: '' })}
        >
          <option value="">Any field</option>
          {options(result?.filters.fieldKeys, get('field'))}
        </select>
        {get('field') && (
          <>
            <select aria-label="Condition" value={get('op') || 'contains'} onChange={(e) => set({ op: e.target.value })}>
              {Object.entries(OPERATORS).map(([op, label]) => <option key={op} value={op}>{label}</option>)}
            </select>
            <input
              aria-label="Value" value={get('value')} onChange={(e) => set({ value: e.target.value })}
              placeholder={/date/.test(get('field')) ? 'YYYY-MM-DD' : 'Value'}
            />
          </>
        )}
      </search>

      {retryError && <p role="alert" className="bad">{retryError}</p>}
      {error ? (
        <div role="alert" className="notice">
          <p>{error}</p>
          <button onClick={() => { setError(''); setAttempt(attempt + 1); }}>Try again</button>
        </div>
      ) : !result ? (
        <Skeleton />
      ) : result.documents.length > 0 ? (
        <>
          <BulkTags
            documents={result.documents} picked={picked} known={result.filters.tags} busy={tagging}
            onBusy={setTagging} onPick={setPicked} onDone={() => setAttempt((a) => a + 1)}
          />
          <ul className="files">
            {result.documents.map((d) => (
              <Row
                key={d.documentId} document={d} onRetry={retry}
                picked={picked.has(d.documentId)} disabled={tagging} onPick={(on) => pick(d.documentId, on)}
              />
            ))}
          </ul>
        </>
      ) : filtered || result.total > 0 ? (
        <div className="notice">
          <p>{filtered ? 'No documents match.' : 'All your documents are archived.'}</p>
          <button onClick={() => go(filtered ? '/' : '/?state=all', true)}>{filtered ? 'Clear filters' : 'Show them'}</button>
        </div>
      ) : (
        <div className="notice">
          <p>No documents yet. Upload a passport, a bill or anything else to start.</p>
          <button className="primary" onClick={onUpload}>Upload a document</button>
        </div>
      )}
    </>
  );
}

interface RowProps {
  document: PaperDocument;
  onRetry: (id: string) => void;
  picked: boolean;
  disabled: boolean;
  onPick: (picked: boolean) => void;
}

function Row({ document, onRetry, picked, disabled, onPick }: RowProps) {
  const url = withParams({ document: document.documentId });
  function open(event: MouseEvent) {
    if (event.metaKey || event.ctrlKey || event.shiftKey) return; // open in a new tab
    event.preventDefault();
    go(url);
  }
  const status = statusText(document);
  return (
    <li>
      <label className="check pick">
        <input
          type="checkbox" aria-label={`Select ${document.name}`} checked={picked} disabled={disabled}
          onChange={(e) => onPick(e.target.checked)}
        />
      </label>
      <a href={url} onClick={open}>
        <span className="name">{document.name}</span>
        <span className={status ? 'side muted' : 'side'}>
          {status || (document.docType && words(document.docType))}
        </span>
        <span className="muted second">
          {[
            document.state === 'archived' && 'Archived',
            document.subject,
            document.secondaryName,
            document.tags.join(', '),
            document.expiryDate && `Expires ${day(document.expiryDate)}`,
            document.files.length > 1 && `${document.files.length} files`,
          ].filter(Boolean).join(' · ')}
        </span>
        <span className="muted side">{day(document.createdAt)}</span>
      </a>
      {document.status === 'failed' && (
        <button className="small" aria-label={`Try again to read ${document.name}`} onClick={() => onRetry(document.documentId)}>
          Try again
        </button>
      )}
    </li>
  );
}

function Skeleton() {
  return (
    <div role="status" aria-label="Loading documents">
      <ul className="files" aria-hidden="true">
        {[60, 45, 70, 50].map((width) => (
          <li key={width} className="skeleton">
            <span style={{ width: `${width / 2}%` }} />
            <span style={{ width: `${width}%` }} />
          </li>
        ))}
      </ul>
    </div>
  );
}
