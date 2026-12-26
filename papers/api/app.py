"""The papers API. API Gateway has already checked the token."""

import json
import re
import time
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from mangum import Mangum
from starlette.exceptions import HTTPException

import filters
import store
from models import (
    ALWAYS_SENSITIVE, MARKABLE, MAX_FIELDS, MAX_FILE_BYTES, MAX_FILES_PER_DOCUMENT, MAX_FILES_PER_USER, MAX_TAGS,
    AddedFields, AddedTags, Changes, FileChanges, Mark, NewDocument, NewField, NewFile, NewFiles, SubjectChange, is_date, once,
)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status)


app = FastAPI(openapi_url=None)
router = APIRouter(prefix="/api/papers")


@app.middleware("http")
async def log_request(request: Request, call_next):
    """Log ids, status and duration only. Never names, values, queries or links."""
    started = time.monotonic()
    entry = {"method": request.method}
    try:
        response = await call_next(request)
    except Exception as error:
        # The message can contain a user's data, so log only the type.
        entry["error"] = type(error).__name__
        response = error_response(500, "internal", "Something went wrong. Try again.")
    route = request.scope.get("route")
    entry |= {
        "route": getattr(route, "path", None),
        **request.scope.get("path_params", {}),
        "status": response.status_code,
        "ms": round((time.monotonic() - started) * 1000),
    }
    print(json.dumps(entry))
    return response


@app.exception_handler(ApiError)
async def on_api_error(_: Request, error: ApiError):
    return error_response(error.status, error.code, error.message)


@app.exception_handler(store.Conflict)
async def on_conflict(_: Request, __: store.Conflict):
    return error_response(409, "changed", "The document was changed elsewhere. Reload and try again.")


@app.exception_handler(RequestValidationError)
async def on_invalid(_: Request, error: RequestValidationError):
    first = error.errors()[0]
    where = ".".join(str(part) for part in first["loc"][1:])
    return error_response(400, "invalid", f"{where}: {first['msg']}" if where else first["msg"])


@app.exception_handler(HTTPException)
async def on_http_error(_: Request, error: HTTPException):
    code = {404: "not_found", 405: "method_not_allowed"}.get(error.status_code, "invalid")
    return error_response(error.status_code, code, str(error.detail))


def current_user(request: Request) -> str:
    event = request.scope["aws.event"]
    return event["requestContext"]["authorizer"]["jwt"]["claims"]["sub"]


User = Annotated[str, Depends(current_user)]


def find(user_id: str, document_id: str) -> dict:
    document = store.get_document(user_id, document_id)
    if not document:
        raise ApiError(404, "not_found", "Document not found.")
    return document


def find_file(document: dict, file_id: str) -> dict:
    for file in document["files"]:
        if file["fileId"] == file_id:
            return file
    raise ApiError(404, "not_found", "File not found.")


def public(document: dict) -> dict:
    hidden = ("userId", "expiresAt", "processingAt", "readFiles", "readId", "retries", "corrected",
              "storedFields", "storedStatus", "readWithAi",
              # In older documents, about their only file. It is in `files` too.
              "originalFileName", "contentType", "size")
    files = [{k: v for k, v in f.items() if k not in ("addedAt", "position")} for f in document["files"]]
    return {k: v for k, v in document.items() if k not in hidden} | {"files": files}


def card(document: dict) -> dict:
    """The document with only its marked fields."""
    fields = [f for f in document["fields"] if f"fields.{f['key']}" in document["marked"]]
    return public(document) | {"fields": fields}


def check_files(user_id: str, files: list[NewFile]) -> None:
    if any(f.size > MAX_FILE_BYTES for f in files):
        raise ApiError(413, "too_large", "Files can be up to 40 MB.")
    if store.count_files(user_id) + len(files) > MAX_FILES_PER_USER:
        raise ApiError(409, "too_many_files", f"You can store up to {MAX_FILES_PER_USER} files.")


def uploads(document: dict, file_ids: list[str]) -> dict:
    """The document, and a link to upload each new file, in the order they were given."""
    links = [
        {"fileId": f["fileId"], **store.upload_link(document, f)}
        for f in document["files"] if f["fileId"] in file_ids
    ]
    return {"document": public(document), "uploads": links}


@router.post("/documents", status_code=201)
def create_document(body: NewDocument, user: User):
    check_files(user, body.files)
    name = body.name or body.files[0].fileName.rsplit(".", 1)[0][:200] or "Untitled"
    fields = added([], body.fields)
    document = store.create_document(user, name, [f.model_dump() for f in body.files], body.readWithAi, fields)
    return uploads(document, [f["fileId"] for f in document["files"]])


@router.get("/documents")
def list_documents(user: User, q: str = "", filter: Annotated[list[str], Query()] = [], cards: bool = False):
    try:
        wanted = [filters.parse(text) for text in filter]
    except filters.BadFilter as error:
        raise ApiError(400, "invalid_filter", str(error))
    documents = store.list_documents(user)
    found = [
        d for d in documents
        if filters.matches_text(d, q.strip()) and all(filters.matches(d, *w) for w in wanted)
    ]
    return {
        "documents": [card(d) if cards else {k: v for k, v in public(d).items() if k != "fields"} for d in found],
        "filters": filters.choices(documents),
        "total": len(documents),
    }


@router.patch("/documents", status_code=204)
def tag_documents(body: AddedTags, user: User):
    """Add tags to several documents. They keep the tags they have."""
    wanted = set(body.documentIds)
    documents = [d for d in store.list_documents(user) if d["documentId"] in wanted]
    if len(documents) < len(wanted):
        raise ApiError(404, "not_found", "Document not found.")
    for document in documents:
        if len(once(document["tags"] + body.addTags)) > MAX_TAGS:
            raise ApiError(409, "too_many_tags", f"“{document['name']}” would have more than {MAX_TAGS} tags.")
    store.add_tags(documents, body.addTags)
    return Response(status_code=204)


@router.get("/documents/{document_id}")
def get_document(document_id: str, user: User):
    return public(find(user, document_id))


@router.patch("/documents/{document_id}")
def correct_document(document_id: str, body: Changes, user: User):
    document = find(user, document_id)
    changes = body.model_dump(exclude_unset=True)
    if "fields" in changes:
        check_not_being_read(document)
    for name, label in (("issueDate", "Issue date"), ("expiryDate", "Expiry date")):
        if changes.get(name) and not is_date(changes[name]):
            raise ApiError(400, "invalid_date", f"{label} must be a real date, as YYYY-MM-DD.")
    if changes.get("subject"):
        others = [d for d in store.list_documents(user) if d["documentId"] != document_id]
        changes["subject"] = known_spelling(changes["subject"], others)
    if "fields" in changes:
        changes["fields"] = corrected(document["fields"], changes["fields"])
    return public(store.save_changes(document, changes) if changes else document)


@router.patch("/documents/{document_id}/marks")
def mark(document_id: str, body: Mark, user: User):
    document = find(user, document_id)
    known = MARKABLE | {f"fields.{f['key']}" for f in document["fields"]}
    if body.marked and body.item not in known:
        raise ApiError(400, "unknown_field", "Only existing values can be marked.")
    return public(store.mark(document, body.item, body.marked))


@router.post("/documents/{document_id}/fields", status_code=201)
def add_fields(document_id: str, body: AddedFields, user: User):
    document = find(user, document_id)
    check_not_being_read(document)
    fields = document["fields"] + added(document["fields"], body.fields)
    if len(fields) > MAX_FIELDS:
        raise ApiError(409, "too_many_fields", f"A document can have up to {MAX_FIELDS} fields.")
    return public(store.save_changes(document, {"fields": fields}))


def check_not_being_read(document: dict) -> None:
    # The result of the reading would replace the change.
    if document["status"] == "processing":
        raise ApiError(409, "wrong_status", "The document is being read. Try again when it's done.")


def added(existing: list[dict], new: list[NewField]) -> list[dict]:
    """New fields as they are stored. They count as edited, so reading with AI keeps them."""
    used, result = {f["key"] for f in existing}, []
    for field in new:
        base = field.key or re.sub(r"\W+", "_", field.label).strip("_") or "value"
        base = base.casefold()
        if base in store.DATES.values():
            raise ApiError(400, "invalid", f"{field.label}: use the document's own issue and expiry dates.")
        if field.type == "date" and not is_date(field.value):
            raise ApiError(400, "invalid_date", f"{field.label} must be a real date, as YYYY-MM-DD.")
        key, number = base, 1
        while key in used:
            number += 1
            key = f"{base}_{number}"
        used.add(key)
        result.append({
            "key": key, "label": field.label, "value": field.value, "type": field.type,
            "sensitive": field.sensitive or base in ALWAYS_SENSITIVE,
            "page": None, "check": False, "edited": True,
        })
    return result


def known_spelling(subject: str, documents: list[dict]) -> str:
    """The subject as it is already written elsewhere, so "alex doe" and "Alex Doe" stay one."""
    names = {s["name"].casefold(): s["name"] for s in filters.subjects(documents)}
    return names.get(subject.casefold(), subject)


def corrected(fields: list[dict], values: dict[str, str]) -> list[dict]:
    if values.keys() - {f["key"] for f in fields}:
        raise ApiError(400, "unknown_field", "Only existing fields can be corrected.")
    result = []
    for field in fields:
        value = values.get(field["key"])
        if value is None:
            result.append(field)
        elif value:
            if field["type"] == "date" and not is_date(value):
                raise ApiError(400, "invalid_date", f"{field['label']} must be a real date, as YYYY-MM-DD.")
            edited = field["edited"] or value != field["value"]
            result.append(field | {"value": value, "edited": edited, "check": False})
    return result


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: str, user: User):
    store.delete_document(find(user, document_id))
    return Response(status_code=204)


@router.post("/documents/{document_id}/extract", status_code=202)
def read_again(document_id: str, user: User):
    document = find(user, document_id)
    if document["status"] != "failed" and not document["unread"]:
        raise ApiError(409, "wrong_status", "There is nothing left to read in this document.")
    if document.get("retries", 0) >= store.MAX_RETRIES:
        raise ApiError(409, "too_many_tries", "This document couldn't be read. Try a clearer or smaller file.")
    return public(store.read_again(document))


@router.post("/documents/{document_id}/files", status_code=201)
def add_files(document_id: str, body: NewFiles, user: User):
    document = find(user, document_id)
    if len(document["files"]) + len(body.files) > MAX_FILES_PER_DOCUMENT:
        raise ApiError(409, "too_many_files", f"A document can have up to {MAX_FILES_PER_DOCUMENT} files.")
    check_files(user, body.files)
    return uploads(*store.add_files(document, [f.model_dump() for f in body.files], body.readWithAi))


@router.patch("/documents/{document_id}/files/{file_id}")
def label_file(document_id: str, file_id: str, body: FileChanges, user: User):
    document = find(user, document_id)
    find_file(document, file_id)
    return public(store.label_file(document, file_id, body.label))


@router.delete("/documents/{document_id}/files/{file_id}")
def delete_file(document_id: str, file_id: str, user: User):
    document = find(user, document_id)
    find_file(document, file_id)
    if document["status"] == "uploading":
        raise ApiError(409, "wrong_status", "The document hasn't finished uploading.")
    if len(document["files"]) == 1:
        raise ApiError(409, "last_file", "A document needs at least one file. Delete the document instead.")
    return public(store.delete_file(document, file_id))


@router.get("/documents/{document_id}/files/{file_id}/download")
def download(document_id: str, file_id: str, user: User, inline: bool = False):
    document = find(user, document_id)
    file = find_file(document, file_id)
    if not file["arrived"]:
        raise ApiError(409, "wrong_status", "The file hasn't finished uploading.")
    return {"url": store.download_link(document, file, inline)}


@router.get("/subjects")
def list_subjects(user: User):
    return {"subjects": filters.subjects(store.list_documents(user))}


# The name is in the body, not the address, so it stays out of logs.
@router.patch("/subjects")
def change_subject(body: SubjectChange, user: User):
    """Rename a subject. Giving it another subject's name merges the two."""
    documents = store.list_documents(user)
    others = [d for d in documents if d["subject"].casefold() != body.name.casefold()]
    if len(others) == len(documents):
        raise ApiError(404, "not_found", "Subject not found.")
    store.rename_subject(documents, body.name, known_spelling(body.newName, others))
    return list_subjects(user)


app.include_router(router)
handler = Mangum(app, lifespan="off")
