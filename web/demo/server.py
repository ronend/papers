"""The papers API with made-up documents, for `npm run demo`.

The real code, over an in-memory stand-in for AWS and with a fake AI. Nothing
leaves this computer, and everything is forgotten when it stops. It runs with
papers/.venv, which has the packages of papers/tests/requirements.txt.
"""

import asyncio
import io
import json
import os
import sys
import threading
import time
from contextlib import nullcontext
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse

BUCKET = "papers-demo"
os.environ.update(
    AWS_ACCESS_KEY_ID="demo", AWS_SECRET_ACCESS_KEY="demo", AWS_SESSION_TOKEN="demo",
    AWS_REGION="us-east-1", AWS_DEFAULT_REGION="us-east-1",
    FILES_TABLE="papers-demo", FILES_BUCKET=BUCKET, EXTRACT_FUNCTION="papers-extract",
)
os.environ.pop("AWS_PROFILE", None)
papers = Path(__file__).resolve().parents[2] / "papers"
sys.path[:0] = [str(papers / "api"), str(papers / "extract")]

from moto import mock_aws

mock_aws().start()

import boto3
from PIL import Image, ImageDraw, ImageFont

boto3.client("dynamodb").create_table(
    TableName="papers-demo", BillingMode="PAY_PER_REQUEST",
    AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("userId", "fileId")],
    KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "fileId", "KeyType": "RANGE"}],
)
s3 = boto3.client("s3")
s3.create_bucket(Bucket=BUCKET)

import app
import handler as extract
import prompt
import store

FILES = f"https://{BUCKET}.s3.us-east-1.amazonaws.com/"
lock = threading.RLock()


def field(key, label, value, type="text", **more):
    return {"key": key, "label": label, "value": value, "type": type, "sensitive": False, "page": 1} | more


def answer(**_):
    found = {
        "secondary_name": "Example document, Alex Doe", "doc_type": "other", "subject": "Alex Doe",
        "description": "A made-up answer from the demo's fake AI.", "issue_date": "2026-01-15", "expiry_date": "",
        "fields": [
            field("document_number", "Document number", "DEMO123456", sensitive=True),
            field("issuer", "Issuer", "Example Office"), field("total_amount", "Total", "$120.50", "number"),
        ],
    }
    return SimpleNamespace(
        stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(found))],
        usage=SimpleNamespace(input_tokens=0, output_tokens=0))


prompt.AnthropicBedrock = lambda **_: nullcontext(SimpleNamespace(messages=SimpleNamespace(create=answer)))


def later(event):
    """Run the extract Lambda after a moment, so "Reading…" can be seen."""
    def run():
        with lock:
            extract.handler(event, None)
    threading.Timer(1.5, run).start()


store.aws_lambda = SimpleNamespace(invoke=lambda **call: later(json.loads(call["Payload"])))


def picture(title, color, kind="PNG", size=(1200, 760)):
    image = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((40, 40, size[0] - 40, size[1] - 40), outline="white", width=6)
    draw.text((90, 90), title, fill="white", font=ImageFont.load_default(72))
    for y in range(260, size[1] - 120, 70):
        draw.rectangle((90, y, size[0] - 200 - y % 170, y + 22), fill="white")
    output = io.BytesIO()
    image.save(output, kind)
    return output.getvalue()


def sample(name, files, fields=(), read=True, status="ready", created="2026-12-20", **values):
    kinds = [{"fileName": "a", "contentType": kind, "size": 9, "label": label} for label, kind, _ in files]
    document = store.create_document("demo", name, kinds, read)
    for file, (_, _, body) in zip(document["files"], files):
        s3.put_object(Bucket=BUCKET, Key=f"files/demo/{document['documentId']}/{file['fileId']}", Body=body)
    item = store.table.get_item(Key={"userId": "demo", "fileId": document["documentId"]})["Item"]
    del item["expiresAt"]
    for file in item["files"].values():
        file["arrived"] = True
    if read:
        item |= {"readFiles": sorted(item["files"]), "extraction": {"pages": 1, "pagesRead": 1}}
    item |= {"status": status, "createdAt": f"{created}T10:00:00Z", **values}
    item["fields"] = [{"check": False, "edited": False} | f for f in fields]
    store.table.put_item(Item=item)


def samples():
    png, pdf = "image/png", "application/pdf"
    sample("Alex passport", [("", png, picture("PASSPORT", "#3b5876"))], [
        field("document_number", "Passport number", "X12344492", sensitive=True),
        field("person_name", "Name", "Alex Doe"),
        field("date_of_birth", "Date of birth", "1988-05-17", "date"),
        field("nationality", "Nationality", "United States", check=True),
        field("locker", "Locker code", "4411-2098", sensitive=True, edited=True, page=None),
    ], docType="passport", subject="Alex Doe", secondaryName="US passport, Alex Doe, expires Dec 2030",
        description="United States passport issued to Alex Doe.", issueDate="2020-12-01", expiryDate="2030-12-01",
        tags=["travel", "ID"], marked={"fields.document_number", "expiryDate", "fields.person_name"}, created="2026-12-23")
    sample("Driver license", [("front", png, picture("DRIVER LICENSE", "#5b7f6b")), ("back", png, picture("BACK", "#6b7f8b"))], [
        field("document_number", "License number", "SV998120", sensitive=True), field("state", "State", "Ohio", edited=True),
    ], docType="driver_license", subject="Alex Doe", secondaryName="Ohio driver license, Alex Doe",
        issueDate="2024-12-01", expiryDate="2028-12-01", tags=["car", "ID"],
        marked={"fields.document_number", "expiryDate", "tags"}, created="2026-12-22")
    sample("Car insurance", [("", pdf, picture("INSURANCE POLICY", "#80624a", "PDF", (850, 1100)))], [
        field("policy_number", "Policy number", "PL-20931"), field("total_amount", "Yearly price", "$1,234.50", "number"),
    ], docType="insurance", subject="Family car", description="Yearly car insurance.", issueDate="2026-03-01",
        expiryDate="2027-03-01", tags=["car"], marked={"fields.policy_number", "fields.total_amount"}, created="2026-12-18")
    sample("Apartment photos", [("", png, picture("LIVING ROOM", "#7a6a8a"))], read=False, tags=["home"], created="2026-12-15")
    sample("Blurry receipt", [("", png, picture("RECEIPT", "#8a8a8a"))], status="failed",
           error="The AI couldn't read this document.", extraction=None, created="2026-12-12")
    sample("Old rental contract", [("", pdf, picture("CONTRACT", "#4a5a6a", "PDF", (850, 1100)))], docType="contract",
           subject="Alex Doe", state="archived", created="2026-11-02")


class Server(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, body=b"", content_type="application/json", **headers):
        self.send_response(status)
        for name, value in {"Content-Type": content_type, "Content-Length": len(body), **headers}.items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self):
        url = urlparse(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with lock:
            if url.path.startswith("/demo-files"):
                return self.upload(body) if self.command == "POST" else self.download(url)
            self.api(url, body)

    do_GET = do_POST = do_PATCH = do_DELETE = handle_any

    def api(self, url, body):
        asyncio.set_event_loop(asyncio.new_event_loop())
        result = app.handler({
            "version": "2.0", "routeKey": "x", "rawPath": url.path, "rawQueryString": url.query,
            "headers": {"content-type": "application/json", "host": "demo"},
            "requestContext": {
                "http": {"method": self.command, "path": url.path, "sourceIp": "127.0.0.1"},
                "authorizer": {"jwt": {"claims": {"sub": "demo"}, "scopes": []}}, "stage": "$default",
            },
            "body": body.decode() or None, "isBase64Encoded": False,
        }, None)
        self.reply(result["statusCode"], (result.get("body") or "").replace(FILES, "/demo-files/").encode())

    def upload(self, body):
        head = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
        parts = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
                 for p in BytesParser(policy=HTTP).parsebytes(head + body).iter_parts()}
        key = parts["key"].decode()
        s3.put_object(Bucket=BUCKET, Key=key, Body=parts["file"])
        later({"Records": [{"s3": {"object": {"key": key, "size": len(parts["file"])}}}]})
        self.reply(204)

    def download(self, url):
        query = parse_qs(url.query)
        stored = s3.get_object(Bucket=BUCKET, Key=unquote(url.path.removeprefix("/demo-files/")))
        self.reply(200, stored["Body"].read(), query["response-content-type"][0],
                   Content_Disposition=query["response-content-disposition"][0])


samples()
server = ThreadingHTTPServer(("127.0.0.1", 5174), Server)
threading.Thread(target=server.serve_forever, daemon=True).start()
parent = os.getppid()
while os.getppid() == parent:  # stop with the demo
    time.sleep(1)
