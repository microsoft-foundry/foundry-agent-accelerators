"""Generate the README hero ("how it works") in light and dark variants.

  python docs/diagrams/hero.py   -> docs/diagrams/hero-light.svg, hero-dark.svg

Sized so text stays readable when GitHub scales the 1200px canvas to ~850px.
Edit STEPS / FOOTER to re-target the scenario; keep each line under ~20 characters.
"""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

STEPS = [
    ("Record arrives", ["Event Grid +", "Service Bus"], ["A pointer event,", "deduplicated", "and durable."]),
    ("Routine fires", ["Foundry", "routine"], ["Dispatches the", "agent, keeps", "run history."]),
    ("Agent proposes", ["Foundry", "hosted agent"], ["Own Entra identity.", "Cites your policy.", "Suggests next step."]),
    ("API enforces", ["System-of-record", "API"], ["Limits, kill switch,", "audit. Rejects with", "403 + reason."]),
    ("Human approves", ["Approval", "queue"], ["Only adverse or", "high-value actions.", "The rest flow on."]),
]
FOOTER = ["Traced end to end in App Insights", "Offline and live evals", "Deploy with Bicep or Terraform"]

THEMES = {
    "light": dict(card="#ffffff", stroke="#d0d7de", text="#1f2328", muted="#59636e", arrow="#8c959f",
                  band="#f6f8fa", hl="#eef4ff",
                  accents=["#c2410c", "#7c3aed", "#1d4ed8", "#b91c1c", "#15803d"]),
    "dark": dict(card="#161b22", stroke="#30363d", text="#e6edf3", muted="#9da7b3", arrow="#6e7681",
                 band="#161b22", hl="#0f2140",
                 accents=["#fb923c", "#a78bfa", "#60a5fa", "#f87171", "#4ade80"]),
}

W, M, GAP, CW, CY, CH = 1200, 20, 46, 196, 20, 300
FONT = "Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif"


def text(x, y, s, size, fill, weight=400, anchor="start"):
    return (f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}">{escape(s)}</text>')


def render(t: dict) -> str:
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} 420" width="{W}" height="420" '
           f'font-family="{FONT}" role="img" aria-label="How the triage agent works in five steps">',
           f'<defs><marker id="a" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" '
           f'orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{t["arrow"]}"/></marker></defs>']
    for i, (title, svc, desc) in enumerate(STEPS):
        x, acc = M + i * (CW + GAP), t["accents"][i]
        core = i in (2, 3)  # the agent proposes, the API decides: the heart of the pattern
        out.append(f'<rect x="{x}" y="{CY}" width="{CW}" height="{CH}" rx="14" fill="{t["hl"] if core else t["card"]}" '
                   f'stroke="{acc}" stroke-width="2"/>')
        out.append(f'<path d="M{x},{CY + 9} V{CY + 14} A14,14 0 0 1 {x + 14},{CY} H{x + CW - 14} A14,14 0 0 1 {x + CW},{CY + 14} V{CY + 9} z" fill="{acc}"/>')
        out.append(f'<circle cx="{x + 34}" cy="{CY + 50}" r="20" fill="{acc}"/>')
        out.append(text(x + 34, CY + 58, str(i + 1), 22, "#ffffff", 700, "middle"))
        out.append(text(x + 18, CY + 112, title, 21, t["text"], 700))
        for j, line in enumerate(svc):
            out.append(text(x + 18, CY + 148 + j * 24, line, 19, acc, 600))
        out.append(f'<line x1="{x + 18}" y1="{CY + 192}" x2="{x + CW - 18}" y2="{CY + 192}" stroke="{t["stroke"]}"/>')
        for j, line in enumerate(desc):
            out.append(text(x + 18, CY + 224 + j * 25, line, 18, t["muted"]))
        if i < len(STEPS) - 1:
            ax = x + CW + 6
            out.append(f'<line x1="{ax}" y1="{CY + CH / 2}" x2="{ax + GAP - 14}" y2="{CY + CH / 2}" '
                       f'stroke="{t["arrow"]}" stroke-width="3" marker-end="url(#a)"/>')
    by = CY + CH + 24
    out.append(f'<rect x="{M}" y="{by}" width="{W - 2 * M}" height="56" rx="12" fill="{t["band"]}" stroke="{t["stroke"]}"/>')
    seg = (W - 2 * M) / len(FOOTER)
    for k, s in enumerate(FOOTER):
        cx = M + seg * k + seg / 2
        out.append(text(cx, by + 36, s, 19, t["text"], 600, "middle"))
        if k:
            out.append(f'<line x1="{M + seg * k}" y1="{by + 14}" x2="{M + seg * k}" y2="{by + 42}" stroke="{t["stroke"]}"/>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    here = Path(__file__).parent
    for name, theme in THEMES.items():
        (here / f"hero-{name}.svg").write_text(render(theme), encoding="utf-8")
        print(f"wrote hero-{name}.svg")
