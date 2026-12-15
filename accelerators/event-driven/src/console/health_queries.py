"""KQL for the health dashboard, shared by the local /health page and the Azure Monitor Workbook.

Everything reads the *native* Foundry tracing data in the project's Application Insights:
  - platform spans: cloud_RoleName 'agentsv2' (front door) and 'responsesapi' (model calls, with gen_ai.usage.*)
  - agent spans:    cloud_RoleName = the agent name (root 'invoke_agent <agent>', tools, LOB API calls)
All spans of one run share operation_Id, so cost and latency join per record without any custom store.
"""

import json
import os
from pathlib import Path

# Cost assumptions. Model prices: Azure OpenAI gpt-4.1-mini Global Standard, USD per token.
# Hosted-agent compute: list price not yet published ("N/A" on the pricing page), so the default uses
# Azure Container Apps consumption rates as a proxy. Override all of these for real use.
RATES = {
    "in_rate": 0.40 / 1e6,
    "cached_rate": 0.10 / 1e6,
    "out_rate": 1.60 / 1e6,
    "vcpu": 0.5,             # agent definition: cpu "0.5"
    "gib": 1.0,              # agent definition: memory "1Gi"
    "vcpu_s": 0.000024,      # USD per vCPU-second (proxy)
    "gib_s": 0.000003,       # USD per GiB-second (proxy)
    "idle_s": 0,             # set to the idle timeout (e.g. 900) if idle sandbox time is billed
}



def active_agent_name() -> str:
    """Agent name of the active scenario pack (scenarios/ACTIVE -> pack.json); the invoke_agent span uses it."""
    root = Path(__file__).resolve().parents[2]
    try:
        pack = (root / "scenarios" / "ACTIVE").read_text(encoding="utf-8").strip()
        return json.loads((root / "scenarios" / pack / "pack.json").read_text(encoding="utf-8"))["agent_name"]
    except (OSError, ValueError, KeyError):
        return "triage-agent"


AGENT = os.getenv("AGENT_NAME") or active_agent_name()


def _lets(hours: float | None, r: dict) -> str:
    window = f"let window = {hours:g}h;\n" if hours is not None else ""
    return (window +
            f"let in_rate = {r['in_rate']!r}; let cached_rate = {r['cached_rate']!r}; let out_rate = {r['out_rate']!r};\n"
            f"let compute_rate_s = {r['vcpu']!r} * {r['vcpu_s']!r} + {r['gib']!r} * {r['gib_s']!r};\n"
            f"let idle_s = {r['idle_s']!r};\n")


def _after(hours: float | None) -> str:
    return f"timestamp > ago({hours:g}h) and " if hours is not None else ""


def per_record(hours: float | None = 24, rates: dict | None = None, *, agent_role: str = AGENT,
               span_agent: str = AGENT) -> str:
    """One row per agent run: record id, route, latency, tokens and cost."""
    role = json.dumps(agent_role)
    # Deployed agent names may include an environment prefix.
    span = json.dumps(f"invoke_agent {span_agent}")
    window = "timestamp > ago(window) and " if hours is not None else ""
    return _lets(hours, rates or RATES) + f"""let roots = dependencies
| where {window}cloud_RoleName == {role} and name == {span}
| project timestamp, operation_Id, record_id = tostring(customDimensions['triage.record_id']),
          event = tostring(customDimensions['triage.event']), version = tostring(customDimensions['gen_ai.agent.version']),
          route = tostring(customDimensions['triage.route']),
          outcome = tostring(customDimensions['triage.outcome']), agent_ms = duration, success;
let model = dependencies
| where {window}cloud_RoleName == 'responsesapi' and name startswith 'chat'
| summarize model_ms = sum(duration), in_tok = sum(toint(customDimensions['gen_ai.usage.input_tokens'])),
            out_tok = sum(toint(customDimensions['gen_ai.usage.output_tokens'])),
            cached_tok = sum(toint(customDimensions['gen_ai.usage.cache_read.input_tokens'])),
            model_name = take_any(tostring(customDimensions['gen_ai.response.model'])) by operation_Id;
let kb = dependencies
| where {window}cloud_RoleName == {role} and name startswith 'execute_tool'
| summarize kb_ms = sum(duration) by operation_Id;
roots
| join kind=leftouter model on operation_Id
| join kind=leftouter kb on operation_Id
| extend in_tok = coalesce(in_tok, 0), out_tok = coalesce(out_tok, 0), cached_tok = coalesce(cached_tok, 0)
| extend model_cost = (in_tok - cached_tok) * in_rate + cached_tok * cached_rate + out_tok * out_rate,
         compute_cost = (agent_ms / 1000.0 + idle_s) * compute_rate_s
| extend cost = model_cost + compute_cost
| project timestamp, record_id, event, version, route, outcome, success, operation_Id, agent_ms, model_ms, kb_ms,
          in_tok, cached_tok, out_tok, model_name, model_cost, compute_cost, cost
| order by timestamp desc"""


def front_door(hours: float | None = 24) -> str:
    """Platform-side view: every request Foundry received for the agent, including failures before our code ran."""
    return f"""requests
| where {_after(hours)}cloud_RoleName == 'agentsv2' and name == 'invoke_agent'
| summarize requests = count(), failed = countif(success == false), p50_ms = percentile(duration, 50),
            p95_ms = percentile(duration, 95)"""


def exceptions(hours: float | None = 24, *, agent_role: str = AGENT) -> str:
    role = json.dumps(agent_role)
    return f"""exceptions
| where {_after(hours)}cloud_RoleName in ({role}, 'responsesapi', 'agentsv2')
| where operation_Id != '00000000000000000000000000000000'
| where isnull(severityLevel) or severityLevel >= 3
| summarize n = count() by type, cloud_RoleName | order by n desc | take 10"""


_TOOL_LABEL = """| extend raw_tool = tostring(customDimensions['gen_ai.tool.name'])
| extend tool = case(name startswith 'execute_tool lob-api ', 'record API',
                      raw_tool in ('knowledge_search', 'knowledge_base_retrieve', 'schedule_reminder', 'delete_reminder_routine'),
                      raw_tool, 'other')"""


def failed_tools(hours: float | None = 24, *, agent_role: str = AGENT) -> str:
    role = json.dumps(agent_role)
    return f"""dependencies
| where {_after(hours)}cloud_RoleName == {role}
| where name startswith 'execute_tool' and tostring(success) == 'False'
{_TOOL_LABEL}
| summarize n = count(), last_failure = max(timestamp), max_ms = max(duration)
    by tool
| order by n desc | take 10"""


def tool_retries(hours: float | None = 24, *, agent_role: str = AGENT) -> str:
    """Count only agent tool spans that carry a retry measurement."""
    role = json.dumps(agent_role)
    return f"""dependencies
| where {_after(hours)}cloud_RoleName == {role}
| where tostring(customDimensions['gen_ai.operation.name']) == 'execute_tool'
{_TOOL_LABEL}
| extend retries = toint(customDimensions['retries'])
| where isnotnull(retries)
| summarize calls = count(), retried_calls = countif(retries > 0), retry_attempts = sum(retries),
            max_retries = max(retries) by tool
| order by retry_attempts desc"""
