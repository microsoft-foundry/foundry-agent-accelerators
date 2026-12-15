"""The local console proxies with the operator's admin token, so it must refuse cross-site and rebinding requests."""

import importlib.util
import json
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import Image
from pypdf import PdfWriter
from fastapi.testclient import TestClient

SERVER = Path(__file__).resolve().parents[1] / "src" / "console" / "server.py"


@pytest.fixture(scope="module")
def console():
    mp = pytest.MonkeyPatch()
    mp.setenv("TRIAGE_API_URL", "https://api.example.invalid")
    spec = importlib.util.spec_from_file_location("console_server_under_guard_test", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    yield mod
    mp.undo()


def test_architecture_page_displays_the_documented_l1_diagram(console):
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    page = client.get("/architecture")
    assert page.status_code == 200
    assert 'src="/architecture.png"' in page.text

    image = client.get("/architecture.png")
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert image.content == (SERVER.parents[2] / "docs" / "diagrams" / "architecture-l1-logical.png").read_bytes()


SAME_ORIGIN = {"host": "127.0.0.1:8770", "x-console-request": "1", "sec-fetch-site": "same-origin",
               "origin": "http://127.0.0.1:8770"}


@pytest.mark.parametrize("method,headers,reason", [
    ("GET", {"host": "attacker.example:8770"}, "host not allowed"),
    ("POST", {**SAME_ORIGIN, "host": "rebound.attacker.example"}, "host not allowed"),
    ("POST", {k: v for k, v in SAME_ORIGIN.items() if k != "x-console-request"}, "missing console request header"),
    ("POST", {**SAME_ORIGIN, "sec-fetch-site": "cross-site"}, "cross-site request"),
    ("DELETE", {**SAME_ORIGIN, "origin": "https://attacker.example"}, "origin not allowed"),
    ("POST", {**SAME_ORIGIN, "origin": "null"}, "origin not allowed"),
])
def test_rejects_cross_site_and_rebinding(console, method, headers, reason):
    assert console.request_rejection(method, headers) == reason


@pytest.mark.parametrize("method,headers", [
    ("GET", {"host": "localhost:8770"}),
    ("GET", {"host": "[::1]:8770"}),
    ("POST", SAME_ORIGIN),
    ("POST", {"host": "localhost:8770", "x-console-request": "1"}),  # non-browser client (scripts/record_audit.py)
])
def test_allows_same_origin_console(console, method, headers):
    assert console.request_rejection(method, headers) is None


def test_blocked_admin_call_never_reaches_the_api(console, monkeypatch):
    calls = []
    monkeypatch.setattr(console, "api", lambda *a, **k: calls.append(a))
    r = TestClient(console.app, base_url="http://127.0.0.1:8770").post(
        "/api/admin/reset", headers={"origin": "https://attacker.example", "sec-fetch-site": "cross-site"})
    assert r.status_code == 403 and calls == []


@pytest.mark.parametrize("path", ["/api/claims/%2e%2e/admin/reset", "/api/https:%2f%2fattacker.example/x"])
def test_proxy_refuses_traversal_and_absolute_urls(console, monkeypatch, path):
    calls = []
    monkeypatch.setattr(console.client, "request", lambda *a, **k: calls.append(a))
    r = TestClient(console.app, base_url="http://127.0.0.1:8770").get(path)
    assert r.status_code == 400 and calls == []


def test_document_proxy_preserves_inline_and_no_store_headers(console, monkeypatch):
    upstream = httpx.Response(200, content=b"%PDF-1.7", headers={
        "content-type": "application/pdf",
        "content-disposition": 'inline; filename="DOC-1.pdf"',
        "cache-control": "private, no-store, max-age=0",
        "x-content-type-options": "nosniff",
    })
    monkeypatch.setattr(console.client, "request", lambda *args, **kwargs: upstream)
    monkeypatch.setattr(console, "token", lambda: "test-token")

    response = TestClient(console.app, base_url="http://127.0.0.1:8770").get(
        "/api/claims/CLM-1/documents/DOC-1")

    assert response.content == b"%PDF-1.7"
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == 'inline; filename="DOC-1.pdf"'
    assert response.headers["cache-control"] == "private, no-store, max-age=0"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_pdf_preview_renders_requested_page_with_bounded_dimensions(console, monkeypatch):
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=400)
    writer.add_blank_page(width=4000, height=2000)
    pdf = BytesIO()
    writer.write(pdf)
    calls = []

    def upstream(method, path):
        calls.append((method, path))
        return httpx.Response(200, content=pdf.getvalue(), headers={"content-type": "application/pdf"})

    monkeypatch.setattr(console, "api", upstream)
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    response = client.get(f"/api{console.RECORD_PATH}/CLM-1/documents/DOC-1/preview?page=2")

    assert calls == [("GET", f"{console.RECORD_PATH}/CLM-1/documents/DOC-1")]
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"
    assert response.headers["x-document-pages"] == "2"
    assert "no-store" in response.headers["cache-control"]
    with Image.open(BytesIO(response.content)) as image:
        assert image.size == (1600, 800)
    assert client.get(f"/api{console.RECORD_PATH}/CLM-1/documents/DOC-1/preview?page=3").status_code == 422


@pytest.mark.parametrize("status", [403, 404, 502])
def test_pdf_preview_preserves_upstream_failure(console, monkeypatch, status):
    monkeypatch.setattr(console, "api", lambda *args: httpx.Response(status, json={"detail": "unavailable"}))
    response = TestClient(console.app, base_url="http://127.0.0.1:8770").get(
        f"/api{console.RECORD_PATH}/CLM-1/documents/DOC-1/preview")
    assert response.status_code == status and response.json() == {"detail": "unavailable"}


@pytest.mark.parametrize("content_type,content,status", [
    ("image/png", b"image", 415),
    ("application/pdf", b"%PDF-invalid", 422),
])
def test_pdf_preview_reports_unsupported_or_corrupt_content(console, monkeypatch, content_type, content, status):
    monkeypatch.setattr(console, "api", lambda *args: httpx.Response(
        200, content=content, headers={"content-type": content_type}))
    response = TestClient(console.app, base_url="http://127.0.0.1:8770").get(
        f"/api{console.RECORD_PATH}/CLM-1/documents/DOC-1/preview")
    assert response.status_code == status and response.json()["detail"]


def test_evaluation_endpoint_returns_only_local_aggregate_summary(console, tmp_path, monkeypatch):
    results = tmp_path / "results"
    results.mkdir()
    (results / "eval-live-20261212T120000.json").write_text(
        '{"metrics":{"route_accuracy":0.9,"private_metric":"private"},"sample_counts":{"claims":10,"private":"private"},'
        '"agent_versions":["a2"],"prompt_versions":["p3"],"gate_failures":["private gate detail"],'
        '"failures":["private record"],"rows":[{"record":"private"}]}',
        encoding="utf-8")
    monkeypatch.setattr(console, "EVAL_RESULTS", results)

    response = TestClient(console.app, base_url="http://127.0.0.1:8770").get("/demo/evaluations")
    assert response.status_code == 200
    data = response.json()
    assert data["live"]["metrics"] == {"route_accuracy": 0.9}
    assert data["live"]["sample_counts"] == {"claims": 10}
    assert data["live"]["versions"] == {"prompt": ["p3"], "agent": ["a2"]}
    assert data["live"]["gate_passed"] is False
    assert data["live"]["gate_failure_count"] == 1 and data["live"]["failure_count"] == 1
    assert "private" not in response.text and data["offline"] is None


@pytest.mark.parametrize("contents,exception_type", [(b"{", "JSONDecodeError"), (b"\xff", "UnicodeDecodeError")])
def test_evaluation_endpoint_surfaces_malformed_latest_report(
    console, tmp_path, monkeypatch, caplog, contents, exception_type,
):
    results = tmp_path / "results"
    results.mkdir()
    report = results / "eval-offline-20261212T120000.json"
    report.write_bytes(contents)
    monkeypatch.setattr(console, "EVAL_RESULTS", results)

    response = TestClient(console.app, base_url="http://127.0.0.1:8770").get("/demo/evaluations")
    assert response.status_code == 200
    assert response.json()["offline"] == {
        "error": f"Could not load evaluation report {report.name}. See the console logs."
    }
    assert exception_type in caplog.text


@pytest.mark.parametrize("operation", ["read_text", "stat"])
def test_evaluation_endpoint_keeps_file_errors_in_console_logs(console, tmp_path, monkeypatch, caplog, operation):
    report = tmp_path / "eval-offline-20261212T120000.json"
    report.write_text("{}", encoding="utf-8")
    (tmp_path / "eval-live-20261212T120000.json").write_text(
        '{"metrics":{"route_accuracy":1.0}}', encoding="utf-8")
    monkeypatch.setattr(console, "EVAL_RESULTS", tmp_path)
    original = getattr(type(report), operation)

    def fail_for_report(path, *args, **kwargs):
        if path == report:
            raise PermissionError(13, "Report access denied", str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(type(report), operation, fail_for_report)
    response = TestClient(console.app, base_url="http://127.0.0.1:8770").get("/demo/evaluations")

    assert response.status_code == 200
    assert response.json()["offline"] == {
        "error": f"Could not load evaluation report {report.name}. See the console logs."
    }
    assert response.json()["live"]["metrics"] == {"route_accuracy": 1.0}
    assert "Report access denied" not in response.text
    assert "PermissionError" in caplog.text and "Report access denied" in caplog.text


def test_foundry_summary_keeps_only_safe_evaluator_counts_and_portal_links(console, tmp_path, monkeypatch):
    results = tmp_path / "results"
    results.mkdir()
    (results / "foundry-eval-20261212T120000.json").write_text(
        '{"status":"completed","items":4,"evaluators":["groundedness"],'
        '"report_url":"https://attacker.example/report","per_testing_criteria_results":['
        '{"testing_criteria":"route_allowed","passed":4,"failed":0,"private":"record content"}]}',
        encoding="utf-8")
    monkeypatch.setattr(console, "EVAL_RESULTS", results)

    response = TestClient(console.app, base_url="http://127.0.0.1:8770").get("/demo/evaluations")
    foundry = response.json()["foundry"]
    assert foundry["criteria_results"] == [{"name": "route_allowed", "passed": 4, "failed": 0}]
    assert foundry["report_url"] is None
    assert "record content" not in response.text


def test_foundry_summary_displays_separate_runs_without_record_content(console, tmp_path, monkeypatch):
    report = {
        "live_records": 3,
        "prompt_versions": ["p3"],
        "runs": {
            "judges": {
                "status": "failed", "items": 2, "report_url": "https://portal.azure.com/judges",
                "error": "private error",
            },
            "routes": {
                "status": "completed", "items": 3, "report_url": "https://ai.azure.com/routes",
                "per_testing_criteria_results": [{"name": "route_allowed", "passed": 2, "failed": 1}],
                "payload": {"items": [{"record": "private record"}]},
            },
        },
    }
    (tmp_path / "foundry-eval-20261212T120000.json").write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.setattr(console, "EVAL_RESULTS", tmp_path)

    response = TestClient(console.app, base_url="http://127.0.0.1:8770").get("/demo/evaluations")
    foundry = response.json()["foundry"]
    assert foundry["status"] == "failed"
    assert foundry["sample_counts"] == {"live_records": 3}
    assert foundry["versions"] == {"prompt": ["p3"]}
    assert foundry["criteria_results"] == [{"name": "route_allowed", "passed": 2, "failed": 1}]
    assert foundry["run_links"] == {
        "judges": "https://portal.azure.com/judges", "routes": "https://ai.azure.com/routes",
    }
    assert "private" not in response.text


def test_console_telemetry_applies_all_three_ranges(console, monkeypatch):
    queries = []
    monkeypatch.setattr(console, "appi_query", lambda query: queries.append(query) or [])
    monkeypatch.setattr(console, "AGENT_ROLE", "deployed-demo-agent")
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    for value, hours in (("all", None), ("24", 24), ("168", 168)):
        queries.clear()
        result = client.get("/demo/health", params={"hours": value})
        assert result.status_code == 200 and result.json()["hours"] == hours
        assert len(queries) == 5
        assert all(("ago(" in query) == (hours is not None) for query in queries)
        assert 'cloud_RoleName == "deployed-demo-agent" and name == "invoke_agent deployed-demo-agent"' in queries[0]


def test_console_telemetry_returns_service_labels_instead_of_deployment_names(console, monkeypatch):
    monkeypatch.setattr(console, "APPI_ID", "/providers/Microsoft.Insights/components/customer-monitor")
    monkeypatch.setattr(console, "AGENT_ROLE", "customer-agent")

    def query(kql):
        if kql.startswith("exceptions\n"):
            return [{"type": "TimeoutError", "cloud_RoleName": "customer-agent", "n": 2},
                    {"type": "RateLimitError", "cloud_RoleName": "responsesapi", "n": 1}]
        return []

    monkeypatch.setattr(console, "appi_query", query)
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    result = client.get("/demo/health")
    assert result.status_code == 200
    assert result.json()["exceptions"] == [
        {"type": "TimeoutError", "source": "Hosted agent", "n": 2},
        {"type": "RateLimitError", "source": "Model API", "n": 1},
    ]
    assert "customer-agent" not in result.text and "customer-monitor" not in result.text


def test_console_reports_missing_application_id_without_querying_azure(console, monkeypatch):
    monkeypatch.setattr(console, "APPI_APP_ID", "")
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    assert client.get("/health").status_code == 200
    result = client.get("/demo/health")
    assert result.status_code == 503 and "AZURE_APPLICATION_INSIGHTS_APP_ID" in result.json()["detail"]


def test_scenario_files_are_declared_at_intake_then_rendered_onto_the_same_doc_ids(console, monkeypatch):
    calls = []

    def upstream(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return httpx.Response(201, json={"id": "CLM-ABC123"} if path == console.RECORD_PATH else {})

    monkeypatch.setattr(console, "api", upstream)
    console.submit("s4_rear_end")
    intake = next(k["json"] for m, p, k in calls if p == console.RECORD_PATH and not k["json"]["history_only"])
    declared = {d["doc_type"]: d["doc_id"] for d in intake["evidence"]}
    assert all("file" not in d for d in intake["evidence"])
    uploads = [k for m, p, k in calls if p == f"{console.RECORD_PATH}/CLM-ABC123/documents"]
    assert {u["data"]["doc_type"]: u["data"]["doc_id"] for u in uploads} == declared
    mimes = {u["data"]["doc_type"]: u["files"]["file"][2] for u in uploads}
    assert mimes == {"damage_photos": "image/jpeg", "repair_estimate": "application/pdf", "police_report": "application/pdf"}
    police = next(u for u in uploads if u["data"]["doc_type"] == "police_report")
    assert police["data"]["pages"] == "2" and police["files"]["file"][1].startswith(b"%PDF-")


def test_sample_evidence_button_declares_and_attaches_pack_files(console, monkeypatch):
    calls = []
    monkeypatch.setattr(console, "api", lambda method, path, **kwargs: calls.append((path, kwargs)) or
                        httpx.Response(200, json={"accepted": True}))
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    assert client.post("/demo/records/x/sample-documents", headers=SAME_ORIGIN).status_code == 422
    response = client.post(f"/demo/records/{console.WIRE['record_prefix']}-ABC123/sample-documents", headers=SAME_ORIGIN)
    assert response.status_code == 200 and len(response.json()["attached"]) == 2
    (_, declare), *uploads = calls
    assert "loss_date" in declare["json"] and "loss_date_days_ago" not in declare["json"]
    assert all("file" not in d and d["doc_id"] for d in declare["json"]["documents"])
    assert [u["data"]["doc_id"] for _, u in uploads] == [d["doc_id"] for d in declare["json"]["documents"]]


def test_demo_load_rejects_mismatched_scenario_before_submitting(console, monkeypatch):
    def upstream(method, path, **kwargs):
        assert (method, path) == ("GET", "/healthz")
        return httpx.Response(200, json={"demo_load": True, "record_path": "/another-pack"})

    monkeypatch.setattr(console, "api", upstream)
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    response = client.post("/demo/load", json={"count": 1}, headers=SAME_ORIGIN)
    assert response.status_code == 409
    assert "no demo records were submitted" in response.json()["detail"]


def test_demo_batch_is_paced_tagged_and_submits_exact_requested_count(console, monkeypatch):
    records, waits = [], []
    roles = console.PACK_META["wire"]["roles"]

    def upstream(method, path, **kwargs):
        if path == "/healthz":
            return httpx.Response(200, json={"demo_load": True, "record_path": console.RECORD_PATH})
        if path == "/whoami":
            return httpx.Response(200, json={"kind": "user", "roles": list(roles.values())})
        if path == "/admin/config":
            return httpx.Response(200, json={"queues": {}})
        if path == console.RECORD_PATH:
            records.append(kwargs["json"])
            return httpx.Response(201, json={"id": f"demo-{len(records)}"})
        assert method == "POST" and (path == console.REFERENCE_PATH or path.endswith("/republish"))
        return httpx.Response(200, json={})

    monkeypatch.setattr(console, "_demo_job", {})
    monkeypatch.setattr(console, "api", upstream)
    monkeypatch.setattr(console.time, "sleep", waits.append)
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    assert client.post("/demo/load", json={"count": 101}, headers=SAME_ORIGIN).status_code == 422
    response = client.post("/demo/load", json={"count": 61, "seed": 41, "simulate_reviews": False}, headers=SAME_ORIGIN)
    assert response.status_code == 202 and response.json()["state"] == "submitting"
    job = client.get("/demo/load").json()["job"]
    assert job["state"] == "completed" and job["submitted"] == 61 and job["simulated"] == 0
    assert len(waits) >= 30 and all(delay > 0 for delay in waits)
    assert all(record["synthetic"] is True and record["demo_batch_id"] == job["id"] for record in records)
    actual = [r["scenario"] for r in records if not r["history_only"]]
    expected = [key for key, plan in console.demo_plan(console.scenarios, 61, 41) for _ in plan["claims"]]
    assert len(set(actual)) >= 8 and actual == expected


def test_simulated_runner_reviews_only_its_batch_and_leaves_ambiguous_routes(console, monkeypatch):
    submitted = {"keep": "keep_case", "change": "change_case", "qa": "qa_case", "skip": "skip_case"}
    rows = [
        {"id": key, "status": "awaiting_approval", "approvals": [key],
         "decisions": [{"event": "submitted"}]} for key in ("keep", "change", "skip")
    ] + [{"id": "qa", "status": "auto_resolved", "qa": {"status": "pending"}, "decisions": [{"event": "submitted"}]}]
    approvals = [{"id": key, "claim_id": key, "proposed_route": "a"} for key in ("keep", "change", "skip", "outside")]
    writes = {}

    def upstream(method, path, **kwargs):
        if method == "POST":
            writes[path] = kwargs["json"]
            return httpx.Response(200, json={})
        if path == console.RECORD_PATH:
            assert kwargs["params"] == {"demo_batch_id": "batch"}
            return httpx.Response(200, json=rows)
        assert path == "/approvals" and kwargs["params"] == {"status": "pending"}
        return httpx.Response(200, json=approvals)

    monkeypatch.setattr(console, "api", upstream)
    progress = []
    note = console._review_demo_batch("batch", submitted, {"keep_case": {"a"}, "change_case": {"b"},
                                                           "qa_case": {"c"}, "skip_case": {"b", "c"}},
                                     {"a", "b", "c"}, progress.append)
    assert set(writes) == {"/approvals/keep/decision", "/approvals/change/decision", f"{console.RECORD_PATH}/qa/qa"}
    assert all(body["simulated"] is True for body in writes.values())
    assert writes["/approvals/keep/decision"]["decision"] == "approve"
    assert (writes["/approvals/change/decision"]["decision"], writes["/approvals/change/decision"]["route"]) == (
        "reassign", "b")
    assert writes[f"{console.RECORD_PATH}/qa/qa"]["verdict"] == "overturn"
    assert progress.count("simulated") == 3 and "1 review was left for an operator" in note


def test_simulated_runner_injects_reviewer_corrections_at_configured_share(console, monkeypatch):
    ids = [f"r{i}" for i in range(10)] + [f"q{i}" for i in range(10)]
    submitted = {key: "keep_case" if key.startswith("r") else "auto_case" for key in ids}
    rows = [{"id": key, "status": "awaiting_approval", "approvals": [key], "decisions": [{"event": "submitted"}]}
            for key in ids if key.startswith("r")]
    rows += [{"id": key, "status": "auto_resolved", "qa": {"status": "pending"}, "decisions": [{"event": "submitted"}]}
             for key in ids if key.startswith("q")]
    approvals = [{"id": key, "claim_id": key, "proposed_route": "a"} for key in ids if key.startswith("r")]
    writes = {}

    def upstream(method, path, **kwargs):
        if method == "POST":
            writes[path] = kwargs["json"]
            return httpx.Response(200, json={})
        return httpx.Response(200, json=rows if path == console.RECORD_PATH else approvals)

    monkeypatch.setattr(console, "api", upstream)
    progress = []
    console._review_demo_batch("batch", submitted, {"keep_case": {"a"}, "auto_case": {"auto_resolve"}},
                               {"a", "b", "c"}, progress.append, correction_pct=20, seed=7)
    corrections = [body for body in writes.values()
                   if body.get("decision") == "reassign" or body.get("verdict") == "overturn"]
    assert len(writes) == 20 and progress.count("corrected") == len(corrections) == 4
    assert all(body["route"] in {"b", "c"} for body in corrections if "route" in body)
    assert all(body["note"] == "Scenario demo: simulated reviewer correction" for body in corrections)
    assert any("route" in body for body in corrections) and any("verdict" in body for body in corrections)


def test_proxy_does_not_forward_raw_upstream_errors(console, monkeypatch):
    monkeypatch.setattr(console, "token", lambda: "test-token")
    error_id = "a" * 32
    responses = iter([
        httpx.Response(500, json={"detail": "Synthetic Person 4471", "error_id": error_id}),
        httpx.Response(422, text="Synthetic Person 4471"),
    ])
    monkeypatch.setattr(console.client, "request", lambda *a, **k: next(responses))
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    r = client.get("/api/claims")
    assert r.status_code == 500 and r.json() == {"detail": "RECORD_API_REQUEST_FAILED", "error_id": error_id}
    r = client.get("/api/claims")
    assert r.status_code == 422 and r.json() == {"detail": "INVALID_REQUEST"}


def test_routine_runs_omit_upstream_error_content(console, monkeypatch):
    monkeypatch.setattr(console, "token", lambda: "test-token")
    responses = iter([
        httpx.Response(200, json={"data": [{"id": "run-1", "status": "failed", "error": "Synthetic Person 4471"}]}),
        httpx.Response(503, text="Synthetic Person 4471"),
    ])
    monkeypatch.setattr(console.httpx, "get", lambda *a, **k: next(responses))
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    assert client.get("/demo/routine-runs").json() == [{"id": "run-1", "status": "failed"}]
    r = client.get("/demo/routine-runs")
    assert r.status_code == 503 and r.json() == {"error": "ROUTINE_RUNS_REQUEST_FAILED"}


def test_native_trace_keeps_timing_but_does_not_expand_hidden_evidence(console, monkeypatch):
    trace_id, span_id, sha = "a" * 32, "b" * 16, "c" * 64
    monkeypatch.setattr(console, "APPI_ID", "/providers/Microsoft.Insights/components/customer-monitor")
    monkeypatch.setattr(console, "api", lambda *_: httpx.Response(200, json=[
        {"trace_id": trace_id, "span_id": span_id, "kind": "llm", "content_hidden": True, "sha256": sha}]))
    monkeypatch.setattr(console, "appi_query", lambda _: [
        {"operation_Id": trace_id, "id": span_id, "sha256": sha, "start_ms": 12, "duration_ms": 34,
         "name": "Synthetic Person <private@example.invalid>"}])
    client = TestClient(console.app, base_url="http://127.0.0.1:8770")
    record_id = f"{console.WIRE['record_prefix']}-ABC123"
    r = client.get(f"/demo/native-trace/{record_id}")
    assert r.status_code == 200
    assert "customer-monitor" not in r.text
    span = r.json()["spans"][f"{trace_id}:{span_id}"]
    assert span["verdict"] == "metadata_only" and span["recomputed_sha256"] is None
    assert span["native"] == {"start_ms": 12, "duration_ms": 34}
