from __future__ import annotations

import importlib.util
import pathlib
import sys
from types import SimpleNamespace


def test_fresh_clone_creates_results_directory(monkeypatch, tmp_path):
    root = pathlib.Path(__file__).resolve().parents[1]
    server = SimpleNamespace(
        submit=lambda key: [],
        api=lambda *args: {},
        ok=lambda response: response,
    )
    monkeypatch.setitem(sys.modules, "server", server)
    spec = importlib.util.spec_from_file_location("e2e", root / "scripts" / "e2e.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["e2e.py", "--scenarios", "sample", "--tag", "test"])

    module.main()

    assert (tmp_path / "results" / "e2e-test.json").is_file()
