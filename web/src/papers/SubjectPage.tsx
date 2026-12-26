import { useEffect, useState, type MouseEvent } from 'react';
import { go, withParams } from '../url';
import { listCards, type DocumentDetails } from './api';
import { day, masked, words } from './format';
import { CopyButton } from './Icons';

interface Item {
  label: string;
  value: string;
  /** How to show the value, if not as it is. */
  text?: string;
  sensitive?: boolean;
}

/** The marked values of a document, in the order its page shows them. Empty ones are left out. */
function marked(document: DocumentDetails): Item[] {
  const { docType, issueDate, expiryDate } = document;
  const properties: Record<string, Item> = {
    subject: { label: 'Subject', value: document.subject },
    docType: { label: 'Type', value: docType ? words(docType) : '' },
    issueDate: { label: 'Issue date', value: issueDate, text: day(issueDate) },
    expiryDate: { label: 'Expiry date', value: expiryDate, text: day(expiryDate) },
    tags: { label: 'Tags', value: document.tags.join(', ') },
    state: { label: 'Status', value: words(document.state) },
    description: { label: 'Description', value: document.description },
  };
  return [
    ...Object.keys(properties).filter((name) => document.marked.includes(name)).map((name) => properties[name]),
    ...document.fields.map((f) => ({
      label: f.label, value: f.value, sensitive: f.sensitive, text: f.type === 'date' ? day(f.value) : f.value,
    })),
  ].filter((item) => item.value);
}

/** One subject, with the card of each of its documents. */
export function SubjectPage({ name }: { name: string }) {
  const [documents, setDocuments] = useState<DocumentDetails[]>();
  const [error, setError] = useState('');

  useEffect(() => {
    listCards(name).then(setDocuments, (e: Error) => setError(e.message));
  }, [name]);

  const archived = (d: DocumentDetails) => Number(d.state === 'archived');
  return (
    <>
      <div className="bar"><button className="small" onClick={() => go('/?page=subjects')}>← Subjects</button></div>
      <h2>{name}</h2>
      {error ? <p role="alert" className="notice">{error}</p>
        : !documents ? <div role="status" aria-label="Loading cards" className="skeleton page"><span /><span /></div>
        : documents.length === 0 ? <p className="notice">No document has this subject.</p>
        : (
          <ul className="cards">
            {[...documents].sort((a, b) => archived(a) - archived(b)).map((d) => <Card key={d.documentId} document={d} />)}
          </ul>
        )}
    </>
  );
}

function Card({ document }: { document: DocumentDetails }) {
  const url = withParams({ document: document.documentId });
  const items = marked(document);
  function open(event: MouseEvent) {
    if (event.metaKey || event.ctrlKey || event.shiftKey) return; // open in a new tab
    event.preventDefault();
    go(url);
  }
  return (
    <li>
      <h3><a href={url} onClick={open}>{document.name}</a></h3>
      {document.state === 'archived' && <p className="muted">Archived</p>}
      {items.length > 0
        ? <dl>{items.map((item, index) => <Row key={index} {...item} />)}</dl>
        : <p className="muted">Nothing marked. Open the document, unlock it and press the star beside a value.</p>}
    </li>
  );
}

function Row({ label, value, text = value, sensitive }: Item) {
  const [visible, setVisible] = useState(false);
  return (
    <div>
      <dt>{label}</dt>
      <dd className="line">
        <span className="value">{sensitive && !visible ? masked(value) : text}</span>
        {sensitive && (
          <button className="small" aria-label={`${visible ? 'Hide' : 'Show'} ${label}`} onClick={() => setVisible(!visible)}>
            {visible ? 'Hide' : 'Show'}
          </button>
        )}
        <CopyButton label={label} value={value} />
      </dd>
    </div>
  );
}
