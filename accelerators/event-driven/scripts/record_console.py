"""Record two real claims through the running operator console; never reset existing data.

    python scripts/record_console.py

Requires Playwright and Pillow, a running claims console on localhost:8770, and Auto set to
agent-driven. Creates two synthetic claims in the live API, submitted back-to-back so they are triaged in parallel.
Only those claims and their approvals are shown; inactive lanes and global metrics are hidden.
Frames follow actual UI status changes, with idle waits shortened (not a latency benchmark).

Install the recording tools with `python -m pip install playwright pillow` and
`python -m playwright install chromium`; these are not repo dependencies.
"""

from __future__ import annotations

import argparse
import io
import json
import pathlib
import re
import time

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "media" / "console-demo.gif"
W, H = 1600, 860
LANES = {
    "new": "Arriving",
    "dispatched": "Arriving",
    "triaging": "Agent triaging",
    "auto_resolved": "Auto-resolved",
    "awaiting_approval": "Awaiting human",
}
FOCUS_CSS = """
header>a, #ksBtn, #release, #workers,
.layout>.col:first-child .row, .layout>.col:first-child h2:not(:first-child),
#metrics, .scn:nth-child(n+3), .tabs button:not([data-t=appr]) { display:none!important }
.layout { grid-template-columns:265px minmax(0,1fr) 340px; height:calc(100vh - 130px) }
.board { grid-template-columns:repeat(4,minmax(0,1fr)) }
.lane:nth-child(4), .lane:nth-child(6) { display:none }
#recording-caption { height:64px; padding:10px 20px; background:#0b0f19;
  border-bottom:2px solid #5b8cff; color:#e6ebf5; font-size:19px; font-weight:600 }
#recording-caption small { display:block; font-size:12px; color:#93a0bb; font-weight:400 }
#recording-cursor { position:fixed; width:24px; height:24px; border:3px solid #fff;
  border-radius:50%; background:#5b8cff88; pointer-events:none; z-index:100 }
#recording-cursor.click { background:#ffb020; box-shadow:0 0 0 10px #ffb02066 }
.scn.recording-clicked { outline:2px solid #ffb020; outline-offset:-1px }
"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8770", help="running claims console")
    ap.add_argument("--out", type=pathlib.Path, default=OUT)
    ap.add_argument("--timeout", type=int, default=240, help="maximum seconds per claim")
    args = ap.parse_args()
    frames, durations = [], []
    selected: set[str] = set()
    evidence = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": W, "height": H})

            def focus_records(route):
                response = route.fetch()
                if not response.ok:
                    route.fulfill(response=response)
                    return
                rows = response.json()
                field = "id" if route.request.url.endswith("/claims") else "claim_id"
                route.fulfill(response=response, json=[row for row in rows if row.get(field) in selected])

            def submit(route):
                response = route.fetch()
                if response.ok:
                    selected.update(response.json()["records"])
                route.fulfill(response=response)

            page.route(re.compile(r".*/api/(claims|approvals|tickets)$"), focus_records)
            page.route("**/demo/scenario/*", submit)
            page.add_init_script("""const originalInterval = window.setInterval;
                window.setInterval = (callback, delay, ...args) =>
                  originalInterval(callback, delay === 2500 ? 800 : delay, ...args);""")
            page.goto(args.url, wait_until="domcontentloaded")
            page.wait_for_selector('.scn[data-k="s1_glass_clean"]', timeout=60000)
            page.wait_for_function("state.cfg.modes !== undefined", timeout=60000)
            config = page.evaluate("state.cfg")
            if config.get("kill_switch") or config.get("modes", {}).get("auto") != "agent_driven":
                raise RuntimeError("Recording requires kill switch off and Auto set to agent-driven; config was not changed.")
            page.add_style_tag(content=FOCUS_CSS)
            page.evaluate("""() => {
                const caption = document.createElement('div');
                caption.id = 'recording-caption'; document.body.prepend(caption);
                const cursor = document.createElement('div');
                cursor.id = 'recording-cursor'; document.body.append(cursor);
            }""")

            def caption(text):
                page.locator("#recording-caption").evaluate(
                    "(el, text) => { el.textContent = text; const note = document.createElement('small');"
                    "note.textContent = 'Live synthetic claims • focused view • idle waits shortened'; el.append(note) }",
                    text,
                )

            def grab(duration=1800):
                frames.append(Image.open(io.BytesIO(page.screenshot())).convert("RGB"))
                durations.append(duration)

            caption("Two claims at once. One agent. Different guardrails.")
            grab(2500)
            scenarios = [
                ("s1_glass_clean", "Windshield glass", "auto_resolved"),
                ("s2_tow_lapsed", "Lapsed-policy tow", "awaiting_approval"),
            ]
            cursor = {"x": 0, "y": 0}
            tracked = []
            responses = {}
            page.on("response", lambda r: responses.setdefault(r.url.rsplit("/", 1)[-1], r)
                    if "/demo/scenario/" in r.url else None)

            def label(t):
                return f"{t['title']}: {LANES[t['observed'][-1]] if t['observed'] else 'submitted'}"

            def poll(frame=True):
                changed = False
                for t in tracked:
                    status = page.evaluate("(id) => state.claims.find(c => c.id === id)?.status", t["id"])
                    if status and (not t["observed"] or status != t["observed"][-1]):
                        if status not in LANES:
                            raise RuntimeError(f"{t['id']}: unexpected status {status}")
                        t["observed"].append(status)
                        changed = True
                        print(f"{t['id']}: {status}", flush=True)
                if changed and frame:
                    caption("   |   ".join(label(t) for t in tracked))
                    grab(1800)

            def place(point, clicking=False):
                page.locator("#recording-cursor").evaluate(
                    "(el,a) => {el.style.left=(a.p.x-12)+'px';el.style.top=(a.p.y-12)+'px';"
                    "el.classList.toggle('click', a.c)}", {"p": point, "c": clicking})

            # Click both cards without waiting for the first submission, so the claims run in parallel.
            for n, (key, title, _) in enumerate(scenarios, 1):
                caption(f"Click {n} of 2: {title}")
                button = page.locator(f'.scn[data-k="{key}"]')
                box = button.bounding_box()
                x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                x0, y0 = cursor["x"], cursor["y"]
                for step in range(1, 7):
                    point = {"x": round(x0 + (x - x0) * step / 6), "y": round(y0 + (y - y0) * step / 6)}
                    page.mouse.move(point["x"], point["y"])
                    place(point)
                    grab(80)
                cursor = {"x": x, "y": y}
                button.click(no_wait_after=True)
                button.evaluate("el => el.classList.add('recording-clicked')")
                place({"x": round(x), "y": round(y)}, clicking=True)
                grab(900)
                place({"x": round(x), "y": round(y)})
            deadline = time.monotonic() + 60
            while len(responses) < len(scenarios) and time.monotonic() < deadline:
                page.wait_for_timeout(100)
            for key, title, expected in scenarios:
                response = responses.get(key)
                if response is None or not response.ok:
                    raise RuntimeError(f"Scenario submission failed for {key}: {response and response.status}")
                record_id, = response.json()["records"]
                tracked.append({"id": record_id, "scenario": key, "title": title, "expected": expected,
                                "observed": []})
            page.locator("#recording-cursor").evaluate("(el) => el.style.display = 'none'")
            caption("Both events submitted; the agent triages them in parallel")
            grab(1500)

            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline:
                poll()
                if all(t["observed"] and t["observed"][-1] == t["expected"] for t in tracked):
                    break
                page.wait_for_timeout(200)
            else:
                raise TimeoutError(f"did not reach expected lanes; observed {[t['observed'] for t in tracked]}")
            for t in tracked:
                required = {"Arriving", "Agent triaging", LANES[t["expected"]]}
                if not required.issubset({LANES[s] for s in t["observed"]}):
                    raise RuntimeError(f"{t['id']}: missed a required visible lane; observed {t['observed']}")
                evidence.append({k: t[k] for k in ("id", "scenario", "observed")})
            concurrent = all("triaging" in t["observed"] for t in tracked)
            print(f"both reached triaging: {concurrent}", flush=True)
            page.wait_for_function("state.approvals.some(a => a.status === 'pending')", timeout=30000)
            caption("Low-risk glass auto-resolves. The coverage question waits for a human.")
            grab(5500)
        finally:
            page.unroute_all(behavior="wait")
            browser.close()

    palette = frames[-1].quantize(colors=192, method=Image.Quantize.MEDIANCUT)
    pal = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    out = args.out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    pal[0].save(out, save_all=True, append_images=pal[1:], duration=durations, loop=0, optimize=True)
    print(json.dumps({"out": str(out), "frames": len(pal), "size_bytes": out.stat().st_size,
                      "playback_seconds": sum(durations) / 1000, "records": evidence}, indent=2))


if __name__ == "__main__":
    main()
