from copy import deepcopy

import pytest

from sentinelops import operator_evidence
from sentinelops.contracts import validate_payload
from sentinelops.telemetry.store import ArtifactStore
from test_rca import evaluate, fixtures


def stored_rca(tmp_path, *, abstained, empty=False):
    facts, cards, available = fixtures()
    if abstained:
        available[facts[0]["id"]] = None
    result = evaluate([], [], {}) if empty else evaluate(facts, cards, available)
    assert result["abstained"] is abstained
    store = ArtifactStore(tmp_path)
    reference = store.write("manifests", result)
    candidates = {row["service"]: row for row in result["candidates"]}
    ranking = [{key: candidates[service][key] for key in ("service", "score", "evidence_refs")}
               for service in result["ranking"]]
    snapshot = {"incident_id": "INC-" + result["group_id"],
                "payload": {"root_cause_ranking": ranking, "evidence": result["evidence"] + [{
                    "type": "timeline", "source_ref": reference,
                    "fact": "Source-verified continuous RCA hypotheses; actions_allowed=false"}]},
                "context": {"source_refs": [reference]}}
    return store, snapshot, result


def test_empty_ranking_still_exposes_verified_abstention_and_missing_artifact_stays_unknown(tmp_path):
    store, snapshot, result = stored_rca(tmp_path, abstained=True, empty=True)
    assessment = operator_evidence.rca_assessment(store, snapshot)
    assert assessment == {"abstained": True, "reasons": result["abstention_reasons"], "coverage": {}}
    snapshot["payload"]["evidence"] = []
    assert operator_evidence.rca_assessment(store, snapshot) is None


@pytest.mark.parametrize("abstained", [False, True])
def test_rca_assessment_preserves_verified_abstention_with_ranked_hypotheses(tmp_path, abstained):
    store, snapshot, result = stored_rca(tmp_path, abstained=abstained)
    assessment = operator_evidence.rca_assessment(store, snapshot)
    assert assessment["abstained"] is abstained
    assert assessment["reasons"] == result["abstention_reasons"]
    assert assessment["coverage"]["payment-service"] == .8


@pytest.mark.parametrize("change", ["ranking", "incident", "fact", "unpinned", "corrupt"])
def test_rca_assessment_never_borrows_unmatched_or_unverified_evidence(tmp_path, change):
    store, snapshot, _ = stored_rca(tmp_path, abstained=True)
    if change == "ranking":
        snapshot["payload"]["root_cause_ranking"][0]["score"] = .1
    elif change == "incident":
        snapshot["incident_id"] = "INC-OTHER"
    elif change == "fact":
        snapshot["payload"]["evidence"][0] = {**snapshot["payload"]["evidence"][0], "fact": "changed"}
    elif change == "unpinned":
        snapshot["context"]["source_refs"] = []
    else:
        reference = snapshot["context"]["source_refs"][0]
        (store.root / "manifests" / reference.rsplit("/", 1)[1]).write_text("{}")
    assert operator_evidence.rca_assessment(store, snapshot) is None


def test_optional_rca_assessment_does_not_relax_the_stored_ier_contract():
    import json
    from pathlib import Path

    sample = json.loads((Path(__file__).resolve().parents[1] / "samples/incident-envelope.sample.json").read_text())
    sample["rca_assessment"] = {"abstained": True, "reasons": ["insufficient-margin"], "coverage": {}}
    validate_payload("incident-envelope.schema.json", sample)
    invalid = deepcopy(sample)
    invalid["rca_assessment"]["abstained"] = "false"
    with pytest.raises(ValueError):
        validate_payload("incident-envelope.schema.json", invalid)
    invalid = deepcopy(sample)
    invalid["payload"]["rca_assessment"] = invalid.pop("rca_assessment")
    with pytest.raises(ValueError):
        validate_payload("incident-envelope.schema.json", invalid)
    invalid = deepcopy(sample)
    invalid["rca_assessment"]["abstained"] = False
    with pytest.raises(ValueError, match="abstention reasons"):
        validate_payload("incident-envelope.schema.json", invalid)


@pytest.mark.parametrize("assessment", [None,
    {"abstained": True, "reasons": ["insufficient-margin"], "coverage": {"payment-service": .8}},
    {"abstained": False, "reasons": [], "coverage": {"payment-service": .8}}])
def test_context_endpoint_projects_assessment_for_requested_revision_without_changing_ier(tmp_path, monkeypatch, assessment):
    from fastapi.testclient import TestClient
    from sentinelops.api import create_app
    from sentinelops.api_settings import Settings
    from test_explanation_api import ReadOnlyRepository, TOKEN, HEADERS

    repo = ReadOnlyRepository()
    before = deepcopy(repo.source)
    def project(store, snapshot):
        assert snapshot["revision"] == 1 and snapshot["payload"] == before["payload"]
        return assessment
    monkeypatch.setattr("sentinelops.api.rca_assessment", project)
    with TestClient(create_app(Settings(api_token=TOKEN, incident_artifact_store=str(tmp_path)), repository=repo)) as api:
        response = api.get(f'/v1/incidents/{repo.source["incident_id"]}/context?revision=1', headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["payload"] == before["payload"] and repo.source == before
    assert body.get("rca_assessment") == assessment
    assert ("rca_coverage" in body) is (assessment is not None and not assessment["abstained"])
    assert repo.reads[0][2] == 1 and repo.reads[1][2]["max_revision"] == 1
