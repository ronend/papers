"""openapi.yaml describes exactly the routes, parameters and request bodies the API accepts."""

import re

import pytest

import contract
from app import app

PREFIX = "/api/papers"
METHODS = ("get", "post", "patch", "put", "delete")
NOTES = ("title", "description", "examples", "example")


def plain(schema, root):
    """A schema with its $refs filled in and without what is only for people."""
    if isinstance(schema, list):
        return [plain(s, root) for s in schema]
    if not isinstance(schema, dict):
        return schema
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[1]
        schema = root["components"]["schemas"][name] | {k: v for k, v in schema.items() if k != "$ref"}
    result = {k: plain(v, root) for k, v in schema.items() if k not in NOTES or k == "properties"}
    if "properties" in schema:  # a property can be called "title" or "description"
        result["properties"] = {k: plain(v, root) for k, v in schema["properties"].items()}
    if "pattern" in result and result.get("default") == "":
        del result["default"]  # stands for "left out"; sending an empty one is refused
    if "required" in result:
        result["required"] = sorted(result["required"])
    return result


def operations(root, prefix=""):
    found = {}
    for path, item in root["paths"].items():
        # The names of path parameters may differ.
        short = re.sub(r"{\w+}", "{}", path.removeprefix(prefix))
        for method in METHODS:
            if method in item:
                parameters = [contract.follow(p) for p in item[method].get("parameters", [])]
                body = item[method].get("requestBody")
                found[method, short] = {
                    "query": {p["name"]: plain(p["schema"], root) for p in parameters if p["in"] == "query"},
                    "body": body and plain(body["content"]["application/json"]["schema"], root),
                    "success": {s for s in item[method]["responses"] if s.startswith("2")},
                }
    return found


REAL, WRITTEN = operations(app.openapi(), PREFIX), operations(contract.SPEC)


def test_every_route_is_described():
    assert WRITTEN.keys() == REAL.keys()


@pytest.mark.parametrize("route", REAL, ids=" ".join)
def test_requests_match(route):
    assert WRITTEN[route] == REAL[route]


def test_a_response_that_is_not_described_is_noticed():
    contract.check_response("GET", "/subjects", 200, {"subjects": []})
    for status, body in ((200, {"subjects": [], "extra": 1}), (200, {}), (418, {})):
        with pytest.raises(AssertionError):
            contract.check_response("GET", "/subjects", status, body)


def test_no_text_was_cut_at_a_comma():
    def empty(part):
        if isinstance(part, dict):
            return any(v is None or empty(v) for v in part.values())
        return isinstance(part, list) and any(map(empty, part))

    assert not empty(contract.SPEC)
