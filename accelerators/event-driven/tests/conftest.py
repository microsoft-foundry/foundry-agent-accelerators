"""Offline test harness: no Azure, no network. Runs in well under a minute so coding agents can self-verify."""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(AUTH_DISABLED="1", WORKERS_ENABLED="0", STORE_BACKEND="memory", AZURE_TENANT_ID="00000000-0000-0000-0000-000000000001")
os.environ.pop("CONTAINER_APP_NAME", None)
for sub in ("src/api", "src/agent", "src/console", "evals"):
    sys.path.insert(0, str(ROOT / sub))


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: end-to-end scenario swap in a temp copy of the repo (deselect: -m 'not slow')")
    config.addinivalue_line("markers", "reference_pack(name): regression test that drives one pack's demo records; "
                                       "skipped while another pack is active (scenarios/ACTIVE)")


def pytest_collection_modifyitems(config, items):
    """Pack-specific regression tests only run when their pack is active. Every pack's core guarantees are still
    exercised by tests/test_scenarios.py (test_pack_contract and test_active_pack_api_contract)."""
    active = (ROOT / "scenarios" / "ACTIVE").read_text(encoding="utf-8").strip()
    for item in items:
        marker = item.get_closest_marker("reference_pack")
        if marker and marker.args[0] != active:
            item.add_marker(pytest.mark.skip(
                reason=f"{marker.args[0]}-pack regression test; active pack is {active} "
                       f"(run `python scripts/select_scenario.py {marker.args[0]}` to include it)"))
