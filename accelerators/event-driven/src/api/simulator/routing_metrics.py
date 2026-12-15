"""Business outcomes for the first triage decision on each record."""

from collections import defaultdict
from datetime import datetime


def is_synthetic(record: dict) -> bool:
    # Older console runs used the scenario key as their only provenance marker.
    return record.get("synthetic", bool(record.get("scenario")))


def _median(values: list[float]) -> float | None:
    values = sorted(values)
    if not values:
        return None
    mid = len(values) // 2
    return round(values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2, 1)


def summarize_routing(records: list[dict], approvals: list[dict], tickets: list[dict], *,
                      since: datetime | None, queue_names: set[str]) -> dict:
    approval_by_id = {a["id"]: a for a in approvals}
    feedback_routes = defaultdict(dict)
    for ticket in tickets:
        feedback = ticket.get("feedback") or {}
        final_route = feedback.get("final_route")
        if isinstance(final_route, str) and final_route in queue_names and final_route != ticket["route"]:
            feedback_routes[ticket["claim_id"]][ticket["route"]] = feedback.get("review_source", "unattributed")

    def counts():
        return dict(decisions=0, routed=0, straight_through=0, overrides=0, reroutes=0,
                    disposition={key: 0 for key in (
                        "automatic", "approved_unchanged", "human_corrected", "awaiting_human",
                        "not_routed", "other")})

    overall = counts()
    versions = defaultdict(counts)
    reviews = dict(accepted=0, corrected=0, pending=0)
    review_sources = defaultdict(int)
    by_route = defaultdict(lambda: dict(total=0, automatic=0, accepted=0, corrected=0, pending=0))
    route_seconds = dict(automatic=[], with_person=[])
    received = spot_checks = 0
    for record in records:
        if since is not None and datetime.fromisoformat(record["timings"]["submitted_at"]) < since:
            continue
        received += 1
        decisions = record["decisions"]
        first = next((d for d in decisions if d.get("event") == "submitted"), None)
        if not first or not isinstance(first.get("outcome"), str):
            continue

        outcome = first["outcome"]
        first_routed = outcome.startswith("routed:") and outcome[7:] in queue_names
        auto_resolved = outcome == "auto_resolved"
        if not (first_routed or auto_resolved or outcome in ("awaiting_approval", "route_rejected")):
            continue

        route = outcome[7:] if first_routed else None
        proposed = route or ("auto_resolve" if auto_resolved else None)
        approval = None
        approval_changed = applied_change = False
        routed = first_routed
        if outcome == "awaiting_approval":
            actions = first.get("actions")
            approval_id = next((a["id"] for a in actions
                                if isinstance(a, dict) and a.get("approval_request") in (200, 201)
                                and isinstance(a.get("id"), str)), None) if isinstance(actions, list) else None
            approval = approval_by_id.get(approval_id)
            if approval and approval["claim_id"] != record["id"]:
                approval = None
            if approval:
                proposed = approval.get("proposed_route")
                decided = approval.get("decided_route")
                approval_changed = bool(decided and decided != approval["proposed_route"]
                                        and approval.get("decision") in ("reassign", "reject"))
                routed = any(d.get("event") == "approval_decided" and d.get("approval_id") == approval_id
                             and decided and d.get("outcome") == f"routed:{decided}" for d in decisions)
                applied_change = approval_changed and routed
                route = decided
        approved_proposal = bool(
            approval and approval.get("decision") == "approve"
            and approval.get("decided_route", approval.get("proposed_route")) == approval.get("proposed_route")
        )
        qa = record.get("qa") or {}
        overturned = auto_resolved and qa.get("status") == "overturn"
        feedback_source = feedback_routes.get(record["id"], {}).get(route) if routed else None
        feedback_changed = feedback_source is not None
        overridden = approval_changed or overturned or feedback_changed
        straight_through = (auto_resolved or first_routed) and not overridden
        pending_review = (
            outcome == "awaiting_approval" and bool(approval) and approval.get("status") == "pending"
        ) or (auto_resolved and qa.get("status") == "pending")
        # A kept approval counts once the reviewer decides, even if the resumed route has not landed yet.
        disposition = (
            "human_corrected" if overridden else
            "awaiting_human" if pending_review else
            "approved_unchanged" if approved_proposal else
            "automatic" if straight_through else
            "not_routed" if outcome == "route_rejected" else
            "other"
        )

        # Review verdicts cover exactly the records that needed a person. A confirmed QA spot-check leaves an
        # automatic record automatic, so it is counted separately instead of overlapping the automatic share.
        if auto_resolved and qa.get("status") == "confirm" and disposition == "automatic" and (
                is_synthetic(record) or qa.get("review_source") == "human"):
            spot_checks += 1
        verdict = ("corrected" if overridden else "pending" if pending_review else
                   "accepted" if approved_proposal else None)
        if verdict in ("accepted", "corrected"):
            source = feedback_source or (qa if overturned else approval or {}).get(
                "review_source", "unattributed")
            review_sources[source] += 1
            if not is_synthetic(record) and source != "human":
                verdict = None
        if verdict:
            reviews[verdict] += 1
        if isinstance(proposed, str) and proposed:
            row = by_route[proposed]
            row["total"] += 1
            row["automatic"] += disposition == "automatic"
            if verdict:
                row[verdict] += 1
        timings = record.get("timings") or {}
        done_at = timings.get("routed_at") or timings.get("resolved_at")
        # Agent-only path versus approval-gated path; feedback corrections happen after the route, so they are excluded.
        timed = "automatic" if disposition == "automatic" else "with_person" if outcome == "awaiting_approval" and routed else None
        if timed and done_at:
            seconds = (datetime.fromisoformat(done_at) - datetime.fromisoformat(timings["submitted_at"])).total_seconds()
            if seconds >= 0:
                route_seconds[timed].append(seconds)

        prompt, agent = first.get("prompt_version"), first.get("agent_version")
        version = (prompt if isinstance(prompt, str) and prompt else None,
                   agent if isinstance(agent, str) and agent else None)
        for bucket in (overall, versions[version]):
            bucket["decisions"] += 1
            bucket["routed"] += routed
            bucket["straight_through"] += straight_through
            bucket["overrides"] += overridden
            bucket["reroutes"] += applied_change
            bucket["disposition"][disposition] += 1

    def rate(n, total):
        return {"count": n, "total": total, "rate": n / total if total else None}

    def summarize(bucket):
        return {
            "straight_through": rate(bucket["straight_through"], bucket["decisions"]),
            "human_override": rate(bucket["overrides"], bucket["decisions"]),
            "applied_reroute": rate(bucket["reroutes"], bucket["routed"]),
            "disposition": {
                "total": bucket["decisions"],
                "counts": bucket["disposition"],
            },
        }

    return {"received": received, "review_sources": dict(review_sources), "overall": {
        **summarize(overall),
        "reviews": reviews,
        "automatic_spot_checks_confirmed": spot_checks,
        "by_proposed_route": [{"route": route, **row} for route, row in
                              sorted(by_route.items(), key=lambda item: (-item[1]["total"], item[0]))],
        "time_to_route_s": {key: {"p50": _median(values), "n": len(values)}
                            for key, values in route_seconds.items()},
    }, "by_version": [
        {"prompt_version": prompt, "agent_version": agent, **summarize(bucket)}
        for (prompt, agent), bucket in sorted(versions.items(), key=lambda row: tuple(v or "" for v in row[0]))
    ]}
