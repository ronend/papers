import json
import os
from contextlib import nullcontext
from types import SimpleNamespace

os.environ.update(
    AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test", AWS_SESSION_TOKEN="test",
    AWS_REGION="us-east-1", AWS_DEFAULT_REGION="us-east-1",
    FILES_TABLE="papers-test", FILES_BUCKET="papers-files-test",
    EXTRACT_FUNCTION="papers-extract",
)
os.environ.pop("AWS_PROFILE", None)

import boto3
import pytest
from moto import mock_aws

import contract


@pytest.fixture(autouse=True)
def aws():
    with mock_aws():
        boto3.client("dynamodb").create_table(
            TableName="papers-test",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "userId", "AttributeType": "S"},
                {"AttributeName": "fileId", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "userId", "KeyType": "HASH"},
                {"AttributeName": "fileId", "KeyType": "RANGE"},
            ],
        )
        boto3.client("s3").create_bucket(Bucket="papers-files-test")
        yield


class Model:
    """Stands in for Claude. Set `answer`, or `error` or `stop_reason`, and look at `requests`."""

    def __init__(self):
        self.requests, self.error, self.stop_reason = [], None, "end_turn"
        self.answer = {
            "secondary_name": "Ohio driver license, Alex Doe", "doc_type": "driver_license",
            "description": "A driver license.", "subject": "", "issue_date": "", "expiry_date": "", "fields": [],
        }

    def create(self, **request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            content=[
                SimpleNamespace(type="thinking", thinking=""),
                SimpleNamespace(type="text", text=json.dumps(self.answer)),
            ],
            usage=SimpleNamespace(input_tokens=1200, output_tokens=300),
        )


@pytest.fixture(autouse=True)
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr("prompt.AnthropicBedrock", lambda **_: nullcontext(SimpleNamespace(messages=fake)))
    return fake


@pytest.fixture(autouse=True)
def invoked(monkeypatch):
    """The events the API sent to the extract Lambda. Run them with `handler.handler`."""
    import store

    events = []
    monkeypatch.setattr(
        store, "aws_lambda", SimpleNamespace(invoke=lambda **call: events.append(json.loads(call["Payload"]))))
    return events


@pytest.fixture
def call():
    """Call the Lambda with the event API Gateway sends after checking a token."""
    from app import handler

    def send(method, path, body=None, query="", user="alex"):
        response = handler(
            {
                "version": "2.0",
                "routeKey": "ANY /api/papers/{proxy+}",
                "rawPath": f"/api/papers{path}",
                "rawQueryString": query,
                "headers": {"content-type": "application/json", "host": "test"},
                "requestContext": {
                    "http": {"method": method, "path": f"/api/papers{path}", "sourceIp": "127.0.0.1"},
                    "authorizer": {"jwt": {"claims": {"sub": user}, "scopes": ["openid"]}},
                    "stage": "$default",
                },
                "body": json.dumps(body) if body is not None else None,
                "isBase64Encoded": False,
            },
            None,
        )
        text = response.get("body")
        result = json.loads(text) if text else None
        contract.check_response(method, path, response["statusCode"], result)
        return response["statusCode"], result

    return send


@pytest.fixture
def add():
    """Store a document that has already been read."""
    import store

    def save(user="alex", name="Alex passport", fields=(), **values):
        new = {"fileName": "scan.pdf", "contentType": "application/pdf", "size": 10, "label": ""}
        document_id = store.create_document(user, name, [new], True)["documentId"]
        item = store.table.get_item(Key={"userId": user, "fileId": document_id})["Item"]
        item.pop("expiresAt")
        for file in item["files"].values():
            file["arrived"] = True
        item |= {"status": "ready", "fields": list(fields), "readFiles": sorted(item["files"]), **values}
        store.table.put_item(Item=item)
        return document_id

    return save


def field(key, value, type="text", sensitive=False, **values):
    return {
        "key": key, "label": key.replace("_", " "), "value": value, "type": type,
        "sensitive": sensitive, "page": 1, "check": False, "edited": False, **values,
    }
