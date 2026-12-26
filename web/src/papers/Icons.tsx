import { useState, type ReactNode } from 'react';
import { useUnlocked } from './lock';

const Icon = ({ filled, children }: { filled?: boolean; children: ReactNode }) => (
  <svg
    viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" stroke="currentColor" strokeWidth="1.8"
    strokeLinecap="round" strokeLinejoin="round" fill={filled ? 'currentColor' : 'none'}
  >
    {children}
  </svg>
);
const Star = ({ filled }: { filled: boolean }) => (
  <Icon filled={filled}><path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-2.9-5.6 2.9 1.1-6.2L3 9.6l6.2-.9z" /></Icon>
);

/** A closed padlock, or an open one. */
export const Padlock = ({ open }: { open: boolean }) => (
  <Icon><rect x="5" y="11" width="14" height="9.5" rx="2" /><path d={open ? 'M8 11V7a4 4 0 0 1 7.7-1.5' : 'M8 11V7a4 4 0 0 1 8 0v4'} /></Icon>
);

/** Copies a value, and shows a tick for a moment. */
export function CopyButton({ label, value }: { label: string; value: string }) {
  const [result, setResult] = useState<'copied' | 'failed'>();

  async function copy() {
    setResult(await navigator.clipboard.writeText(value).then(() => 'copied' as const, () => 'failed' as const));
    window.setTimeout(() => setResult(undefined), 1500);
  }

  return (
    <>
      <button className="icon" aria-label={`Copy ${label}`} title="Copy" onClick={copy}>
        {result === 'copied' ? <Icon><path d="m5 12.5 4.5 4.5L19 7.5" /></Icon> : (
          <Icon><rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15H4V6a2 2 0 0 1 2-2h9v1" /></Icon>
        )}
      </button>
      <span role="status" className={result === 'failed' ? 'bad' : 'unseen'}>
        {result === 'copied' ? 'Copied' : result === 'failed' && 'Couldn’t copy'}
      </span>
    </>
  );
}

interface MarkProps {
  label: string;
  marked: boolean;
  onMark: (marked: boolean) => Promise<void>;
}

/** Puts a value on the document's card. While the document is locked, it only shows which are there. */
export function Mark({ label, marked, onMark }: MarkProps) {
  const unlocked = useUnlocked();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  if (!unlocked) {
    return marked && <span role="img" className="mark" aria-label={`${label} is on the card`} title="On the card"><Star filled /></span>;
  }

  async function change() {
    setBusy(true);
    setError('');
    await onMark(!marked).catch((e: Error) => setError(e.message));
    setBusy(false);
  }

  return (
    <>
      <button
        className="icon mark" aria-label={`${label} on the card`} aria-pressed={marked} disabled={busy}
        title={marked ? 'Take off the card' : 'Put on the card'} onClick={change}
      >
        <Star filled={marked} />
      </button>
      {error && <span role="alert" className="bad">{error}</span>}
    </>
  );
}
