import pytest

import store
from conftest import field

PASSPORT = [
    field("document_number", "X1234567", sensitive=True),
    field("expiry_date", "2030-12-01", "date", check=True),
    field("issuer", "US Department of State"),
]


def names(call, query):
    status, body = call("GET", "/documents", query=query)
    assert status == 200
    return {f["name"] for f in body["documents"]}


@pytest.fixture
def library(add):
    add(name="Passport", docType="passport", secondaryName="US passport, Alex Doe", fields=PASSPORT,
        expiryDate="2030-12-01", createdAt="2026-01-05T10:00:00Z")
    add(name="Car", docType="bank_statement", description="A Honda loan.",
        fields=[field("total_amount", "$1,234.50", "number"), field("note", "a:b:c")],
        createdAt="2026-02-05T10:00:00Z")


@pytest.mark.parametrize("query, expected", [
    ("", {"Passport", "Car"}),
    ("q=HONDA", {"Car"}),
    ("q=alex+doe", {"Passport"}),
    ("q=bank+statement", {"Car"}),
    ("q=department", {"Passport"}),
    ("q=X1234567", set()),
    ("filter=document_number:eq:X1234567", set()),
    ("filter=doc_type:eq:passport", {"Passport"}),
    ("filter=issuer:contains:state", {"Passport"}),
    ("filter=issuer:contains:state&filter=expiry_date:lt:2027-06-01", set()),
    ("filter=issuer:contains:state&filter=expiry_date:gt:2027-06-01", {"Passport"}),
    ("filter=total_amount:gt:999", {"Car"}),
    ("filter=total_amount:eq:1234.5", {"Car"}),
    ("filter=note:eq:a:b:c", {"Car"}),
    ("filter=created_at:eq:2026-02-05", {"Car"}),
    ("filter=created_at:lt:2026-02-01", {"Passport"}),
    ("filter=content_type:contains:pdf", {"Passport", "Car"}),
    ("filter=missing:eq:x", set()),
])
def test_filtering(call, library, query, expected):
    assert names(call, query) == expected


@pytest.mark.parametrize("bad", ["issuer", "issuer:like:x", "issuer:eq:", ":eq:x"])
def test_bad_filter(call, bad):
    assert call("GET", "/documents", query=f"filter={bad}")[0] == 400


def test_list_shape(call, library):
    _, body = call("GET", "/documents", query="q=honda")
    assert "fields" not in body["documents"][0]
    assert body["filters"] == {
        "docTypes": ["bank_statement", "passport"],
        "subjects": [],
        "tags": [],
        "fieldKeys": ["expiry_date", "issuer", "note", "total_amount"],
    }
    assert [f["name"] for f in call("GET", "/documents")[1]["documents"]] == ["Car", "Passport"]


def test_correct_a_value_and_find_it(call, add):
    document_id = add(fields=PASSPORT)
    status, body = call("PATCH", f"/documents/{document_id}", {
        "name": "New name", "docType": "visa",
        "expiryDate": "2031-01-02", "fields": {"issuer": "", "document_number": "Y1"},
    })
    assert status == 200
    assert (body["name"], body["docType"]) == ("New name", "visa")
    fields = {f["key"]: f for f in body["fields"]}
    assert set(fields) == {"document_number"}
    assert fields["document_number"]["edited"]
    assert body["expiryDate"] == "2031-01-02"
    assert names(call, "filter=expiry_date:eq:2031-01-02") == {"New name"}


def test_saving_unchanged_only_clears_the_check(call, add):
    document_id = add(fields=[field("date_of_birth", "2001-12-01", "date", check=True)])
    _, body = call("PATCH", f"/documents/{document_id}", {"fields": {"date_of_birth": "2001-12-01"}})
    assert (body["fields"][0]["check"], body["fields"][0]["edited"]) == (False, False)


@pytest.mark.parametrize("change", [
    {"name": ""}, {"name": None}, {"docType": "spaceship"}, {"status": "ready"},
    {"fields": {"expiry_date": "2030-12-02"}}, {"fields": {"date_of_birth": "2030-02-30"}},
    {"expiryDate": "2030-02-30"}, {"issueDate": "20301201"}, {"state": "lost"}, {"tags": ["x" * 51]},
    {"tags": [""]}, {"tags": ["a,b"]}, {"tags": [str(n) for n in range(11)]}, {"tags": "car"}, {"tags": None},
    {"fields": {"new_key": "x"}}, {"fields": {"issuer": "x" * 501}},
])
def test_invalid_corrections_change_nothing(call, add, change):
    document_id = add(fields=[*PASSPORT, field("date_of_birth", "2001-12-01", "date")])
    before = call("GET", f"/documents/{document_id}")[1]
    assert call("PATCH", f"/documents/{document_id}", change)[0] == 400
    assert call("GET", f"/documents/{document_id}")[1] == before


@pytest.mark.parametrize("status", ["uploading", "processing", "failed", "ready"])
def test_any_document_can_be_renamed(call, add, status):
    document_id = add(status=status, error="why")
    code, body = call("PATCH", f"/documents/{document_id}", {"name": "New name"})
    assert (code, body["name"], body["status"], body["error"]) == (200, "New name", status, "why")


@pytest.mark.parametrize("change", [
    {"fields": {}}, {"name": "x", "fields": {}},
])
def test_values_cant_change_while_being_read(call, add, change):
    document_id = add(status="processing")
    assert call("PATCH", f"/documents/{document_id}", change)[0] == 409
    assert call("GET", f"/documents/{document_id}")[1]["name"] == "Alex passport"


def test_renaming_doesnt_bring_back_a_deleted_document(call, add):
    before = store.get_document("alex", add())
    store.delete_document(before)
    with pytest.raises(store.Conflict):
        store.save_changes(before, {"name": "x"})
    assert store.list_documents("alex") == []


def test_a_change_made_elsewhere_is_not_overwritten(call, add):
    before = store.get_document("alex", add(fields=PASSPORT))
    store.save_changes(before, {"fields": PASSPORT[:1]})
    with pytest.raises(store.Conflict):
        store.save_changes(before, {"fields": PASSPORT})


# --- Properties every document has ---

PROPERTIES = {
    "name": "Title", "subject": "Alex Doe", "description": "What it is", "docType": "visa", "issueDate": "2026-01-02",
    "expiryDate": "2027-01-02", "tags": ["travel", "Work"], "state": "archived",
}


def test_new_document_has_every_property(call):
    file = {"fileName": "a.pdf", "contentType": "application/pdf", "size": 1}
    document = call("POST", "/documents", {"name": "Mine", "files": [file]})[1]["document"]
    assert {k: document[k] for k in PROPERTIES} == {
        "name": "Mine", "subject": "", "description": "", "docType": None, "issueDate": "", "expiryDate": "", "tags": [],
        "state": "current",
    }
    assert "storedFields" not in document


@pytest.mark.parametrize("status", ["uploading", "processing", "failed", "ready"])
def test_properties_can_change_at_any_time(call, add, status):
    document_id = add(status=status)
    code, body = call("PATCH", f"/documents/{document_id}", PROPERTIES)
    assert (code, {k: body[k] for k in PROPERTIES}) == (200, PROPERTIES)
    code, body = call("PATCH", f"/documents/{document_id}", {"expiryDate": "", "tags": [], "state": "current"})
    assert (body["expiryDate"], body["tags"], body["state"], body["issueDate"]) == ("", [], "current", "2026-01-02")


def test_filter_by_properties(call, add):
    call("PATCH", f"/documents/{add(name='A')}", PROPERTIES | {"name": "A"})
    add(name="B")
    for query in ("filter=state:eq:archived", "filter=tag:eq:Travel", "filter=tag:eq:work", "filter=tag:eq:travel&filter=tag:eq:work", "q=travel", "q=work", "q=alex+doe", "filter=subject:eq:alex+doe", "q=what+it",
                  "filter=expiry_date:gt:2026-12-31", "filter=issue_date:lt:2026-12-31"):
        assert names(call, query) == {"A"}, query
    assert names(call, "filter=state:eq:current") == {"B"}
    assert names(call, "filter=expiry_date:lt:2099-01-01") == {"A"}  # no date isn't an early date
    body = call("GET", "/documents", query="filter=state:eq:current")[1]
    assert body["filters"] == {
        "docTypes": ["visa"], "subjects": ["Alex Doe"], "tags": ["travel", "Work"],
        "fieldKeys": ["expiry_date", "issue_date"],
    }
    assert body["total"] == 2


def test_repeated_tags_are_kept_once(call, add):
    first, second = add(), add()
    assert call("PATCH", f"/documents/{first}", {"tags": ["Car", " home ", "car"]})[1]["tags"] == ["Car", "home"]
    call("PATCH", f"/documents/{second}", {"tags": ["HOME"]})
    assert len(call("GET", "/documents")[1]["filters"]["tags"]) == 2


def tags_of(call, document_id):
    return call("GET", f"/documents/{document_id}")[1]["tags"]


def test_tag_several_documents(call, add):
    first, second, other = add(tags=["ID"]), add(status="processing"), add(tags=["home"])
    body = {"documentIds": [first, second, first], "addTags": ["car", "id", "Car"]}
    assert call("PATCH", "/documents", body) == (204, None)
    assert call("PATCH", "/documents", body) == (204, None)  # again changes nothing
    assert [tags_of(call, d) for d in (first, second, other)] == [["ID", "car"], ["car", "id"], ["home"]]


def test_tagging_changes_all_or_nothing(call, add):
    first, full = add(), add(name="Full", tags=[str(n) for n in range(10)])
    theirs = add(user="sam")
    for body, status in (
        ({"documentIds": [first, full], "addTags": ["car"]}, 409),
        ({"documentIds": [first, theirs], "addTags": ["car"]}, 404),
        ({"documentIds": [first, "missing"], "addTags": ["car"]}, 404),
        ({"documentIds": [first], "addTags": ["a,b"]}, 400),
        ({"documentIds": [first], "addTags": []}, 400),
        ({"documentIds": [], "addTags": ["car"]}, 400),
    ):
        assert call("PATCH", "/documents", body)[0] == status
    assert tags_of(call, first) == []
    assert call("GET", f"/documents/{theirs}", user="sam")[1]["tags"] == []


def test_tagging_keeps_tags_added_elsewhere_and_skips_deleted_documents(call, add):
    changed, deleted = add(tags=["old"]), add()
    stale = store.list_documents("alex")
    call("PATCH", f"/documents/{changed}", {"tags": ["new"]})
    call("DELETE", f"/documents/{deleted}")
    store.add_tags(stale, ["car"])
    assert tags_of(call, changed) == ["new", "car"]
    assert call("GET", f"/documents/{deleted}")[0] == 404


def test_tagging_an_older_document_keeps_its_single_tag(call, add):
    document_id = add(tag="car")
    item = store.table.get_item(Key={"userId": "alex", "fileId": document_id})["Item"]
    del item["tags"]
    store.table.put_item(Item=item)
    call("PATCH", "/documents", {"documentIds": [document_id], "addTags": ["ID"]})
    assert tags_of(call, document_id) == ["car", "ID"]


def test_the_single_tag_of_an_older_document_is_kept(call, add):
    document_id = add()
    item = store.table.get_item(Key={"userId": "alex", "fileId": document_id})["Item"]
    del item["tags"]
    store.table.put_item(Item=item | {"tag": "car"})
    document = call("GET", f"/documents/{document_id}")[1]
    assert (document["tags"], "tag" in document) == (["car"], False)
    assert call("PATCH", f"/documents/{document_id}", {"tags": []})[1]["tags"] == []
    assert call("GET", f"/documents/{document_id}")[1]["tags"] == []


def test_document_read_before_it_had_these_properties(call, add):
    document_id = add(fields=PASSPORT)
    item = store.table.get_item(Key={"userId": "alex", "fileId": document_id})["Item"]
    for name in ("subject", "description", "issueDate", "expiryDate", "tags", "state"):
        del item[name]
    store.table.put_item(Item=item | {"summary": "A passport."})

    path = f"/documents/{document_id}"
    document = call("GET", path)[1]
    assert (document["description"], document["issueDate"], document["expiryDate"]) == ("A passport.", "", "2030-12-01")
    assert (document["state"], "summary" in document) == ("current", False)
    assert [f["key"] for f in document["fields"]] == ["document_number", "issuer"]

    # Correcting another value, or the other date, doesn't lose the date.
    assert call("PATCH", path, {"issueDate": "2020-12-01"})[1]["expiryDate"] == "2030-12-01"
    assert call("PATCH", path, {"fields": {"issuer": "US"}})[0] == 200
    document = call("GET", path)[1]
    assert (document["issueDate"], document["expiryDate"]) == ("2020-12-01", "2030-12-01")


# --- Subjects ---

@pytest.fixture
def subjects(call, add):
    """Sets the subjects of three documents, and lists all of them."""
    ids = [add(name=str(n)) for n in range(3)]
    for document_id, subject in zip(ids, ["Alex Doe", "alex doe", "Car"]):
        assert call("PATCH", f"/documents/{document_id}", {"subject": subject})[0] == 200
    return ids, lambda: {s["name"]: s["documents"] for s in call("GET", "/subjects")[1]["subjects"]}


def test_a_subject_is_created_by_using_it(call, subjects):
    ids, listed = subjects
    assert listed() == {"Alex Doe": 2, "Car": 1}
    assert call("PATCH", f"/documents/{ids[2]}", {"subject": "CAR"})[1]["subject"] == "CAR"  # its only document
    call("PATCH", f"/documents/{ids[2]}", {"subject": ""})
    assert listed() == {"Alex Doe": 2}
    assert call("PATCH", f"/documents/{ids[2]}", {"subject": "x" * 101})[0] == 400


def test_rename_merge_and_remove_a_subject(call, subjects):
    ids, listed = subjects
    status, body = call("PATCH", "/subjects", {"name": "ALEX DOE", "newName": "Alexandra Doe"})
    assert (status, body["subjects"][0]) == (200, {"name": "Alexandra Doe", "documents": 2})
    call("PATCH", "/subjects", {"name": "Alexandra Doe", "newName": "alexandra doe"})
    assert listed() == {"alexandra doe": 2, "Car": 1}
    call("PATCH", "/subjects", {"name": "Car", "newName": "Alexandra DOE"})
    assert listed() == {"alexandra doe": 3}
    call("PATCH", "/subjects", {"name": "alexandra doe", "newName": ""})
    assert listed() == {} and len(store.list_documents("alex")) == 3


@pytest.mark.parametrize("body, status", [
    ({"name": "Nobody", "newName": "x"}, 404), ({"name": "", "newName": "x"}, 400), ({"name": "Car"}, 400),
])
def test_subject_errors(call, subjects, body, status):
    assert call("PATCH", "/subjects", body)[0] == status


def test_subjects_belong_to_one_user_and_stay_out_of_logs(call, subjects, capsys):
    assert call("GET", "/subjects", user="sam")[1] == {"subjects": []}
    assert call("PATCH", "/subjects", {"name": "Car", "newName": "x"}, user="sam")[0] == 404
    call("PATCH", "/subjects", {"name": "Car", "newName": "Van"})
    assert "Car" not in capsys.readouterr().out


def test_marked_values_are_on_the_card(call, add):
    marked = add(name="Passport", subject="Alex Doe", fields=PASSPORT)
    add(name="Plain", subject="Alex Doe", fields=PASSPORT)
    add(name="Other", subject="Acme", fields=PASSPORT)
    for item in ("fields.document_number", "issueDate", "fields.issuer"):
        assert call("PATCH", f"/documents/{marked}/marks", {"item": item, "marked": True})[0] == 200
    status, body = call("PATCH", f"/documents/{marked}/marks", {"item": "fields.issuer", "marked": False})
    assert (status, body["marked"]) == (200, ["fields.document_number", "issueDate"])
    assert len(body["fields"]) == 2  # the page still gets every field

    _, body = call("GET", "/documents", query="filter=subject:eq:alex+doe&cards=true")
    cards = {d["name"]: ([f["value"] for f in d["fields"]], d["marked"]) for d in body["documents"]}
    assert cards == {"Passport": (["X1234567"], ["fields.document_number", "issueDate"]), "Plain": ([], [])}
    _, body = call("GET", "/documents")
    assert all("fields" not in d for d in body["documents"])


def test_the_last_mark_can_be_taken_off(call, add):
    path = f"/documents/{add()}/marks"
    call("PATCH", path, {"item": "tags", "marked": True})
    assert call("PATCH", path, {"item": "tags", "marked": False})[1]["marked"] == []
    assert call("PATCH", path, {"item": "tags", "marked": False})[1]["marked"] == []


@pytest.mark.parametrize("item", ["userId", "issuer", "fields.missing", ""])
def test_only_existing_values_can_be_marked(call, add, item):
    assert call("PATCH", f"/documents/{add(fields=PASSPORT)}/marks", {"item": item, "marked": True})[0] == 400


def test_another_users_document_cant_be_marked(call, add):
    assert call("PATCH", f"/documents/{add()}/marks", {"item": "tags", "marked": True}, user="sam")[0] == 404


# --- Fields the user adds ---

@pytest.mark.parametrize("status", ["uploading", "failed", "ready"])
def test_add_fields(call, add, status):
    document_id = add(status=status, fields=PASSPORT[2:])
    status, body = call("POST", f"/documents/{document_id}/fields", {"fields": [
        {"label": "Issuer", "value": "Second"}, {"label": "Locker code", "value": "4411", "sensitive": True},
        {"label": "\u05de\u05e1\u05e4\u05e8 \u05ea\u05d9\u05e7", "value": "7"},
        {"label": "Card no.", "key": "document_number", "value": "AB1"},
        {"label": "Renewal", "value": "2030-01-02", "type": "date"}, {"label": "!", "value": "x"},
    ]})
    assert status == 201
    assert [(f["key"], f["sensitive"]) for f in body["fields"]] == [
        ("issuer", False), ("issuer_2", False), ("locker_code", True),
        ("\u05de\u05e1\u05e4\u05e8_\u05ea\u05d9\u05e7", False), ("document_number", True), ("renewal", False), ("value", False)]
    assert "storedStatus" not in body
    assert names(call, "filter=renewal:lt:2031-01-01") == {"Alex passport"}
    assert names(call, "q=4411") == set()
    assert call("PATCH", f"/documents/{document_id}/marks", {"item": "fields.locker_code", "marked": True})[0] == 200
    _, body = call("PATCH", f"/documents/{document_id}", {"fields": {"issuer_2": "", "locker_code": "5522"}})
    assert {f["key"]: f["value"] for f in body["fields"]}.get("locker_code") == "5522" and len(body["fields"]) == 6


@pytest.mark.parametrize("field", [
    {"label": "", "value": "x"}, {"label": "a", "value": " "}, {"label": "a"}, {"label": "a", "value": "x" * 501},
    {"label": "Expiry date", "value": "2030-01-01"}, {"label": "a", "value": "2030-02-31", "type": "date"},
    {"label": "a", "value": "x", "key": "a:b"}, {"label": "a", "value": "x", "edited": True},
])
def test_invalid_fields_add_nothing(call, add, field):
    document_id = add()
    file = {"fileName": "a.pdf", "contentType": "application/pdf", "size": 5}
    assert call("POST", f"/documents/{document_id}/fields", {"fields": [{"label": "ok", "value": "1"}, field]})[0] == 400
    assert call("POST", "/documents", {"files": [file], "fields": [field]})[0] == 400
    documents = store.list_documents("alex")
    assert len(documents) == 1 and documents[0]["fields"] == []


def test_adding_fields_has_limits(call, add):
    many = [{"label": "n", "value": "1"}] * 200
    document_id = add()
    path = f"/documents/{document_id}/fields"
    assert call("POST", path, {"fields": many})[0] == 201
    assert call("POST", path, {"fields": many[:1]})[0] == 409
    assert call("POST", path, {"fields": many[:1]}, user="sam")[0] == 404
    assert call("POST", f"/documents/{add(status='processing')}/fields", {"fields": many[:1]})[0] == 409
