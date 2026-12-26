#!/usr/bin/env python3
"""Uploads a folder of documents to coo's papers service, with values Claude Code read from them.

    papers.py login               sign in; run it in your own terminal
    papers.py known               the subjects and tags already in coo
    papers.py scan FOLDER         what is in the folder and its subfolders, and what is left to read
    papers.py check FOLDER        check what was read, and write a page to review it
    papers.py upload FOLDER       upload everything that passed the check

It needs only Python and macOS. Nothing it writes goes in the repository:
~/.coo/ has the settings, what was read, and a record of what was uploaded.
The sign-in is kept in the macOS Keychain.
"""

import argparse
import getpass
import hashlib
import html
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlparse

HOME = Path(os.environ.get("COO_HOME", Path.home() / ".coo"))
SETTINGS = HOME / "papers.json"
COGNITO = "https://cognito-idp.us-east-1.amazonaws.com/"
KEYCHAIN = "coo-papers-upload"
MAX_BYTES = 40 * 1024 * 1024
MAX_USER_FILES = 10_000
EXTENSIONS = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg"}
CONVERTED = {".heic", ".heif", ".webp", ".bmp"}  # sips makes these JPEG
DOC_TYPES = {
    "passport", "driver_license", "id_card", "birth_certificate", "visa", "insurance", "vehicle_registration",
    "medical", "invoice", "receipt", "contract", "bank_statement", "tax", "certificate", "letter", "other",
}
LIMITS = {"name": 200, "secondaryName": 200, "subject": 100, "description": 1000}
PROPERTIES = ("secondaryName", "docType", "subject", "description", "issueDate", "expiryDate", "tags")
ALWAYS_SENSITIVE = {"document_number", "account_number"}


class Problem(Exception):
    """Something to tell the user."""


# --- Files on this computer ---

def read_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def write_json(path: Path, value) -> None:
    """Replace the file in one step, readable only by the user."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    new = path.with_suffix(".new")
    with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        json.dump(value, file, indent=1, ensure_ascii=False)
    new.replace(path)


def work_folder(folder: Path) -> Path:
    """Where the values read from this folder are kept."""
    name = re.sub(r"\W+", "-", folder.name).strip("-") or "folder"
    work = HOME / "work" / f"{name}-{hashlib.sha256(str(folder).encode()).hexdigest()[:8]}"
    (work / "documents").mkdir(parents=True, exist_ok=True, mode=0o700)
    return work


def kind_of(path: Path) -> str | None:
    """The type by content, so a wrong or missing extension doesn't matter."""
    with path.open("rb") as file:
        start = file.read(1024)
    if b"%PDF-" in start:
        return "application/pdf"
    if start.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return "image/jpeg" if start.startswith(b"\xff\xd8\xff") else None


def find_files(folder: Path, work: Path, excluded: set[str]) -> tuple[dict, list[dict]]:
    """Every file under the folder: the ones that can be uploaded, by relative path, and the ones that can't.
    Excluded folders aren't opened, so a copy in one doesn't hide the same file elsewhere."""
    def unreadable(error: OSError):
        raise Problem(f"Can't open {error.filename}. Nothing was skipped silently; fix its permissions and run again.")

    good, bad, seen = {}, [], {}
    for parent, folders, names in os.walk(folder, onerror=unreadable):
        folders[:] = [n for n in folders if f"{(Path(parent) / n).relative_to(folder)}/" not in excluded]
        for name in [n for n in folders if (Path(parent) / n).is_symlink()]:
            bad.append({"path": str((Path(parent) / name).relative_to(folder)), "why": "a link to another folder"})
        folders[:] = sorted(n for n in folders if not n.startswith("."))
        for name in sorted(names):
            path = Path(parent) / name
            relative = str(path.relative_to(folder))
            if name.startswith(".") and not name.endswith(".icloud"):
                continue  # the computer's own files, such as .DS_Store
            try:
                why, source, kind = "", path, None
                if name.endswith(".icloud"):
                    why = "still in iCloud; download it in Finder first"
                elif path.stat().st_size == 0:
                    why = "empty"
                elif not (kind := kind_of(path)) and path.suffix.lower() in CONVERTED:
                    source, kind = convert(path, work), "image/jpeg"
                elif not kind:
                    why = f"{path.suffix.lower() or 'this kind of'} files can't be uploaded; save it as a PDF"
                if kind and source.stat().st_size > MAX_BYTES:
                    why = "over 40 MB"
                if not why:
                    # Of the original, so a file is known again even if its copy is made anew.
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    if digest in seen:
                        why = f"the same as {seen[digest]}"
                    seen.setdefault(digest, relative)
            except (OSError, subprocess.CalledProcessError) as error:
                why = f"can't be opened ({type(error).__name__})"
            if why:
                bad.append({"path": relative, "why": why})
            else:
                good[relative] = {
                    "source": str(source), "contentType": kind, "size": source.stat().st_size, "id": digest,
                    "sha256": digest if source == path else hashlib.sha256(source.read_bytes()).hexdigest(),
                    "fileName": (Path(name).stem + EXTENSIONS[kind])[-255:],
                }
    return good, bad


def convert(path: Path, work: Path) -> Path:
    """A JPEG copy of a picture coo doesn't take. The original isn't touched."""
    original = hashlib.sha256(path.read_bytes()).hexdigest()
    target = work / "converted" / f"{original[:24]}.jpg"
    if not target.exists():
        target.parent.mkdir(exist_ok=True, mode=0o700)
        subprocess.run(
            ["/usr/bin/sips", "-s", "format", "jpeg", str(path), "--out", str(target)], check=True, capture_output=True)
        if not target.exists():
            raise OSError("not converted")
    return target


# --- What Claude read: one JSON file for each document ---

def is_date(value) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def key_of(field: dict) -> str:
    return (field.get("key") or re.sub(r"\W+", "_", field.get("label", "")).strip("_") or "value").casefold()


def problems_in(document: dict, files: dict) -> list[str]:
    """Why the API would refuse this document, or what is suspicious about it."""
    found = []
    known = {"files", "name", "fields", *PROPERTIES}
    if extra := document.keys() - known:
        found.append(f"unknown: {', '.join(sorted(extra))}")
    parts = document.get("files") or []
    if not 1 <= len(parts) <= 10:
        found.append("needs 1 to 10 files")
    for part in parts:
        if part.get("path") not in files:
            found.append(f"file not found: {part.get('path')}")
        if len(part.get("label", "")) > 50:
            found.append("a label is over 50 characters")
    if not str(document.get("name", "")).strip():
        found.append("no name")
    for name, limit in LIMITS.items():
        if len(document.get(name) or "") > limit:
            found.append(f"{name} is over {limit} characters")
    if document.get("docType") not in DOC_TYPES:
        found.append(f"docType {document.get('docType')!r} isn't on the list")
    for name in ("issueDate", "expiryDate"):
        if document.get(name) and not is_date(document[name]):
            found.append(f"{name} isn't a real date")
    tags = document.get("tags") or []
    if len(tags) > 10 or any(not t.strip() or "," in t or len(t) > 50 for t in tags):
        found.append("up to 10 tags, each up to 50 characters and without commas")
    fields = document.get("fields") or []
    if len(fields) > 100:
        found.append("over 100 fields")
    for field in fields:
        label, value = field.get("label", ""), field.get("value", "")
        if field.keys() - {"label", "value", "type", "sensitive", "key"}:
            found.append(f"field {label!r} has something unknown")
        if not isinstance(value, str) or not value.strip() or len(value) > 500 or not label.strip() or len(label) > 100:
            found.append(f"field {label!r} needs a label and a text value of up to 500 characters")
        if field.get("type", "text") not in ("text", "date", "number"):
            found.append(f"field {label!r} has a wrong type")
        if field.get("type") == "date" and not is_date(value):
            found.append(f"field {label!r} isn't a real date")
        if "key" in field and not re.fullmatch(r"\w{1,100}", field["key"]):
            found.append(f"field {label!r} has a wrong key")
        if key_of(field) in ("issue_date", "expiry_date"):
            found.append(f"field {label!r} belongs in issueDate or expiryDate")
    # Hidden numbers must not be readable in the parts that are always shown.
    shown = " ".join(str(document.get(n) or "") for n in ("name", "secondaryName", "description", "subject"))
    for field in fields:
        value = str(field.get("value", ""))
        if (field.get("sensitive") or key_of(field) in ALWAYS_SENSITIVE) and len(value) > 3 and value in shown:
            found.append(f"the hidden value of {field.get('label')!r} is also in the name or description")
    return found


def read_plans(work: Path) -> dict:
    plans = {}
    for path in sorted((work / "documents").glob("*.json")):
        try:
            plans[path.name] = json.loads(path.read_text())
            if not isinstance(plans[path.name], dict):
                raise ValueError
        except ValueError:
            plans[path.name] = {"unreadable": True}
    return plans


class Folder:
    """A folder with what is known about its files."""

    def __init__(self, name: str, site: str):
        self.path = Path(name).expanduser().resolve()
        if not self.path.is_dir():
            raise Problem(f"{self.path} isn't a folder.")
        self.work = work_folder(self.path)
        self.ledger_path = HOME / f"uploaded-{urlparse(site).hostname}.json"
        self.ledger = read_json(self.ledger_path, {})
        self.skipped = read_json(self.work / "skip.json", {})
        # A path that ends with "/" is a whole folder.
        self.files, self.bad = find_files(self.path, self.work, {p for p in self.skipped if p.endswith("/")})
        self.plans = read_plans(self.work)
        self.done = {p for p, f in self.files.items() if self.ledger.get(f["id"], {}).get("done")}

    def paths(self, plan: dict) -> list[str]:
        return [p.get("path") for p in plan.get("files") or []]

    def waiting(self) -> dict:
        """The documents that were read and aren't uploaded."""
        return {n: p for n, p in self.plans.items() if not self.paths(p) or not set(self.paths(p)) <= self.done}

    def unread(self) -> list[str]:
        planned = {path for plan in self.plans.values() for path in self.paths(plan)}
        return [p for p in self.files if p not in self.done | planned and p not in self.skipped]


# --- The network ---

def settings() -> dict:
    found = read_json(SETTINGS, None)
    if not found:
        raise Problem(f'Create {SETTINGS} with {{"site": "https://…", "clientId": "…"}}.')
    return found


def keychain(*command: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/usr/bin/security", *command], capture_output=True, text=True)


def open_url(request: urllib.request.Request, timeout: int):
    # Python from python.org comes without certificates; use the ones of macOS.
    context = ssl.create_default_context()
    if not context.cert_store_stats()["x509_ca"]:
        context.load_verify_locations("/etc/ssl/cert.pem")
    return urllib.request.urlopen(request, timeout=timeout, context=context)


def cognito(action: str, body: dict) -> dict:
    request = urllib.request.Request(
        COGNITO, json.dumps(body).encode(),
        {"Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": f"AWSCognitoIdentityProviderService.{action}"})
    try:
        with open_url(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise Problem(f"Sign-in was refused: {json.load(error).get('message', error.code)}") from None


def login() -> None:
    if not sys.stdin.isatty():
        raise Problem("Run this in your own terminal, so that nobody else sees your password.")
    client = settings()["clientId"]
    email = input("Email: ").strip()
    first = cognito("InitiateAuth", {
        "ClientId": client, "AuthFlow": "USER_PASSWORD_AUTH",
        "AuthParameters": {"USERNAME": email, "PASSWORD": getpass.getpass("Password: ")},
    })
    if first.get("ChallengeName") != "SOFTWARE_TOKEN_MFA":
        raise Problem("Sign in on the site once first, to set your password and authenticator app.")
    tokens = cognito("RespondToAuthChallenge", {
        "ClientId": client, "ChallengeName": "SOFTWARE_TOKEN_MFA", "Session": first["Session"],
        "ChallengeResponses": {"USERNAME": email, "SOFTWARE_TOKEN_MFA_CODE": input("6-digit code: ").strip()},
    })["AuthenticationResult"]
    # Through its input rather than its arguments, which other programs can see.
    subprocess.run(
        ["/usr/bin/security", "-i"], text=True, check=True, capture_output=True,
        input=f'add-generic-password -U -s {KEYCHAIN} -a refresh-token -w "{tokens["RefreshToken"]}"\n')
    if keychain("find-generic-password", "-s", KEYCHAIN, "-w").stdout.strip() != tokens["RefreshToken"]:
        raise Problem("The Keychain didn't keep the sign-in.")
    print("Signed in for 30 days.")


class Api:
    def __init__(self, site: str):
        self.site, self.token, self.renew_at = site, "", 0.0
        self.local = urlparse(site).hostname in ("localhost", "127.0.0.1")
        if not self.local and not site.startswith("https://"):
            raise Problem("The site's address must start with https://.")

    def _token(self) -> str:
        if self.local:
            return "demo"
        if time.time() > self.renew_at:
            saved = keychain("find-generic-password", "-s", KEYCHAIN, "-w").stdout.strip()
            if not saved:
                raise Problem("Not signed in. Run `papers.py login` in your own terminal.")
            self.token = cognito("InitiateAuth", {
                "ClientId": settings()["clientId"], "AuthFlow": "REFRESH_TOKEN_AUTH",
                "AuthParameters": {"REFRESH_TOKEN": saved},
            })["AuthenticationResult"]["AccessToken"]
            self.renew_at = time.time() + 50 * 60
        return self.token

    def __call__(self, method: str, path: str, body=None):
        # Creating isn't repeated after an unclear failure: it could make two.
        tries = 1 if method == "POST" else 4
        for attempt in range(1, 6):
            request = urllib.request.Request(
                f"{self.site}/api/papers{path}", None if body is None else json.dumps(body).encode(),
                {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}, method=method)
            try:
                with open_url(request, timeout=60) as response:
                    text = response.read()
                    return json.loads(text) if text else None
            except urllib.error.HTTPError as error:
                answer = error.read()
                if error.code == 429 and attempt < 5 or error.code >= 500 and attempt < tries:
                    time.sleep(2 ** attempt)
                    continue
                try:
                    message = json.loads(answer)["error"]["message"]
                except (ValueError, KeyError, TypeError):
                    message = f"The server answered {error.code}."
                raise Problem(message) from None
            except OSError as error:
                if attempt >= tries:
                    raise Problem(f"Can't reach {self.site} ({type(error).__name__}).") from None
                time.sleep(2 ** attempt)

    def send_file(self, upload: dict, content: bytes, kind: str) -> None:
        url = urljoin(self.site, upload["url"])
        host = urlparse(url).hostname or ""
        if not self.local and not (url.startswith("https://") and host.endswith(".amazonaws.com")):
            raise Problem("The upload link doesn't lead to S3.")
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in upload["fields"].items()]
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="file"\r\n'
                     f"Content-Type: {kind}\r\n\r\n".encode())
        request = urllib.request.Request(
            url, b"".join([*parts, content, f"\r\n--{boundary}--\r\n".encode()]),
            {"Content-Type": f"multipart/form-data; boundary={boundary}"}, method="POST")
        try:
            open_url(request, timeout=300).close()
        except OSError as error:
            raise Problem(f"A file didn't upload ({getattr(error, 'code', type(error).__name__)}).") from None


# --- Commands ---

def known(api: Api) -> None:
    choices = api("GET", "/documents")["filters"]
    print(json.dumps({"subjects": choices["subjects"], "tags": choices["tags"]}, ensure_ascii=False, indent=1))


def scan(folder: Folder, api: Api, count: int) -> None:
    stored = {(f["originalFileName"], f["size"]): d["name"]
              for d in api("GET", "/documents")["documents"] for f in d["files"]}
    unread = folder.unread()
    print(json.dumps({
        "writeTo": str(folder.work / "documents"),
        "totals": {"canBeUploaded": len(folder.files), "uploaded": len(folder.done), "readAndWaiting": len(folder.waiting()),
                   "setAside": len(folder.skipped), "leftToRead": len(unread), "cantBeUploaded": len(folder.bad)},
        "cantBeUploaded": folder.bad,
        "setAside": folder.skipped,
        "readNext": [
            {"path": p, "open": folder.files[p]["source"], "type": folder.files[p]["contentType"]}
            | ({"maybeAlreadyInCooAs": twin} if (twin := stored.get((folder.files[p]["fileName"], folder.files[p]["size"]))) else {})
            for p in unread[:count]
        ],
    }, ensure_ascii=False, indent=1))


def find_problems(folder: Folder) -> dict[str, list[str]]:
    waiting, users = folder.waiting(), {}
    for name, plan in folder.plans.items():
        for path in folder.paths(plan):
            users.setdefault(path, []).append(name)
    problems = {}
    for name, plan in waiting.items():
        if "unreadable" in plan:
            problems[name] = ["not valid JSON"]
            continue
        found = problems_in(plan, folder.files)
        found += [f"{p} is used more than once" for p in set(folder.paths(plan)) if len(users[p]) > 1]
        found += [f"{p} was already uploaded" for p in folder.paths(plan) if p in folder.done]
        problems[name] = found
    return problems


def masked(field: dict) -> str:
    value = str(field.get("value", ""))
    if field.get("sensitive") or key_of(field) in ALWAYS_SENSITIVE:
        return "••••" if len(value) < 8 else f"•••• {value[-4:]}"
    return value


def check(folder: Folder) -> bool:
    waiting, problems = folder.waiting(), find_problems(folder)
    rows = []
    for name, plan in waiting.items():
        dates = " → ".join(plan.get(n) or "?" for n in ("issueDate", "expiryDate")) if plan.get("issueDate") or plan.get("expiryDate") else ""
        print(f"{name}  {plan.get('name')} | {plan.get('docType')} | {plan.get('subject') or 'no subject'} | {dates or 'no dates'}"
              f" | {len(plan.get('fields') or [])} fields | {', '.join(map(str, folder.paths(plan)))}")
        for problem in problems[name]:
            print(f"    PROBLEM: {problem}")
        rows.append(review_card(name, plan, problems[name], folder))
    page = folder.work / "review.html"
    page.write_text(REVIEW.replace("TITLE", html.escape(folder.path.name)).replace("CARDS", "".join(rows)))
    page.chmod(0o600)
    wrong = sum(map(bool, problems.values()))
    print(f"\n{len(waiting)} documents to upload, {wrong} with problems. {len(folder.unread())} files left to read, "
          f"{len(folder.skipped)} set aside, {len(folder.bad)} can't be uploaded.\nReview page: {page}")
    return not wrong


REVIEW = """<!doctype html><meta charset="utf-8"><title>TITLE</title><style>
:root{color-scheme:light dark}body{font:15px/1.5 system-ui;max-width:1000px;margin:24px auto;padding:0 16px}
section{border:1px solid #8886;border-radius:14px;padding:16px;margin:16px 0}h2{margin:0;font-size:18px}
table{border-collapse:collapse;width:100%;margin-top:8px}td{border-top:1px solid #8884;padding:4px 8px 4px 0;vertical-align:top}
td:first-child{width:30%;opacity:.7}.bad{color:#c33}small{opacity:.7}</style>
<h1>TITLE</h1><p>Compare each document with its file. Tell Claude Code what to change. Hidden values are shown in full here.</p>CARDS"""


def review_card(name: str, plan: dict, problems: list[str], folder: Folder) -> str:
    e = lambda value: html.escape(str(value or ""))
    links = ", ".join(
        f'<a href="{e(Path(folder.files[p]["source"]).as_uri())}" target="_blank">{e(p)}</a>' if p in folder.files else e(p)
        for p in folder.paths(plan))
    rows = [(n, ", ".join(plan.get(n) or []) if n == "tags" else plan.get(n)) for n in PROPERTIES]
    rows += [(f.get("label"), str(f.get("value")) + (" (hidden)" if masked(f) != f.get("value") else "")) for f in plan.get("fields") or []]
    return (f"<section><h2>{e(plan.get('name'))}</h2><small>{e(name)} · {links}</small>"
            + "".join(f'<p class="bad">{e(p)}</p>' for p in problems)
            + "<table>" + "".join(f"<tr><td>{e(a)}<td>{e(b)}" for a, b in rows if b) + "</table></section>")


def upload(folder: Folder, api: Api) -> bool:
    if any(find_problems(folder).values()):
        raise Problem("Some documents have problems. Run `check` and fix them first.")
    waiting = folder.waiting()
    # A run that was stopped halfway: remove what it started, so nothing is there twice.
    started = {r["documentId"] for r in folder.ledger.values() if not r.get("done")}
    listed = api("GET", "/documents")["documents"]
    for document in listed:
        if document["documentId"] in started:
            api("DELETE", f"/documents/{document['documentId']}")
    folder.ledger = {k: r for k, r in folder.ledger.items() if r.get("done")}
    write_json(folder.ledger_path, folder.ledger)

    there = sum(len(d["files"]) for d in listed if d["documentId"] not in started)
    new = sum(len(folder.paths(p)) for p in waiting.values())
    if there + new > MAX_USER_FILES:
        raise Problem(f"coo keeps up to {MAX_USER_FILES} files. It has {there}, and these are {new} more. Nothing was uploaded.")

    failed = 0
    for number, (name, plan) in enumerate(waiting.items(), 1):
        try:
            upload_one(plan, folder, api)
            print(f"{number}/{len(waiting)} uploaded: {plan['name']}", flush=True)
        except Problem as problem:
            failed += 1
            print(f"{number}/{len(waiting)} FAILED: {plan['name']}: {problem}", flush=True)
    print(f"\n{len(waiting) - failed} uploaded, {failed} failed.")
    return not failed


def upload_one(plan: dict, folder: Folder, api: Api) -> None:
    parts = [(folder.files[p["path"]], p.get("label", "")) for p in plan["files"]]
    contents = [Path(file["source"]).read_bytes() for file, _ in parts]
    if any(hashlib.sha256(c).hexdigest() != file["sha256"] for c, (file, _) in zip(contents, parts)):
        raise Problem("a file changed since the folder was scanned")
    fields = [f | {"sensitive": bool(f.get("sensitive")) or key_of(f) in ALWAYS_SENSITIVE} for f in plan.get("fields") or []]
    created = api("POST", "/documents", {
        "name": plan["name"].strip(), "fields": fields, "readWithAi": False,
        "files": [{"fileName": f["fileName"], "contentType": f["contentType"], "size": f["size"], "label": label} for f, label in parts],
    })
    document_id = created["document"]["documentId"]
    record(folder, parts, {"documentId": document_id, "done": False})
    try:
        for send, content, (file, _) in zip(created["uploads"], contents, parts):
            api.send_file(send, content, file["contentType"])
        api("PATCH", f"/documents/{document_id}", {n: plan[n] for n in PROPERTIES if plan.get(n)})
        for _ in range(40):
            document = api("GET", f"/documents/{document_id}")
            if document["status"] not in ("uploading", "processing"):
                break
            time.sleep(1)
        if document["status"] != "ready" or len(document["fields"]) != len(fields) or not all(f["arrived"] for f in document["files"]):
            raise Problem("it didn't arrive complete")
    except Problem as problem:
        try:
            api("DELETE", f"/documents/{document_id}")
        except Problem:
            raise Problem(f"{problem}; the next run removes what is left of it") from None
        record(folder, parts, None)
        raise
    record(folder, parts, {"documentId": document_id, "done": True})


def record(folder: Folder, parts: list, entry: dict | None) -> None:
    for file, _ in parts:
        if entry:
            folder.ledger[file["id"]] = entry
        else:
            folder.ledger.pop(file["id"], None)
    write_json(folder.ledger_path, folder.ledger)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["login", "known", "scan", "check", "upload"])
    parser.add_argument("folder", nargs="?")
    parser.add_argument("--site", help="another address, such as http://localhost:5173 for the local demo")
    parser.add_argument("--count", type=int, default=10, help="how many files `scan` lists to read next")
    args = parser.parse_args()
    try:
        if args.command == "login":
            login()
            return 0
        site = (args.site or settings()["site"]).rstrip("/")
        api = Api(site)
        if args.command == "known":
            known(api)
            return 0
        if not args.folder:
            raise Problem("Which folder?")
        folder = Folder(args.folder, site)
        if args.command == "scan":
            scan(folder, api, args.count)
            return 0
        return 0 if (check(folder) if args.command == "check" else upload(folder, api)) else 1
    except Problem as problem:
        print(problem, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
