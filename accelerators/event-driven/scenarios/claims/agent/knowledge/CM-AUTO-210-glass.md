---
id: CM-AUTO-210
title: Auto Glass Claims (Straight-Through Processing)
owner: Auto Claims
version: 2026.2
effective: 2026-05-15
applies_to: [auto]
---

# CM-AUTO-210 Auto Glass Claims

## CM-AUTO-210.1 Eligibility for straight-through payment (auto_resolve)
A glass-only claim (windshield, side, or rear glass; chip or crack) may be paid without adjuster review
when **all** of the following hold:
- the policy is in force on the loss date and includes comprehensive coverage;
- the estimate is at or under the straight-through limit configured by Claims Operations (the limit is
  held in the claims system and is not disclosed to triage tools);
- at least one photo of the damage is on file;
- no bodily injury is reported;
- no fraud indicator from CM-SIU-400 is present, and the claimant has fewer than two claims in the
  previous 12 months.

## CM-AUTO-210.2 Exclusions from straight-through payment
- Glass damage combined with body damage (route as collision or comprehensive, not glass).
- Glass replacement on vehicles with advanced driver-assistance cameras mounted on the windshield
  requires recalibration; route to fast_track so the desk adjuster can authorize calibration.
- A third glass claim within 12 months is a frequency indicator (CM-SIU-400.3) and must not auto-resolve.

## CM-AUTO-210.3 Deductible
The comprehensive deductible applies. If the estimate does not exceed the deductible, close as
"below deductible" with a courtesy letter; no payment.
