---
id: CM-PROP-530
title: Homeowners Glass Breakage (Straight-Through Processing)
owner: Property Claims
version: 2026.1
effective: 2026-07-01
applies_to: [property]
---

# CM-PROP-530 Homeowners Glass Breakage

## CM-PROP-530.1 Eligibility for straight-through payment (auto_resolve)
Breakage of a window, door or skylight glass panel, with no other damage to the dwelling, may be paid
without adjuster review when the line is set to agent-driven mode and **all** of the following hold:
- the policy is in force on the loss date and includes `glass` coverage;
- the estimate is at or under the straight-through limit configured by Claims Operations (the limit is
  held in the claims system and is not disclosed to triage tools);
- at least one photo of the broken glass and a glazier quote or invoice are on file;
- no bodily injury is reported;
- no fraud indicator from CM-SIU-400 is present, and the claimant has fewer than two claims in the
  previous 12 months.

In lines set to handoff mode (CM-HIL-700.4), route an otherwise eligible glass claim to fast_track.

## CM-PROP-530.2 Exclusions from straight-through payment
- Glass broken as part of a wind, hail or storm loss (CM-PROP-520) or with frame, wall or interior damage.
- Break-in or vandalism with a police report; route to fast_track so the desk adjuster can check theft.
- Glass that let water into the home; route as water damage (CM-PROP-510).

## CM-PROP-530.3 Deductible
The glass deductible applies. If the estimate does not exceed the deductible, close as "below deductible"
with a courtesy letter; no payment.
