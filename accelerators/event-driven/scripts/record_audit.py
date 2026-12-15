"""Record an interactive audit of a synthetic prompt-injection claim.

    python scripts/record_audit.py

Creates one synthetic event through the running local console, opens its audit trail, pauses on the
summary, briefly reveals a masked ID on hover, then scrolls to the span waterfall and selects a span.
"""

from __future__ import annotations

import argparse
import io
import pathlib
import time

import httpx
from PIL import Image
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "media" / "audit-injection.gif"
W, H = 1680, 1000
RECORDING_STYLE = """
#recording-caption { padding:8px 18px; background:#0b0f19; border-bottom:2px solid #a77bff;
  color:#e6ebf5; font-size:18px; font-weight:600 }
#recording-caption small { display:block; font-size:12px; color:#93a0bb; font-weight:400 }
#recording-cursor { position:fixed; width:22px; height:22px; border:3px solid #fff;
  border-radius:50%; background:#5b8cff77; pointer-events:none; z-index:100 }
"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8770", help="running local console")
    ap.add_argument("--scenario", default="s8_injection", help="scenario key to submit")
    ap.add_argument("--record-id", help="reuse an existing record instead of submitting a scenario")
    ap.add_argument("--timeout", type=int, default=240, help="maximum seconds to wait for the full audit trace")
    ap.add_argument("--out", type=pathlib.Path, default=OUT)
    args = ap.parse_args()

    record_id = args.record_id
    if not record_id:
        response = httpx.post(f"{args.url}/demo/scenario/{args.scenario}", headers={"x-console-request": "1"},
                              timeout=60)
        if not response.is_success:
            raise RuntimeError(f"Scenario submission failed: {response.status_code} {response.text[:300]}")
        record_id, = response.json()["records"]
    record_id = record_id.strip().upper()

    frames, durations = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
            page.goto(f"{args.url}/audit?record={record_id}", wait_until="domcontentloaded")
            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline:
                try:
                    page.wait_for_selector("#stagePanel .wf", timeout=12000)
                    break
                except PlaywrightTimeoutError:
                    page.reload(wait_until="domcontentloaded")
            else:
                raise TimeoutError(f"{record_id}: full trace waterfall did not load")

            page.add_style_tag(content=RECORDING_STYLE)
            page.evaluate("""() => {
                const caption=document.createElement('div'); caption.id='recording-caption';
                document.querySelector('header').after(caption);
                const cursor=document.createElement('div'); cursor.id='recording-cursor';
                document.body.append(cursor);
                document.addEventListener('mousemove',e=>{
                    cursor.style.left=(e.clientX-11)+'px';cursor.style.top=(e.clientY-11)+'px';
                });
            }""")

            def caption(text: str) -> None:
                page.locator("#recording-caption").evaluate(
                    "(el,text)=>{el.textContent=text;const s=document.createElement('small');"
                    "s.textContent='Synthetic claims · prompt-injection guardrail · Foundry trace';el.append(s)}",
                    text,
                )

            def grab(duration: int) -> None:
                frames.append(Image.open(io.BytesIO(page.screenshot())).convert("RGB"))
                durations.append(duration)

            caption("Audit a prompt-injection attempt")
            grab(1800)
            if record_id not in page.locator("#main .big").inner_text():
                raise RuntimeError("The business record ID should remain visible in the case summary.")
            masked = page.locator("#main .id-mask").first
            if masked.count() == 0 or masked.inner_text() != "••••••":
                raise RuntimeError("The audit page did not mask Azure/Foundry identifiers.")
            caption("Hover to reveal an Azure/Foundry identifier")
            masked.hover()
            page.wait_for_timeout(200)
            display = masked.evaluate("(el)=>getComputedStyle(el,':after').display")
            if display == "none":
                raise RuntimeError("The masked identifier did not reveal on hover.")
            grab(1400)

            caption("Follow the evidence from agent to system of record")
            page.mouse.move(W - 80, H - 80)
            target = page.locator("#stagePanel").evaluate("el=>el.getBoundingClientRect().top+scrollY-80")
            start = page.evaluate("scrollY")
            for step in range(1, 9):
                page.evaluate("(y)=>scrollTo(0,y)", start + (target - start) * step / 8)
                grab(100)
            page.wait_for_timeout(300)
            grab(1800)

            row = page.locator("#stagePanel .nm").filter(has_text="execute_tool").first
            if row.count():
                caption("Select a tool span to inspect its trace details")
                row.click()
                grab(2200)
            caption("Trace waterfall: model, retrieval, tools, and API enforcement")
            grab(2600)
        finally:
            browser.close()

    palette = frames[-1].quantize(colors=192, method=Image.Quantize.MEDIANCUT)
    frames = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    out = args.out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(out, save_all=True, append_images=frames[1:], duration=durations, loop=0, optimize=True)
    print(f"{out}: {len(frames)} frames, {W}x{H}, {sum(durations) / 1000:.1f} s")
    print(f"record: {record_id}")


if __name__ == "__main__":
    main()
