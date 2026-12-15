"""Switch the IaC flavor azd uses: Bicep (default) or Terraform. Both deploy the same resources and outputs.

  python scripts/select_iac.py terraform
  python scripts/select_iac.py bicep

Switch before the first `azd provision` of an environment; the two flavors keep separate state.
Bicep uses two azd layers (main, then the egress policy that needs main's API hostname); Terraform orders the policy
itself in one layer. Either way the postprovision hook runs once, after the last layer.
"""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _hook(path: str) -> str:
    rel = "/".join([".."] * len(pathlib.PurePosixPath(path).parts)) + "/scripts/hooks/postprovision.py"
    return (f"      hooks:\n        postprovision:\n"
            f"          windows:\n            shell: pwsh\n            run: python {rel}\n"
            f"            continueOnError: false\n            interactive: true\n"
            f"          posix:\n            shell: sh\n            run: python3 {rel}\n"
            f"            continueOnError: false\n            interactive: true\n")


HEADER = "infra:\n  # Bicep by default. Switch to Terraform with: python scripts/select_iac.py terraform\n"
BLOCKS = {
    "bicep": HEADER
    + "  # Bicep provisions two layers: `main`, then `egress`. Azure validates the egress allow-list before it creates\n"
      "  # anything, so the policy needs the API hostname as a value that `main` has already output.\n"
      "  # Layer hooks run from the layer's path; postprovision runs once, after the last layer.\n"
      "  layers:\n"
      "    - name: main\n      provider: bicep\n      path: infra/bicep\n"
      "    - name: egress\n      provider: bicep\n      path: infra/bicep/egress\n      dependsOn: [ main ]\n"
    + _hook("infra/bicep/egress"),
    "terraform": HEADER
    + "  # Terraform orders the egress policy after the API itself, so it needs one layer.\n"
      "  # Layer hooks run from the layer's path; postprovision runs once, after the last layer.\n"
      "  layers:\n"
      "    - name: main\n      provider: terraform\n      path: infra/terraform\n"
    + _hook("infra/terraform"),
}
FLAVORS = {"bicep": "infra/bicep", "terraform": "infra/terraform"}


def select(flavor: str, path: pathlib.Path = ROOT / "azure.yaml") -> str:
    if flavor not in BLOCKS:
        raise ValueError(f"flavor must be one of {sorted(BLOCKS)}")
    text = path.read_text(encoding="utf-8")
    new, n = re.subn(r"(?ms)^infra:\n.*?(?=^\S)", lambda _: BLOCKS[flavor] + "\n", text)
    if n != 1:
        raise RuntimeError("could not find the infra: block in azure.yaml")
    path.write_text(new, encoding="utf-8")
    return new


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in FLAVORS:
        sys.exit(__doc__)
    select(sys.argv[1])
    print(f"azure.yaml now uses {sys.argv[1]} ({FLAVORS[sys.argv[1]]})")
