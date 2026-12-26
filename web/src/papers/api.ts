import { request } from '../http';

export type Status = 'uploading' | 'processing' | 'ready' | 'failed';

export interface Field {
  key: string;
  label: string;
  value: string;
  type: 'text' | 'date' | 'number';
  sensitive: boolean;
  /** Null for a field the user added. */
  page: number | null;
  check: boolean;
  edited: boolean;
}

/** One file of a document, such as the front of a card. */
export interface DocumentFile {
  fileId: string;
  label: string;
  contentType: string;
  arrived: boolean;
}

export interface PaperDocument {
  documentId: string;
  name: string;
  secondaryName: string | null;
  createdAt: string;
  status: Status;
  error: string | null;
  docType: string | null;
  /** Who or what the document belongs to, or empty. */
  subject: string;
  description: string;
  /** YYYY-MM-DD, or empty. */
  issueDate: string;
  expiryDate: string;
  tags: string[];
  state: 'current' | 'archived';
  /** What is on the document's card: names of properties, and "fields.<key>" for extracted fields. */
  marked: string[];
  /** How much was read; null if the document never was. */
  extraction: { pages: number; pagesRead: number } | null;
  files: DocumentFile[];
  /** Ready, but AI hasn't read all its files because the user didn't ask for it. */
  unread: boolean;
}

export type DocumentDetails = PaperDocument & { fields: Field[] };

export interface DocumentList {
  documents: PaperDocument[];
  filters: { docTypes: string[]; subjects: string[]; tags: string[]; fieldKeys: string[] };
  /** How many the user has, whatever the filters. */
  total: number;
}

export interface Subject {
  name: string;
  documents: number;
}

export interface NewFile {
  file: File;
  label: string;
}

interface Started {
  document: DocumentDetails;
  uploads: { fileId: string; url: string; fields: Record<string, string> }[];
}

export interface NewField {
  label: string;
  value: string;
  type: Field['type'];
  sensitive: boolean;
}

export interface Changes {
  name?: string;
  secondaryName?: string;
  docType?: string;
  subject?: string;
  description?: string;
  issueDate?: string;
  expiryDate?: string;
  tags?: string[];
  state?: 'current' | 'archived';
  fields?: Record<string, string>;
}

const DOCUMENTS = '/api/papers/documents';
const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});
const describe = (files: NewFile[]) =>
  files.map(({ file, label }) => ({ fileName: file.name, contentType: file.type, size: file.size, label }));

/** True while the page should keep asking for news. */
export const isWaiting = (d: PaperDocument) =>
  d.status === 'uploading' || d.status === 'processing' || d.files.some((f) => !f.arrived);

export const listDocuments = (query: URLSearchParams) => request<DocumentList>(`${DOCUMENTS}?${query}`);
export const getDocument = (id: string) => request<DocumentDetails>(`${DOCUMENTS}/${id}`);
export const correctDocument = (id: string, changes: Changes) =>
  request<DocumentDetails>(`${DOCUMENTS}/${id}`, json('PATCH', changes));
/** Add tags to documents, which keep the ones they have. It can be repeated if it stops halfway. */
export async function addTags(ids: string[], tags: string[]) {
  const most = 500; // that the API takes at once
  for (let i = 0; i < ids.length; i += most) {
    await request<void>(DOCUMENTS, json('PATCH', { documentIds: ids.slice(i, i + most), addTags: tags }));
  }
}
export const addField = (id: string, field: NewField) =>
  request<DocumentDetails>(`${DOCUMENTS}/${id}/fields`, json('POST', { fields: [field] }));
export const markItem = (id: string, item: string, marked: boolean) =>
  request<DocumentDetails>(`${DOCUMENTS}/${id}/marks`, json('PATCH', { item, marked }));
export const readAgain = (id: string) => request<DocumentDetails>(`${DOCUMENTS}/${id}/extract`, { method: 'POST' });
export const deleteDocument = (id: string) => request<void>(`${DOCUMENTS}/${id}`, { method: 'DELETE' });

export const labelFile = (id: string, fileId: string, label: string) =>
  request<DocumentDetails>(`${DOCUMENTS}/${id}/files/${fileId}`, json('PATCH', { label }));
export const deleteFile = (id: string, fileId: string) =>
  request<DocumentDetails>(`${DOCUMENTS}/${id}/files/${fileId}`, { method: 'DELETE' });
export const getLink = (id: string, fileId: string, inline: boolean) =>
  request<{ url: string }>(`${DOCUMENTS}/${id}/files/${fileId}/download${inline ? '?inline=true' : ''}`)
    .then((r) => r.url);

const SUBJECTS = '/api/papers/subjects';
interface SubjectList { subjects: Subject[] }
export const listSubjects = () => request<SubjectList>(SUBJECTS).then((r) => r.subjects);
/** Rename a subject, merge it into the one with that name, or remove it with an empty name. */
export const changeSubject = (name: string, newName: string) =>
  request<SubjectList>(SUBJECTS, json('PATCH', { name, newName })).then((r) => r.subjects);

/** The documents of a subject, each with only its marked fields. */
export const listCards = (subject: string) =>
  request<{ documents: DocumentDetails[] }>(
    `${DOCUMENTS}?${new URLSearchParams({ filter: `subject:eq:${subject}`, cards: 'true' })}`,
  ).then((r) => r.documents);

type Progress = (percent: number) => void;

/** Save files as one new document. If any of them fails, nothing is kept. */
export async function createDocument(
  name: string, files: NewFile[], readWithAi: boolean, onProgress: Progress, signal: AbortSignal,
) {
  const started = await request<Started>(DOCUMENTS, json('POST', { name, files: describe(files), readWithAi }));
  const { documentId } = started.document;
  await sendAll(started, files, onProgress, signal).catch(async (error) => {
    await deleteDocument(documentId).catch(() => {});
    throw error;
  });
}

/** Add files to a document. If any of them fails, none is added. */
export async function addFiles(
  id: string, files: NewFile[], readWithAi: boolean, onProgress: Progress, signal: AbortSignal,
) {
  const started = await request<Started>(`${DOCUMENTS}/${id}/files`, json('POST', { files: describe(files), readWithAi }));
  await sendAll(started, files, onProgress, signal).catch(async (error) => {
    for (const { fileId } of started.uploads) await deleteFile(id, fileId).catch(() => {});
    throw error;
  });
}

/** Send files straight to S3, one after another. */
async function sendAll({ uploads }: Started, files: NewFile[], onProgress: Progress, signal: AbortSignal) {
  const total = files.reduce((sum, { file }) => sum + file.size, 0);
  let done = 0;
  for (const [index, { url, fields }] of uploads.entries()) {
    const { file } = files[index];
    await send(url, fields, file, signal, (share) => onProgress(Math.round(((done + share * file.size) / total) * 100)));
    done += file.size;
  }
}

function send(
  url: string, fields: Record<string, string>, file: File, signal: AbortSignal, onProgress: (share: number) => void,
) {
  return new Promise<void>((resolve, reject) => {
    const form = new FormData();
    for (const [key, value] of Object.entries(fields)) form.append(key, value);
    form.append('file', file);
    const failed = () => reject(new Error("The upload didn't finish. Try again."));
    const xhr = new XMLHttpRequest(); // fetch can't report upload progress
    xhr.upload.onprogress = (e) => onProgress(e.loaded / e.total);
    xhr.onload = () => (xhr.status < 300 ? resolve() : failed());
    xhr.onerror = xhr.onabort = failed;
    signal.addEventListener('abort', () => xhr.abort());
    xhr.open('POST', url);
    if (signal.aborted) failed();
    else xhr.send(form);
  });
}
