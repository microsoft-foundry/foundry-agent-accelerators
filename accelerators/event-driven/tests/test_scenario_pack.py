"""Scenario-pack consistency: the agent's routes, the API's queues and the knowledge corpus agree."""
import json

import pytest

import knowledge_local
import rules
import scenario


def test_agent_routes_are_known_to_the_api():
    api_routes = set(rules.QUEUES) | {"auto_resolve"}
    assert set(scenario.ROUTES) <= api_routes
    assert scenario.APPROVAL_ROUTES == rules.APPROVAL_ROUTES


def test_schema_is_strict_json_schema():
    assert scenario.SCHEMA["additionalProperties"] is False
    assert scenario.SCHEMA["properties"]["route"]["enum"] == scenario.ROUTES
    json.dumps(scenario.SCHEMA)


@pytest.mark.reference_pack("claims")
def test_record_id_pattern_matches_api_ids():
    assert scenario.RECORD_ID.fullmatch("CLM-1A2B3C")


@pytest.mark.reference_pack("claims")
def test_bundled_knowledge_is_citable():
    hits = knowledge_local.search(["SIU fraud indicators referral"])
    assert hits and all(scenario.SECTION_ID.search(h["content"]) for h in hits)
    assert scenario.SECTION_ID.search(hits[0]["content"]).group(0).startswith("CM-SIU")


@pytest.mark.reference_pack("claims")
def test_policy_queries_shape():
    ctx = {"claim": {"lob": "auto", "loss": {"peril": "glass", "description": "Rock chip on windshield"}},
           "rule_flags": {"hard_fraud_flags": ["X"]}}
    q = scenario.policy_queries(ctx)
    assert 1 <= len(q) <= 3 and "SIU" in q[1]

@pytest.mark.reference_pack("claims")
def test_follow_up_policy_and_message():
    assert scenario.FOLLOW_UP["route"] in scenario.ROUTES
    assert scenario.FOLLOW_UP["escalate_route"] in scenario.ROUTES
    assert 1 <= scenario.FOLLOW_UP["minutes"] <= 43200  # reminder tool range
    first = scenario.follow_up_message(["photos", "estimate"], 1)
    assert first.startswith("We need") and "photos of the damage and a repair estimate" in first
    assert scenario.follow_up_message(["photos"], 3).startswith("Reminder 2:")
    assert "fraud" not in first.lower() and "SIU" not in first  # CM-DOC-600.3
