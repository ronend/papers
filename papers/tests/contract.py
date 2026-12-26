"""Compares the API with openapi.yaml. Every response in the tests goes through `check_response`."""

import re
from copy import deepcopy
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

SPEC = yaml.safe_load((Path(__file__).parent.parent / "openapi.yaml").read_text())


def _closed(schema):
    """The schema, refusing properties it doesn't describe, so that a new one can't be forgotten."""
    if isinstance(schema, list):
        return [_closed(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    schema = {k: _closed(v) for k, v in schema.items()}
    if schema.get("type") == "object" and "properties" in schema:
        schema.setdefault("additionalProperties", False)
    return schema


COMPONENTS = _closed(deepcopy(SPEC["components"]))


def follow(item: dict) -> dict:
    """What a $ref points to."""
    while "$ref" in item:
        target = SPEC
        for part in item["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        item = {k: v for k, v in item.items() if k != "$ref"} | target
    return item


def operation(method: str, path: str) -> dict | None:
    for template, operations in SPEC["paths"].items():
        if re.fullmatch(re.sub(r"{\w+}", "[^/]+", template), path):
            return operations.get(method.lower())
    return None


def check_response(method: str, path: str, status: int, body) -> None:
    described = operation(method, path)
    if described is None:
        assert status in (404, 405), f"{method} {path} is not in openapi.yaml"
        return
    assert str(status) in described["responses"], f"{method} {path}: {status} is not in openapi.yaml"
    content = follow(described["responses"][str(status)]).get("content")
    if content is None:
        assert body is None
        return
    schema = content["application/json"]["schema"]
    errors = [
        f"{e.json_path}: {e.message}"
        for e in Draft202012Validator(schema | {"components": COMPONENTS}).iter_errors(body)
    ]
    assert not errors, f"{method} {path} doesn't match openapi.yaml: {errors}"
