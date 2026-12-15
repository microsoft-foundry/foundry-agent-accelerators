import httpx
import pytest

import main as agent_main


def test_reminder_rpc_retries_once_when_connection_is_not_established(monkeypatch):
    calls = []

    def rpc(*args):
        calls.append(args)
        if len(calls) == 1:
            raise httpx.ConnectError("connection refused")
        return {"ok": True}

    monkeypatch.setattr(agent_main, "_mcp_rpc", rpc)

    result = agent_main._mcp_rpc_with_retry(None, "https://toolbox", "token", "tools/call", {}, {})

    assert result == {"ok": True}
    assert len(calls) == 2


def test_reminder_rpc_does_not_retry_after_ambiguous_read_timeout(monkeypatch):
    calls = []

    def rpc(*args):
        calls.append(args)
        raise httpx.ReadTimeout("response timed out")

    monkeypatch.setattr(agent_main, "_mcp_rpc", rpc)

    with pytest.raises(httpx.ReadTimeout):
        agent_main._mcp_rpc_with_retry(None, "https://toolbox", "token", "tools/call", {}, {})

    assert len(calls) == 1
