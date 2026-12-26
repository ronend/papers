import { useEffect, useMemo, useState } from 'react';
import { go, useParams, withParams } from '../url';
import {
  addField, correctDocument, deleteDocument, deleteFile, getDocument, getLink, isWaiting, labelFile, markItem, readAgain,
  type Changes, type DocumentDetails, type DocumentFile, type Field, type NewField,
} from './api';
import { AddField } from './AddField';
import { Editable } from './Editable';
import { day, masked, statusText } from './format';
import { CopyButton, Mark, Padlock } from './Icons';
import { LockContext, useUnlocked } from './lock';
import { Properties } from './Properties';
import { Upload } from './Upload';
import { Viewer } from './Viewer';

const MAX_FILES = 10;
const back = () => go(withParams({ document: '' }));

export function DocumentView({ id }: { id: string }) {
  const [document, setDocument] = useState<DocumentDetails>();
  const [error, setError] = useState('');
  const [adding, setAdding] = useState(false);
  const [unlocked, setUnlocked] = useState(false);
  const lock = useMemo(() => ({ unlocked, unsaved: new Set<string>() }), [unlocked]);
  const mayDiscard = () => lock.unsaved.size === 0 || window.confirm('Discard the changes you haven’t saved?');
  const [version, setVersion] = useState(0); // goes up when there is news to wait for

  useEffect(() => {
    let timer = 0;
    let current = true;
    const load = () =>
      getDocument(id).then(
        (next) => {
          if (!current) return;
          setDocument(next);
          if (isWaiting(next)) timer = window.setTimeout(load, 3000);
        },
        (e: Error) => current && setError(e.message),
      );
    load();
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [id, version]);

  async function remove() {
    if (!window.confirm(`Delete “${document!.name}”?`)) return;
    setError('');
    try {
      await deleteDocument(id);
      back();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  /** Show a changed document, and wait for it if it is being read again. */
  function update(next: DocumentDetails) {
    setDocument(next);
    if (isWaiting(next)) setVersion((v) => v + 1);
  }
  async function retry() {
    setError('');
    await readAgain(id).then(update, (e: Error) => setError(e.message));
  }
  const save = async (changes: Changes) => setDocument(await correctDocument(id, changes));

  const add = async (field: NewField) => setDocument(await addField(id, field));
  const mark = async (item: string, marked: boolean) => setDocument(await markItem(id, item, marked));

  const from = useParams().get('page') === 'subject' ? 'Subject' : 'Documents';
  const backButton = <button className="small" onClick={() => mayDiscard() && back()}>← {from}</button>;
  if (!document) {
    return (
      <>
        {backButton}
        {error
          ? <p role="alert" className="notice">{error}</p>
          : <div role="status" aria-label="Loading document" className="skeleton page"><span /><span /><span /></div>}
      </>
    );
  }

  const { files, status, extraction } = document;
  // A document that was read before keeps its details if reading it again fails.
  const neverRead = document.unread && extraction === null;
  const hasDetails = (status === 'ready' && !neverRead) || (status === 'failed' && extraction !== null);
  const showValues = hasDetails || (status !== 'processing' && (unlocked || document.fields.length > 0));
  const previews = (
    <div className="previews">
      {files.map((file, index) => (
        <FileView key={file.fileId} document={document} file={file} index={index} onChange={update} />
      ))}
    </div>
  );

  return (
    <LockContext value={lock}>
      <article>
        <div className="bar">
          {backButton}
          <div className="actions">
            {unlocked && (
              <>
                <button disabled={status === 'uploading' || files.length >= MAX_FILES} onClick={() => setAdding(true)}>
                  Add files
                </button>
                <button className="danger" onClick={remove}>Delete</button>
              </>
            )}
            <button
              className={unlocked ? 'round primary' : 'round'} aria-label={unlocked ? 'Lock' : 'Unlock'}
              title={unlocked ? 'Lock' : 'Unlock to edit'} onClick={() => mayDiscard() && setUnlocked(!unlocked)}
            >
              <Padlock open={unlocked} />
            </button>
          </div>
        </div>
        {error && <p role="alert" className="bad">{error}</p>}

        <Editable label="Title" value={document.name} required maxLength={200} onSave={(name) => save({ name })}>
          <h2>{document.name}</h2>
        </Editable>
        {hasDetails && (
          <Editable
            label="Second name" value={document.secondaryName ?? ''} maxLength={200} placeholder="Second name"
            onSave={(secondaryName) => save({ secondaryName })}
          >
            {document.secondaryName && <p className="muted second-name">{document.secondaryName}</p>}
          </Editable>
        )}
        <p className="muted">
          Added {day(document.createdAt)}{files.length > 1 && ` · ${files.length} files`}
        </p>
        <Properties document={document} onSave={save} onMark={mark} />

        {status !== 'ready' && (
          <div className="line">
            <p role="status">{[statusText(document), document.error].filter(Boolean).join('. ')}</p>
            {status === 'failed' && <button className="small" onClick={retry}>Try again</button>}
          </div>
        )}
        {document.unread && (
          <div className="line">
            <p>{neverRead ? 'Fields were not extracted.' : 'Some files were added without extracting their fields.'}</p>
            {unlocked && <button className="small" onClick={retry}>Extract fields with AI</button>}
          </div>
        )}
        {hasDetails && extraction && extraction.pages > extraction.pagesRead && (
          <p className="muted">Only the first {extraction.pagesRead} of {extraction.pages} pages were read.</p>
        )}
        {showValues ? (
          <div className="columns">
            <section aria-label="Details">
              <Values document={document} read={hasDetails} onAdd={add} onSave={(key, value) => save({ fields: { [key]: value } })} onMark={mark} />
            </section>
            {previews}
          </div>
        ) : (
          // Not read, or not yet: the document itself is what there is to see.
          previews
        )}
        {adding && (
          <Upload
            documentId={id} room={MAX_FILES - files.length}
            onClose={() => setAdding(false)} onDone={() => setVersion(version + 1)}
          />
        )}
      </article>
    </LockContext>
  );
}

interface ValuesProps {
  document: DocumentDetails;
  /** Whether AI has read the document. */
  read: boolean;
  onAdd: (field: NewField) => Promise<void>;
  onSave: (key: string, value: string) => Promise<void>;
  onMark: (item: string, marked: boolean) => Promise<void>;
}

function Values({ document: { fields, marked }, read, onAdd, onSave, onMark }: ValuesProps) {
  const unlocked = useUnlocked();
  const [find, setFind] = useState('');
  const text = find.trim().toLowerCase();
  const shown = fields.filter((f) =>
    [f.label, f.value, f.type === 'date' ? day(f.value) : ''].some((part) => part.toLowerCase().includes(text)));
  return (
    <>
      {fields.length > 0 && (
        <input type="search" className="wide" placeholder="Find a value…" aria-label="Find a value"
          value={find} onChange={(e) => setFind(e.target.value)} />
      )}
      <ul className="values">
        {shown.map((field) => (
          <Value
            key={field.key} field={field} onSave={(value) => onSave(field.key, value)}
            marked={marked.includes(`fields.${field.key}`)} onMark={(on) => onMark(`fields.${field.key}`, on)}
          />
        ))}
      </ul>
      {shown.length === 0 && <p className="muted">{fields.length ? 'No values match.' : read ? 'No values were found.' : 'No fields yet.'}</p>}
      {unlocked && <AddField onAdd={onAdd} />}
      {read && <p className="muted">Read by AI. Check against the document.</p>}
    </>
  );
}

interface ValueProps {
  field: Field;
  marked: boolean;
  onSave: (value: string) => Promise<void>;
  onMark: (marked: boolean) => Promise<void>;
}

function Value({ field, marked, onSave, onMark }: ValueProps) {
  const unlocked = useUnlocked();
  const [error, setError] = useState('');
  const attempt = (action: () => Promise<void>) => {
    setError('');
    action().catch((e: Error) => setError(e.message));
  };
  const [visible, setVisible] = useState(false);

  const text = field.sensitive && !visible ? masked(field.value) : field.type === 'date' ? day(field.value) : field.value;
  return (
    <li>
      <div className="muted label">
        {field.label}
        {field.check && <span className="tag warn">Check this</span>}
        {field.edited && <span className="tag">{field.page === null ? 'Added' : 'Edited'}</span>}
      </div>
      <div className="line">
        {field.sensitive && !visible ? <span className="value">{text}</span> : (
          <Editable
            label={field.label} value={field.value} onSave={onSave} type={field.type === 'date' ? 'date' : 'text'}
            placeholder="Leave empty to remove"
          >
            <span className="value">{text}</span>
          </Editable>
        )}
        {unlocked && field.check && (
          <button className="small" aria-label={`${field.label} is right`} onClick={() => attempt(() => onSave(field.value))}>It’s right</button>
        )}
        {field.sensitive && (
          <button className="small" aria-label={`${visible ? 'Hide' : 'Show'} ${field.label}`} onClick={() => setVisible(!visible)}>
            {visible ? 'Hide' : 'Show'}
          </button>
        )}
        <Mark label={field.label} marked={marked} onMark={onMark} />
        <CopyButton label={field.label} value={field.value} />
      </div>
      {error && <p role="alert" className="bad">{error}</p>}
    </li>
  );
}

interface FileProps {
  document: DocumentDetails;
  file: DocumentFile;
  index: number;
  onChange: (document: DocumentDetails) => void;
}

function FileView({ document, file, index, onChange }: FileProps) {
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const unlocked = useUnlocked();
  const [viewing, setViewing] = useState(''); // the link, while the file fills the screen
  const { documentId } = document;
  const pdf = file.contentType === 'application/pdf';
  const { fileId, arrived } = file;
  const several = document.files.length > 1;
  const title = file.label || (several ? `File ${index + 1}` : '');
  const about = title || 'file'; // tells the buttons of several files apart

  useEffect(() => {
    if (arrived) getLink(documentId, fileId, true).then(setUrl, (e: Error) => setError(e.message));
  }, [documentId, fileId, arrived]);

  const attempt = (action: () => Promise<void>) => {
    setError('');
    action().catch((e: Error) => setError(e.message));
  };

  // Links last five minutes, so get a new one each time. The tab opens first,
  // because browsers block tabs that open after waiting.
  async function open() {
    const tab = window.open('about:blank');
    if (tab) tab.opener = null;
    try {
      const fresh = await getLink(documentId, fileId, true);
      if (tab) tab.location.href = fresh;
      else window.location.assign(fresh);
    } catch (e) {
      tab?.close();
      throw e;
    }
  }

  async function view() {
    // Phones show only a PDF's first page inside a page, but have a good viewer of their own.
    if (pdf && (window.matchMedia('(pointer: coarse)').matches || !navigator.pdfViewerEnabled)) return open();
    setViewing(await getLink(documentId, fileId, true));
  }

  async function remove() {
    if (window.confirm(`Remove “${about}” from this document?`)) onChange(await deleteFile(documentId, fileId));
  }

  return (
    <section aria-label={title || 'Document'} className="preview">
      <Editable
        label={`Label of ${about}`} value={file.label} maxLength={50} placeholder="Label, such as front"
        onSave={async (label) => onChange(await labelFile(documentId, fileId, label))}
      >
        {title && <h3>{title}</h3>}
      </Editable>
      {!arrived && <p className="muted">Uploading…</p>}
      {url && (
        <div className="thumbnail">
          {pdf
            ? <iframe src={`${url}#toolbar=0&view=FitH`} title={title || document.name} tabIndex={-1} />
            : <img src={url} alt={title || document.name} />}
          <button aria-label={`View ${about} full screen`} title="View full screen" onClick={() => attempt(view)} />
        </div>
      )}
      {viewing && <Viewer url={viewing} title={[document.name, title].filter(Boolean).join(' - ')} pdf={pdf} onClose={() => setViewing('')} />}
      {error && <p role="alert" className="bad">{error}</p>}
      {arrived && (
        <div className="line">
          <button
            className="small" aria-label={`Download ${about}`}
            onClick={() => attempt(async () => window.location.assign(await getLink(documentId, fileId, false)))}
          >
            Download
          </button>
          <button className="small" aria-label={`Open ${about} in a new tab`} onClick={() => attempt(open)}>
            Open in a new tab
          </button>
          {unlocked && several && document.status !== 'uploading' && (
            <button className="small danger" aria-label={`Remove ${about}`} onClick={() => attempt(remove)}>Remove</button>
          )}
        </div>
      )}
    </section>
  );
}
