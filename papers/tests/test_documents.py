import base64
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import boto3
import pytest

import handler as extract
import store

FRONT = {"fileName": "IMG_1.jpg", "contentType": "image/jpeg", "size": 10, "label": "front"}
BACK = {"fileName": "IMG_2.jpg", "contentType": "image/jpeg", "size": 10, "label": "back"}
PDF = {"fileName": "scan.pdf", "contentType": "application/pdf", "size": 10}


def create(call, *files, name="Driver license", user="alex", read=True):
    status, body = call("POST", "/documents", {"name": name, "files": list(files), "readWithAi": read}, user=user)
    assert status == 201
    return body["document"]["documentId"], [u["fileId"] for u in body["uploads"]]


def arrive(document_id, *file_ids, user="alex", body=b"%PDF-1.7 ok"):
    for file_id in file_ids:
        key = f"files/{user}/{document_id}/{file_id}"
        boto3.client("s3").put_object(Bucket="papers-files-test", Key=key, Body=body)
        extract.handler({"Records": [{"s3": {"object": {"key": key, "size": len(body)}}}]}, None)


def stored_keys():
    listed = boto3.client("s3").list_objects_v2(Bucket="papers-files-test")
    return [o["Key"] for o in listed.get("Contents", [])]


def saved_as(call, document_id, file_id, query=""):
    """The file name a download gets."""
    _, body = call("GET", f"/documents/{document_id}/files/{file_id}/download", query=query)
    return parse_qs(urlparse(body["url"]).query)["response-content-disposition"][0]


def age(document_id, **changes):
    item = store.table.get_item(Key={"userId": "alex", "fileId": document_id})["Item"]
    for file in item["files"].values():
        file["addedAt"] = "2020-01-01T00:00:00Z"
    store.table.put_item(Item=item | changes)


# --- Uploading ---

def test_upload_link_fixes_key_type_and_size(call):
    _, body = call("POST", "/documents", {"name": "x", "files": [PDF]})
    document, upload = body["document"], body["uploads"][0]
    assert document["status"] == "uploading"
    assert not {"userId", "expiresAt"} & document.keys()
    assert upload["url"].startswith("https://papers-files-test.s3.us-east-1.amazonaws.com")

    policy = json.loads(base64.b64decode(upload["fields"]["policy"]))
    assert ["content-length-range", 1, 40 * 1024 * 1024] in policy["conditions"]
    assert {"Content-Type": "application/pdf"} in policy["conditions"]
    assert {"key": f"files/alex/{document['documentId']}/{upload['fileId']}"} in policy["conditions"]
    expires = datetime.fromisoformat(policy["expiration"])
    assert expires - datetime.now(timezone.utc) <= timedelta(minutes=5)


def test_empty_name_comes_from_the_first_file(call):
    _, body = call("POST", "/documents", {"name": " ", "files": [PDF]})
    assert body["document"]["name"] == "scan"


@pytest.mark.parametrize("change, status", [
    ({"size": 40 * 1024 * 1024}, 201),
    ({"size": 40 * 1024 * 1024 + 1}, 413),
    ({"size": 0}, 400),
    ({"contentType": "image/tiff"}, 400),
    ({"fileName": ""}, 400),
    ({"label": "x" * 51}, 400),
    ({"extra": "x"}, 400),
])
def test_file_rules(call, change, status):
    got, body = call("POST", "/documents", {"files": [FRONT, PDF | change]})
    assert got == status
    if status != 201:
        assert set(body["error"]) == {"code", "message"}
        assert store.list_documents("alex") == []


def test_file_limits(call, monkeypatch):
    assert call("POST", "/documents", {"files": []})[0] == 400
    assert call("POST", "/documents", {"files": [PDF] * 11})[0] == 400
    document_id, _ = create(call, *[PDF] * 9)
    assert call("POST", f"/documents/{document_id}/files", {"files": [PDF] * 2})[0] == 409
    assert call("POST", f"/documents/{document_id}/files", {"files": [PDF]})[0] == 201
    monkeypatch.setattr("app.MAX_FILES_PER_USER", 11)
    assert call("POST", "/documents", {"files": [PDF] * 2})[0] == 409
    assert call("POST", "/documents", {"files": [PDF] * 2}, user="sam")[0] == 201


# --- Several files in one document ---

def test_front_and_back_make_one_document(call):
    document_id, (front, back) = create(call, FRONT, BACK)
    arrive(document_id, back)
    document = call("GET", f"/documents/{document_id}")[1]
    assert document["status"] == "uploading"
    assert [(f["label"], f["arrived"]) for f in document["files"]] == [("front", False), ("back", True)]
    assert call("GET", f"/documents/{document_id}/files/{front}/download")[0] == 409

    arrive(document_id, front)
    documents = call("GET", "/documents")[1]["documents"]
    assert len(documents) == 1
    assert documents[0]["status"] == "failed" and len(documents[0]["files"]) == 2
    assert "expiresAt" not in store.get_document("alex", document_id)
    assert len(call("GET", "/documents", query="q=back")[1]["documents"]) == 1


def test_remove_a_file(call):
    document_id, (front, back) = create(call, FRONT, BACK)
    path = f"/documents/{document_id}/files"
    assert call("DELETE", f"{path}/{front}")[0] == 409
    arrive(document_id, front, back)
    status, body = call("DELETE", f"{path}/{front}")
    assert (status, [f["fileId"] for f in body["files"]]) == (200, [back])
    assert stored_keys() == [f"files/alex/{document_id}/{back}"]
    assert call("DELETE", f"{path}/{back}")[1]["error"]["code"] == "last_file"
    assert call("DELETE", f"{path}/{front}")[0] == 404


def test_delete_removes_every_file_and_the_record(call):
    document_id, files = create(call, FRONT, BACK)
    arrive(document_id, *files)
    assert call("DELETE", f"/documents/{document_id}")[0] == 204
    assert call("GET", f"/documents/{document_id}")[0] == 404
    assert stored_keys() == []
    assert extract.arrived("alex", document_id, files[0], 11) is False
    assert store.list_documents("alex") == []


def test_abandoned_files_are_left_out(call):
    document_id, (front, _) = create(call, FRONT, BACK)
    arrive(document_id, front)
    age(document_id)
    document = call("GET", f"/documents/{document_id}")[1]
    assert [f["label"] for f in document["files"]] == ["front"]
    assert (document["status"], document["error"]) == ("failed", "Some files didn't finish uploading.")


# --- File names ---

def test_downloads_use_the_given_name(call):
    document_id, (front, back) = create(call, FRONT, BACK)
    arrive(document_id, front, back)
    assert saved_as(call, document_id, front) == "attachment; filename*=UTF-8''Driver%20license%20-%20front.jpg"
    assert saved_as(call, document_id, front, "inline=true").startswith("inline;")

    call("PATCH", f"/documents/{document_id}", {"name": "License"})
    status, body = call("PATCH", f"/documents/{document_id}/files/{back}", {"label": "reverse"})
    assert (status, body["files"][1]["label"]) == (200, "reverse")
    assert saved_as(call, document_id, back).endswith("License%20-%20reverse.jpg")


@pytest.mark.parametrize("name, files, expected", [
    ("Passport", [PDF], "Passport.pdf"),
    ("passport.PDF", [PDF], "passport.pdf"),
    ("Letter", [PDF, PDF], "Letter - 1.pdf"),
    ("a/b:c", [PDF], "a-b-c.pdf"),
])
def test_file_name(call, name, files, expected):
    document_id, _ = create(call, *files, name=name)
    document = store.get_document("alex", document_id)
    assert store.file_name(document, document["files"][0]) == expected


# --- Documents stored before they could have several files ---

@pytest.fixture
def old():
    store.table.put_item(Item={
        "userId": "alex", "fileId": "f_old", "name": "Old", "secondaryName": None, "status": "failed",
        "originalFileName": "IMG_9.png", "contentType": "image/png", "size": 5, "error": "x",
        "createdAt": "2026-12-24T16:30:10Z", "docType": None, "summary": None, "fields": [], "extraction": None,
    })
    boto3.client("s3").put_object(Bucket="papers-files-test", Key="files/alex/f_old", Body=b"image")


def test_old_document_still_works(call, old):
    document = call("GET", "/documents")[1]["documents"][0]
    assert (document["documentId"], document["name"], len(document["files"])) == ("f_old", "Old", 1)
    assert saved_as(call, "f_old", "original") == "attachment; filename*=UTF-8''Old.png"
    url = call("GET", "/documents/f_old/files/original/download")[1]["url"]
    assert urlparse(url).path == "/files/alex/f_old"

    new = call("POST", "/documents/f_old/files", {"files": [BACK]})[1]["uploads"][0]["fileId"]
    arrive("f_old", new)
    assert call("PATCH", "/documents/f_old/files/original", {"label": "front"})[0] == 200
    labels = [f["label"] for f in call("GET", "/documents/f_old")[1]["files"]]
    assert labels == ["front", "back"]
    assert call("DELETE", "/documents/f_old")[0] == 204
    assert stored_keys() == []


def test_old_document_can_be_labelled_first(call, old):
    assert call("PATCH", "/documents/f_old/files/original", {"label": "front"})[1]["files"][0]["label"] == "front"


# --- Everything else ---

@pytest.mark.parametrize("method, path, body", [
    ("GET", "", None), ("PATCH", "", {"name": "x"}), ("DELETE", "", None),
    ("POST", "/files", {"files": [PDF]}), ("GET", "/files/{file}/download", None),
    ("PATCH", "/files/{file}", {"label": "x"}), ("DELETE", "/files/{file}", None),
])
def test_another_users_document_is_not_found(call, add, method, path, body):
    document_id = add(user="alex")
    before = store.get_document("alex", document_id)
    path = path.replace("{file}", before["files"][0]["fileId"])
    assert call(method, f"/documents/{document_id}{path}", body, user="sam")[0] == 404
    assert call("GET", "/documents", user="sam")[1]["documents"] == []
    assert store.get_document("alex", document_id) == before


def test_stuck_document_is_reported_as_failed(call, add):
    old, recent = "2020-01-01T00:00:00Z", store._iso(datetime.now(timezone.utc))
    stuck = add(status="processing", processingAt=old)
    busy = add(status="processing", processingAt=recent)
    assert call("GET", f"/documents/{stuck}")[1]["status"] == "failed"
    assert call("GET", f"/documents/{busy}")[1]["status"] == "processing"


def test_unknown_route_uses_the_error_format(call):
    status, body = call("GET", "/nothing")
    assert (status, body["error"]["code"]) == (404, "not_found")


def test_logs_leave_out_private_data(call, add, capsys, monkeypatch):
    document_id = add(name="Secret name")
    call("GET", "/documents", query="q=private-search")
    call("GET", f"/documents/{document_id}")

    def broken(*_):
        raise RuntimeError("Secret name")

    monkeypatch.setattr(store, "list_documents", broken)
    status, body = call("GET", "/documents")
    assert (status, body["error"]["code"]) == (500, "internal")
    logs = capsys.readouterr().out
    assert document_id in logs and "RuntimeError" in logs
    for private in ("Secret", "private-search", "X-Amz"):
        assert private not in logs
