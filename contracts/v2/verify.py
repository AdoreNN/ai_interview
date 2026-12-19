"""Check the frozen OpenAPI surface and its shared provider/consumer fixtures."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from statistics import mean

from jsonschema import Draft202012Validator

from generate import TYPES, bind_examples, client_types

ROOT = Path(__file__).parent


def read(name: str) -> dict | list:
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def contract_digest(spec: dict) -> str:
    # Freeze the wire contract independently of generated fixture examples.
    def strip_examples(node):
        if "schema" in node:
            node.pop("examples", None)
        return node

    surface = json.loads(json.dumps(spec), object_hook=strip_examples)
    return hashlib.sha256(json.dumps(surface, sort_keys=True).encode()).hexdigest()


def verify(generate: bool = False) -> tuple[dict, list, Draft202012Validator]:
    if not __debug__:
        raise RuntimeError("Run contract checks without Python optimization")
    spec = read("openapi.json")
    schemas = spec["components"]["schemas"]
    topology = spec["x-grillo-topology"]
    operations = {}
    validator = Draft202012Validator(
        {"components": {"schemas": schemas}},
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )
    assert spec["openapi"] == "3.1.0"
    for schema in schemas.values():
        Draft202012Validator.check_schema(schema)

    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            assert method in {"get", "post", "put", "patch", "delete"}, method
            operation_id = operation["operationId"]
            assert re.fullmatch(r"[a-zA-Z_]\w*", operation_id) and operation_id not in operations, (
                operation_id
            )
            assert any(code.startswith("2") for code in operation["responses"]), operation_id
            for parameter in operation.get("parameters", []):
                Draft202012Validator.check_schema(parameter["schema"])
            operations[operation_id] = operation
            params = {
                p["name"] for p in operation.get("parameters", []) if p["in"] == "path" and p["required"]
            }
            assert params == set(re.findall(r"{([^}]+)}", path)), path
            if path.startswith("/internal/"):
                assert operation["security"] == [{"ServiceBearer": []}], operation_id

    labels = set()
    routed = set()
    for edge in topology["edges"]:
        assert edge["id"] not in labels and edge["contract"].strip(), edge
        labels.add(edge["id"])
        assert edge["source"] in topology["nodes"] and edge["target"] in topology["nodes"], edge
        routed.update(edge["operations"])
    assert routed == operations.keys(), (routed - operations.keys(), operations.keys() - routed)

    for target in re.findall(r'"\$ref": "([^"]+)"', json.dumps(spec)):
        assert target.startswith("#/components/schemas/") and target.split("/")[-1] in schemas, target

    fixtures = read("fixtures.json")
    verify_fixtures(fixtures, operations, schemas, validator, spec["x-grillo-catalog"])
    bind_examples(operations, fixtures, generate)
    digest = contract_digest(spec)
    reviews = (ROOT / "reviews.md").read_text(encoding="utf-8")
    assert reviews.rstrip().splitlines()[-1].startswith(f"| `{digest}` | "), (
        f"Contract {digest} needs consumer review (see reviews.md)"
    )
    types = client_types(spec)
    if generate:
        (ROOT / "openapi.json").write_text(
            json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        TYPES.write_text(types, encoding="utf-8")
    else:
        assert TYPES.read_text(encoding="utf-8") == types, "Stale client types: run verify.py --generate"
    print(
        f"Verified {len(operations)} operations, {len(labels)} labelled edges, {len(fixtures)} contract fixtures"
    )
    return spec, fixtures, validator


def verify_fixtures(fixtures, operations, schemas, validator, catalog):
    names = set()
    values = {case["id"]: case["value"] for case in fixtures}
    requests = {case["id"]: case for case in fixtures if case.get("direction") == "request" and case["valid"]}
    for case in fixtures:
        assert case["id"] not in names, case["id"]
        names.add(case["id"])
        assert isinstance(case["valid"], bool), case["id"]
        if "schema" in case:
            assert "operation" not in case, case["id"]
            schema = schemas[case["schema"]]
        else:
            assert case["direction"] in ("request", "response"), case["id"]
            if case["direction"] == "response":
                assert isinstance(case["status"], int), case["id"]
            else:
                assert "status" not in case, case["id"]
            operation = operations[case["operation"]]
            interface = (
                operation["requestBody"]
                if case["direction"] == "request"
                else operation["responses"][str(case["status"])]
            )
            schema = interface["content"][case.get("media", "application/json")]["schema"]
        errors = list(validator.evolve(schema=schema).iter_errors(case["value"]))
        if pair := case.get("paired_request"):
            assert not errors, (case["id"], "Cross-message fixture must pass schema validation")
            assert requests[pair]["operation"] == case["operation"], case["id"]
            check = PAIR_CHECKS[case["operation"]]
            assert check(requests[pair]["value"], case["value"]) == case["valid"], case["id"]
        else:
            assert (not errors) == case["valid"], (case["id"], [error.message for error in errors])

    assert catalog == values["board-catalog"]


def stage_matches_turn(request, response):
    kind = request["input_kind"]
    if (response["evaluation"] is not None) != (kind == "answer"):
        return False
    decision = response["decision"]
    question = request["current_question"]
    next_question = response["next_question"]
    if decision == "follow_up" and (
        kind != "answer" or not request["followups_remaining"] or next_question["topic"] != question["topic"]
    ):
        return False
    if decision == "new_topic" and not request["topics_remaining"]:
        return False
    sources = {item["evidence_id"] for item in request["evidence"]}
    return next_question is None or sources.issuperset(next_question["source_ids"])


def supported_quotes(turns, evidence):
    answers = {turn["answer_message_id"]: turn["answer"] for turn in turns if turn["answer_message_id"]}
    return all(quote["quote"] in answers.get(quote["answer_message_id"], "") for quote in evidence)


def report_matches_interview(request, response):
    scores = [axis["score"] for axis in response["axes"] if axis["score"] is not None]
    overall_score = round(mean(scores), 2) if scores else None
    return (
        request["session_id"] == response["session_id"]
        and response["overall_score"] == overall_score
        and request.get("code_evidence") == response.get("code_evidence")
        and all(supported_quotes(request["turns"], axis["evidence"]) for axis in response["axes"])
    )


def execution_matches_mode(request, response):
    passed, total = response["passed"], response["total"]
    if request["mode"] == "submit":
        return (
            total is not None
            and passed <= total
            and response["stdout"] is None
            and response["stderr"] is None
        )
    if "stdin" in request:
        return passed is None and total is None
    return total is not None and passed <= total


PAIR_CHECKS = {
    "runStageTurn": stage_matches_turn,
    "buildReport": report_matches_interview,
    "buildAnalystReply": lambda request, response: supported_quotes(request["turns"], response["evidence"]),
    "executeCodingRun": execution_matches_mode,
}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--generate", action="store_true", help="Update OpenAPI examples and TypeScript types"
    )
    verify(parser.parse_args().generate)
