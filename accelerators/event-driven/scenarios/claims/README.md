# Scenario pack: insurance FNOL claims triage (reference pack)

The shipped and live-proven pack: P&C first notice of loss (auto and property). A `claims-triage` agent assesses each
new claim against the claims manual (`CM-*` sections) and proposes one of `auto_resolve`, `fast_track`,
`standard_adjuster`, `complex_large_loss` (approval), `siu_referral`, `needs_info` or `coverage_question` (approval).

- **Hard rules** (`api/rules.py`): policy in force, early-loss and frequent-claimant fraud flags, required
  documents, the auto-resolve allow-list and limit, and approval routes.
- **Optional feature:** the missing-information diary (`FOLLOW_UP` in `agent/scenario.py`), which uses Foundry reminders (preview).
- **Evidence:** live-deployed and live-evaluated. See the [evaluation guide](../../docs/evaluation.md) and
  [deployment verification](../../docs/deployment.md#verification-snapshot).
- 14 demo scenarios (`s1`–`s10` auto, `p1`–`p4` property) and 14 eval rows. `p4_window_glass` shows Property auto-resolve: set the Property LOB to agent-driven and it pays straight through (CM-PROP-530); in handoff mode it goes to Fast Track.

Activate with `python scripts/select_scenario.py claims` (the default). Pack contract: [scenarios/README.md](../README.md).
