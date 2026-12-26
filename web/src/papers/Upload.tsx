import { useEffect, useRef, useState, type DragEvent, type FormEvent } from 'react';
import { addFiles, createDocument, type NewFile } from './api';

const TYPES = ['application/pdf', 'image/png', 'image/jpeg'];
const MAX_BYTES = 40 * 1024 * 1024;
const MAX_FILES = 10;

interface Props {
  /** Add to this document; otherwise the files make a new one. */
  documentId?: string;
  /** How many more files fit. */
  room?: number;
  onClose: () => void;
  onDone: () => void;
}

export function Upload({ documentId, room = MAX_FILES, onClose, onDone }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const stop = useRef(new AbortController());
  const [files, setFiles] = useState<NewFile[]>([]);
  const [name, setName] = useState('');
  const [readWithAi, setReadWithAi] = useState(false);
  const [progress, setProgress] = useState<number>();
  const [error, setError] = useState('');
  const [over, setOver] = useState(false);
  const busy = progress !== undefined;

  useEffect(() => dialog.current?.showModal(), []);

  function choose(chosen: File[]) {
    if (chosen.length === 0 || busy) return;
    if (chosen.some((f) => !TYPES.includes(f.type))) return setError('Choose PDF, PNG or JPEG files.');
    if (chosen.some((f) => f.size > MAX_BYTES)) return setError('Each file can be up to 40 MB.');
    if (chosen.some((f) => f.size === 0)) return setError('One of these files is empty.');
    if (files.length + chosen.length > room) return setError('A document can have up to 10 files.');
    setError('');
    if (!name) setName(chosen[0].name.replace(/\.[^.]+$/, '').slice(0, 200));
    setFiles([...files, ...chosen.map((file) => ({ file, label: '' }))]);
  }

  function drop(event: DragEvent) {
    event.preventDefault();
    setOver(false);
    choose([...event.dataTransfer.files]);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (files.length === 0 || busy) return;
    setError('');
    setProgress(0);
    stop.current = new AbortController();
    try {
      const { signal } = stop.current;
      if (documentId) await addFiles(documentId, files, readWithAi, setProgress, signal);
      else await createDocument(name, files, readWithAi, setProgress, signal);
      onDone();
      dialog.current?.close();
    } catch (e) {
      setProgress(undefined);
      setError((e as Error).message);
    }
  }

  function closed() {
    stop.current.abort();
    onClose();
  }

  const setLabel = (index: number, label: string) =>
    setFiles(files.map((f, i) => (i === index ? { ...f, label } : f)));

  return (
    <dialog ref={dialog} onClose={closed} aria-labelledby="upload-title">
      <form onSubmit={submit}>
        <h2 id="upload-title">{documentId ? 'Add files' : 'Upload a document'}</h2>
        {!documentId && (
          <label>
            Document name
            <input
              value={name} maxLength={200} disabled={busy} placeholder="Driver license"
              onChange={(e) => setName(e.target.value)}
            />
          </label>
        )}
        {files.length > 0 && (
          <ul className="chosen">
            {files.map(({ file, label }, index) => (
              <li key={index}>
                <span>{file.name}</span>
                <input
                  aria-label={`Label for ${file.name}`} placeholder="Label, such as front" list="labels"
                  value={label} maxLength={50} disabled={busy} onChange={(e) => setLabel(index, e.target.value)}
                />
                <button
                  type="button" className="small" aria-label={`Remove ${file.name}`} disabled={busy}
                  onClick={() => setFiles(files.filter((_, i) => i !== index))}
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}
        <datalist id="labels"><option value="front" /><option value="back" /></datalist>
        <label
          className={`drop${over ? ' over' : ''}${files.length ? ' more' : ''}`}
          onDragOver={(e) => { e.preventDefault(); setOver(true); }}
          onDragLeave={() => setOver(false)}
          onDrop={drop}
        >
          <input
            type="file" multiple className="hidden-input" accept={TYPES.join()} disabled={busy}
            onChange={(e) => { choose([...(e.target.files ?? [])]); e.target.value = ''; }}
          />
          <strong>{files.length ? 'Add another file' : 'Choose files, or drop them here'}</strong>
          {files.length === 0 && <span className="muted">PDF, PNG or JPEG, up to 40 MB each</span>}
        </label>
        {!documentId && (
          <p className="muted">
            {files.length > 1
              ? `These ${files.length} files will be saved as one document.`
              : 'A document can have several files, such as the front and back of a card.'}
          </p>
        )}
        <label className="check">
          <input
            type="checkbox" checked={readWithAi} disabled={busy} aria-describedby="read-note"
            onChange={(e) => setReadWithAi(e.target.checked)}
          />
          Extract fields with AI
        </label>
        <p id="read-note" className="muted note">
          {documentId ? 'AI reads all the files of this document, not only the new ones.' : 'You can also do this later.'}
        </p>
        {busy && <progress max={100} value={progress} aria-label="Upload progress" />}
        {error && <p role="alert" className="bad">{error}</p>}
        <div className="actions">
          <button type="button" onClick={() => dialog.current?.close()}>Cancel</button>
          <button className="primary" disabled={files.length === 0 || busy}>
            {busy ? `Uploading ${progress}%` : 'Upload'}
          </button>
        </div>
      </form>
    </dialog>
  );
}
