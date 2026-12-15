"""Write the egress policy reference that azure.yaml `$ref`s (.azure/egress-policy.json, gitignored).

The azd agents extension expands ${VAR} only in environment variables, not in `policies`, and Foundry needs the
policy's full ARM id. So the IaC outputs EGRESS_POLICY_ID (Bicep: the egress layer; Terraform: main.tf) and this hook
writes it to the file for whichever azd environment is active. azd reads the file before the first provision, so the
preprovision and prepackage hooks pass --allow-missing to write a placeholder; deploying with it is refused.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from _common import env, log

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / ".azure" / "egress-policy.json"
ARM_ID = re.compile(r"^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft\.CognitiveServices/"
                    r"accounts/[^/]+/raiPolicies/[^/]+$", re.IGNORECASE)
PLACEHOLDER = ("/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/not-provisioned"
               "/providers/Microsoft.CognitiveServices/accounts/not-provisioned/raiPolicies/not-provisioned")


def write(values: dict[str, str], *, allow_missing: bool = False) -> None:
    policy_id = values.get("EGRESS_POLICY_ID", "").strip()
    if allow_missing and not policy_id:
        policy_id = PLACEHOLDER
    elif not ARM_ID.match(policy_id) or policy_id == PLACEHOLDER:
        sys.exit("[hook] EGRESS_POLICY_ID is missing or not a raiPolicies ARM id; run `azd provision` first.")
    TARGET.parent.mkdir(exist_ok=True)
    TARGET.write_text(json.dumps({"type": "rai_policy", "raiPolicyName": policy_id}, indent=2) + "\n",
                      encoding="utf-8", newline="\n")
    log(f"egress policy: {policy_id.rsplit('/', 1)[-1]} ({values.get('EGRESS_MODE') or 'Enforced'})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-missing", action="store_true", help="Write a placeholder if not provisioned yet.")
    write(env(), allow_missing=parser.parse_args().allow_missing)
