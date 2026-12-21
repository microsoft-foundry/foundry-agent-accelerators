import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "perf"))

_previous_api_url = os.environ.get("TRIAGE_API_URL")
os.environ["TRIAGE_API_URL"] = "http://localhost"
import loadgen  # noqa: E402
if _previous_api_url is None:
    os.environ.pop("TRIAGE_API_URL")
else:
    os.environ["TRIAGE_API_URL"] = _previous_api_url


def test_routine_run_usage_matches_response_ids_without_zero_filling():
    rows = [
        {"_model_usage_by_response": {
            "response-1": {"tokens": 120, "model_requests": 3},
            "response-2": {"tokens": None, "model_requests": 2},
        }},
    ]
    runs = [
        {"response_id": "response-1"},
        {"response_id": "response-without-usage"},
        {"response_id": None},
    ]

    assert loadgen.routine_run_usage(runs, rows) == [
        {"tokens": 120, "model_requests": 3},
    ]
