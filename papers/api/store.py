"""Documents in DynamoDB and their files in S3."""

import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import quote

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import ClientError

from models import MAX_FILE_BYTES, MAX_TAGS, once

LINK_SECONDS = 300
UPLOAD_EXPIRES = timedelta(days=1)
ABANDONED_AFTER = timedelta(hours=1)
STUCK_AFTER = timedelta(minutes=10)
MAX_RETRIES = 3
# Properties the AI fills in. Once the user changes one, reading again keeps it.
FROM_AI = {"secondaryName", "docType", "subject", "description", "issueDate", "expiryDate"}
DATES = {"issueDate": "issue_date", "expiryDate": "expiry_date"}
EXTENSIONS = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg"}
# The only file of a document stored before documents could have several.
ORIGINAL = "original"
REGION = os.environ.get("AWS_REGION", "us-east-1")

table = boto3.resource("dynamodb", region_name=REGION).Table(os.environ["FILES_TABLE"])
# The regional address, so links match the one the UI's content policy allows.
s3 = boto3.client(
    "s3",
    region_name=REGION,
    endpoint_url=f"https://s3.{REGION}.amazonaws.com",
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
)
BUCKET = os.environ["FILES_BUCKET"]
aws_lambda = boto3.client("lambda", region_name=REGION)


class Conflict(Exception):
    """The document changed, or was deleted, since it was read."""


def _s3_key(document: dict, file_id: str) -> str:
    key = f"files/{document['userId']}/{document['documentId']}"
    return key if file_id == ORIGINAL else f"{key}/{file_id}"


def _table_key(document: dict) -> dict:
    # The table's sort key kept its first name, because renaming it would replace the table.
    return {"userId": document["userId"], "fileId": document["documentId"]}


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ago(age: timedelta) -> str:
    return _iso(datetime.now(timezone.utc) - age)


def _plain(value):
    if isinstance(value, Decimal):
        return int(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _add_properties(document: dict) -> None:
    """Fill in what a document stored before it had these properties lacks."""
    summary = document.pop("summary", None)
    document.setdefault("description", summary or "")
    document.setdefault("subject", "")
    tag = document.pop("tag", "")  # there was one at first
    document.setdefault("tags", [tag] if tag else [])
    document.setdefault("state", "current")
    # The two dates used to be among the fields.
    fields = document["storedFields"] = document["fields"]
    for name, key in DATES.items():
        document.setdefault(name, next((f["value"] for f in fields if f["key"] == key), ""))
    document["fields"] = [f for f in fields if f["key"] not in DATES.values()]


def _ids(document: dict) -> list[str]:
    return sorted(f["fileId"] for f in document["files"])


def _load(item: dict) -> dict:
    """A stored item as a document, with its files as a list in order."""
    document = _plain(item)
    document["documentId"] = document.pop("fileId")
    document["storedStatus"] = document["status"]  # it can be shown as another one below
    _add_properties(document)
    document["marked"] = sorted(document.get("marked", []))

    if "files" not in document:
        document["files"] = {ORIGINAL: {
            "label": "",
            "originalFileName": document.pop("originalFileName"),
            "contentType": document.pop("contentType"),
            "size": document.pop("size"),
            "arrived": document["status"] != "uploading",
            "addedAt": document["createdAt"],
            "position": 0,
        }}
    stored = [{"fileId": file_id, **file} for file_id, file in document["files"].items()]
    files = [f for f in stored if f["arrived"] or f["addedAt"] > _ago(ABANDONED_AFTER)]
    document["files"] = sorted(files, key=lambda f: f["position"])

    # Documents stored before there was a choice were all meant to be read.
    wanted = document.setdefault("readWithAi", True)
    all_here = bool(files) and all(f["arrived"] for f in files)
    if document["status"] == "uploading" and all_here and len(files) < len(stored):
        if wanted:
            document |= {"status": "failed", "error": "Some files didn't finish uploading."}
        else:
            document["status"] = "ready"
    started = document.get("processingAt")
    if document["status"] == "processing" and started and started < _ago(STUCK_AFTER):
        document |= {"status": "failed", "error": "Reading took too long. Try again."}
    # There is something the user can still ask AI to read.
    document["unread"] = (
        document["status"] == "ready" and all_here and _ids(document) != document.get("readFiles")
        and (not wanted or document["extraction"] is None)
    )
    return document


def list_documents(user_id: str) -> list[dict]:
    items, start = [], {}
    while True:
        page = table.query(KeyConditionExpression=Key("userId").eq(user_id), **start)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            break
        start = {"ExclusiveStartKey": page["LastEvaluatedKey"]}
    return sorted(map(_load, items), key=lambda d: d["createdAt"], reverse=True)


def count_files(user_id: str) -> int:
    return sum(len(d["files"]) for d in list_documents(user_id))


def get_document(user_id: str, document_id: str) -> dict | None:
    item = table.get_item(Key={"userId": user_id, "fileId": document_id}).get("Item")
    return _load(item) if item else None


def _new_files(files: list[dict], first_position: int) -> dict:
    now = _iso(datetime.now(timezone.utc))
    return {
        f"f_{secrets.token_urlsafe(12)}": {
            "label": file["label"],
            "originalFileName": file["fileName"],
            "contentType": file["contentType"],
            "size": file["size"],
            "arrived": False,
            "addedAt": now,
            "position": position,
        }
        for position, file in enumerate(files, first_position)
    }


def create_document(user_id: str, name: str, files: list[dict], read_with_ai: bool = False, fields: list[dict] = ()) -> dict:
    now = datetime.now(timezone.utc)
    item = {
        "userId": user_id,
        "fileId": f"d_{secrets.token_urlsafe(16)}",
        "name": name,
        "secondaryName": None,
        "createdAt": _iso(now),
        "status": "uploading",
        "error": None,
        "docType": None,
        "subject": "",
        "description": "",
        "issueDate": "",
        "expiryDate": "",
        "tags": [],
        "state": "current",
        "fields": list(fields),
        "extraction": None,
        "files": _new_files(files, 0),
        "readWithAi": read_with_ai,
        # Removed by DynamoDB if no file ever arrives; cleared when the first one does.
        "expiresAt": int((now + UPLOAD_EXPIRES).timestamp()),
    }
    table.put_item(Item=item)
    return _load(item)


def _update(document: dict, expression: str, condition, names: dict, values: dict | None = None) -> dict:
    extra = {"ExpressionAttributeValues": values} if values else {}
    try:
        result = table.update_item(
            Key=_table_key(document),
            UpdateExpression=expression,
            ConditionExpression=condition,
            ExpressionAttributeNames=names,
            ReturnValues="ALL_NEW",
            **extra,
        )
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise Conflict from error
        raise
    return _load(result["Attributes"])


def save_changes(before: dict, changes: dict) -> dict:
    """Change properties, or fields that haven't changed since they were read."""
    unchanged = Attr("fileId").exists()
    corrected = changes.keys() & FROM_AI
    if "fields" in changes:
        unchanged = Attr("status").eq(before["storedStatus"]) & Attr("fields").eq(before["storedFields"])
        if before["fields"] != before["storedFields"]:
            # An older document, with its dates only among the fields being replaced.
            changes = {name: before[name] for name in DATES} | changes
    if corrected:
        changes = changes | {"corrected": sorted(corrected | set(before.get("corrected", [])))}
    return _update(
        before,
        "SET " + ", ".join(f"#{k} = :{k}" for k in changes),
        unchanged,
        {f"#{k}": k for k in changes},
        {f":{k}": v for k, v in changes.items()},
    )


def mark(document: dict, item: str, marked: bool) -> dict:
    """Put a value on the document's card, or take it off."""
    # A set, so two marks made at once are both kept. Reading the document again doesn't touch it.
    return _update(
        document, f"{'ADD' if marked else 'DELETE'} #marked :item", Attr("fileId").exists(),
        {"#marked": "marked"}, {":item": {item}},
    )


def add_tags(documents: list[dict], new: list[str]) -> None:
    """Add tags to every document. It can be run again if it stops halfway."""
    for document in documents:
        while document:
            tags = once(document["tags"] + new)
            if tags == document["tags"]:
                break
            if len(tags) > MAX_TAGS:
                raise Conflict  # tags were added elsewhere in the meantime
            # An older document may have no list of tags yet.
            same = Attr("tags").eq(document["tags"]) | Attr("tags").not_exists()
            try:
                _update(document, "SET #tags = :tags", Attr("fileId").exists() & same, {"#tags": "tags"}, {":tags": tags})
                break
            except Conflict:
                # Its tags changed, so add to the new ones. If it was deleted, there is nothing to do.
                document = get_document(document["userId"], document["documentId"])


def rename_subject(documents: list[dict], name: str, new_name: str) -> None:
    """Change a subject in every document that has it. It can be run again if it stops halfway."""
    for document in documents:
        if document["subject"].casefold() == name.casefold() and document["subject"] != new_name:
            try:
                save_changes(document, {"subject": new_name})
            except Conflict:
                pass  # deleted in the meantime


def _store_files(document: dict) -> None:
    """Give a document from before several files were possible its list of files."""
    if any(f["fileId"] == ORIGINAL for f in document["files"]):
        files = {f["fileId"]: {k: v for k, v in f.items() if k != "fileId"} for f in document["files"]}
        _update(
            document, "SET #files = if_not_exists(#files, :files)",
            Attr("fileId").exists(), {"#files": "files"}, {":files": files},
        )


def add_files(document: dict, files: list[dict], read_with_ai: bool = False) -> tuple[dict, list[str]]:
    """Add files after the existing ones. Returns the document and the new files' ids."""
    _store_files(document)
    last = max((f["position"] for f in document["files"]), default=-1)
    new = list(_new_files(files, last + 1).items())
    saved = _update(
        document,
        "SET readWithAi = :read, " + ", ".join(f"#files.#f{i} = :f{i}" for i in range(len(new))),
        Attr("fileId").exists(),
        {"#files": "files"} | {f"#f{i}": file_id for i, (file_id, _) in enumerate(new)},
        {f":f{i}": file for i, (_, file) in enumerate(new)} | {":read": read_with_ai},
    )
    return saved, [file_id for file_id, _ in new]


def label_file(document: dict, file_id: str, label: str) -> dict:
    _store_files(document)
    return _update(
        document, "SET #files.#id.#label = :label", Attr(f"files.{file_id}").exists(),
        {"#files": "files", "#id": file_id, "#label": "label"}, {":label": label},
    )


def delete_file(document: dict, file_id: str) -> dict:
    """Remove a file. If the document was read with it, read it again."""
    _store_files(document)
    s3.delete_object(Bucket=BUCKET, Key=_s3_key(document, file_id))
    saved = _update(
        document, "REMOVE #files.#id", Attr("fileId").exists(), {"#files": "files", "#id": file_id},
    )
    was_read = saved["readWithAi"] and saved.get("readFiles")
    if was_read and all(f["arrived"] for f in saved["files"]) and _ids(saved) != saved["readFiles"]:
        return _start_reading(saved, Attr("fileId").exists())
    return saved


def read_again(document: dict) -> dict:
    """Read a document that failed, or that wasn't read. Asking for it is agreeing to it."""
    _store_files(document)
    retries = document.get("retries", 0)
    # The count stops a second click, and a late result, from starting it twice.
    same = Attr("retries").eq(retries) if retries else Attr("retries").not_exists()
    not_read = Attr("status").ne("ready") | Attr("readFiles").not_exists() | Attr("readFiles").ne(_ids(document))
    return _start_reading(document, same & not_read, retries + 1)


def _start_reading(document: dict, condition, retries: int | None = None) -> dict:
    values = {":processing": "processing", ":none": None, ":now": _ago(timedelta())}
    count = ""
    if retries:
        count = ", retries = :retries, readWithAi = :yes"
        values |= {":retries": retries, ":yes": True}
    saved = _update(
        document,
        f"SET #status = :processing, #error = :none, processingAt = :now{count} REMOVE readFiles, readId",
        condition, {"#status": "status", "#error": "error"}, values,
    )
    aws_lambda.invoke(
        FunctionName=os.environ["EXTRACT_FUNCTION"],
        InvocationType="Event",
        Payload=json.dumps({"userId": document["userId"], "documentId": document["documentId"]}),
    )
    return saved


def delete_document(document: dict) -> None:
    # The files go first: if this stops halfway, the record is still there to retry.
    for file in document["files"]:
        s3.delete_object(Bucket=BUCKET, Key=_s3_key(document, file["fileId"]))
    table.delete_item(Key=_table_key(document))


def upload_link(document: dict, file: dict) -> dict:
    """A form post that S3 accepts only for this key, this type and up to 40 MB."""
    content_type = {"Content-Type": file["contentType"]}
    return s3.generate_presigned_post(
        BUCKET,
        _s3_key(document, file["fileId"]),
        Fields=content_type,
        Conditions=[content_type, ["content-length-range", 1, MAX_FILE_BYTES]],
        ExpiresIn=LINK_SECONDS,
    )


def file_name(document: dict, file: dict) -> str:
    """The user's name for a file: "Driver license - front.jpg"."""
    extension = EXTENSIONS[file["contentType"]]
    name = re.sub(r"\.(pdf|png|jpe?g)$", "", document["name"], flags=re.IGNORECASE)
    label = file["label"]
    if not label and len(document["files"]) > 1:
        label = str(document["files"].index(file) + 1)
    name = f"{name} - {label}" if label else name
    return re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "-", name) + extension


def download_link(document: dict, file: dict, inline: bool) -> str:
    kind = "inline" if inline else "attachment"
    name = quote(file_name(document, file), safe="")
    return s3.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": BUCKET,
            "Key": _s3_key(document, file["fileId"]),
            "ResponseContentType": file["contentType"],
            "ResponseContentDisposition": f"{kind}; filename*=UTF-8''{name}",
        },
        ExpiresIn=LINK_SECONDS,
    )
