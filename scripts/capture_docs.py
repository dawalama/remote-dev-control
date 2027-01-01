"""Capture the built dashboard with synthetic data and no running RDC server.

Run pnpm --dir frontend run build, then python scripts/capture_docs.py
with Playwright and Chromium installed. Set RDC_SCREENSHOT_CHANNEL=chrome
to use installed Chrome. All HTTP and WebSocket requests are intercepted.
"""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

repo = Path(__file__).resolve().parents[1]
root = repo / "frontend/dist"
version = json.loads((repo / "frontend/package.json").read_text())["version"]
out = repo / "docs/assets"


def stamp(minutes):
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()


names = ["storefront", "payments", "inventory", "design-system", "order-api"]
projects = [
    dict(name=n, path="/workspace/" + n, collection_id="studio", kind="code") for n in names
]
collections = [dict(name="Atlas", id="studio", role="own", project_count=len(names))]
channels = [
    dict(
        id=n,
        name="#" + n,
        type="project",
        project_names=[proj],
        collection_id="studio",
        collection_ids=["studio"],
        created_at=stamp(160),
    )
    for n, proj in zip(["checkout", "billing", "stock-sync", "components", "orders"], names)
]
terminals = [
    dict(id=i, project=names[0], status="running", command=c, is_agent=i != "shell")
    for i, c in [("shell", "zsh"), ("codex", "codex"), ("claude", "claude")]
]
actions = [
    dict(
        id=n,
        project=names[0],
        name=n,
        port=port,
        command=cmd,
        status="running",
        kind="service",
        pid=100 + port,
    )
    for n, port, cmd in [("Web", 5173, "pnpm dev"), ("API", 8080, "pnpm dev:api")]
]
messages = [
    dict(
        id=str(i),
        channel_id="checkout",
        role="orchestrator" if i % 2 else "user",
        content=text,
        created_at=stamp(14 - i * 3),
    )
    for i, text in enumerate(
        [
            "Brief me on checkout.",
            "**Two agents are running.** Codex fixed the checkout retry bug. "
            "Claude is checking the mobile layout. Both preview services are up.",
            "What changed? How can I try it?",
            "**Ready for review.** "
            """Retries reuse the original payment request to prevent duplicate orders.

**Try it in the preview**
1. Open the cart and choose **Checkout**.
2. Simulate a timeout, then tap **Try again**.
3. Confirm that only one order appears in **Orders**.

**18 tests passed.** Build passed.""",
        ]
    )
]
goals = [
    dict(
        id=str(i),
        channel_id="checkout",
        project="storefront",
        goal=title,
        description=title,
        status=status,
        agent_provider=provider,
        agent_name=provider.title(),
        terminal_ids=[],
        collection_id="studio",
        created_at=stamp(45 + i * 12),
        updated_at=stamp(3 + i * 8),
        worktree_mode="isolated",
        output_summary=summary,
        current_step=summary,
    )
    for i, (title, status, provider, summary) in enumerate(
        [
            (
                "Prevent duplicate orders on retry",
                "verifying",
                "codex",
                "18 tests passed. Ready for review.",
            ),
            (
                "Check checkout on small screens",
                "running",
                "claude",
                "Testing the payment form at 390 px.",
            ),
            ("Add a receipt download link", "proposed", "codex", ""),
            ("Keep cart totals in sync", "completed", "codex", "Updated totals when items change."),
        ]
    )
]
state = dict(
    server_state="running",
    tasks=[],
    agents=[],
    actions=actions,
    terminals=terminals,
    collections=collections,
    terminal_channels={t["id"]: ["checkout"] for t in terminals},
    voice={},
    queue_stats={},
    phone={},
    timestamp=stamp(0),
)
shell = """\033[36mstorefront\033[0m  \033[35mfix/checkout-retry\033[0m
\033[32m❯\033[0m pnpm test checkout

 \033[46;30m RUN \033[0m  vitest  /workspace/storefront

 \033[32m✓\033[0m checkout/cart.test.ts       (6 tests)  31ms
 \033[32m✓\033[0m checkout/payment.test.ts    (8 tests)  84ms
 \033[32m✓\033[0m checkout/retry.test.ts      (4 tests)  27ms

 Test Files  \033[32m3 passed\033[0m (3)
      Tests  \033[32m18 passed\033[0m (18)
   Duration  1.24s

\033[32m❯\033[0m pnpm build

 \033[36mvite\033[0m building for production...
 \033[32m✓\033[0m 842 modules transformed.
 dist/index.html                 1.24 kB
 dist/assets/storefront.css     24.38 kB
 dist/assets/storefront.js     164.92 kB
 \033[32m✓ built in 1.82s\033[0m

\033[32m❯\033[0m git diff --stat

 src/checkout/payment.ts    | 12 \033[32m++++++++\033[31m----\033[0m
 src/checkout/retry.test.ts | 28 \033[32m++++++++++++++\033[0m
 2 files changed, 36 insertions(+), 4 deletions(-)

\033[36mstorefront\033[0m  \033[35mfix/checkout-retry\033[0m
\033[32m❯\033[0m """.replace("\n", "\r\n")


def serve(r):
    path = urlsplit(r.request.url).path
    if urlsplit(r.request.url).netloc != "localhost":
        return r.abort()
    if path == "/" or path.startswith("/assets/"):
        f = root / (path[1:] or "index.html")
        if f.is_file() and root in f.resolve().parents:
            return r.fulfill(path=f)
    data = {
        "/auth/me": dict(
            role="admin",
            name="Demo",
            permissions=[
                "projects.control",
                "sessions.control",
                "system.control",
                "terminals.control",
            ],
        ),
        "/auth/ws-ticket": {},
        "/projects": projects,
        "/collections": collections,
        "/channels": channels,
        "/channels/checkout/messages": messages,
        "/sessions": goals,
        "/terminals": terminals,
        "/processes": actions,
        "/state": state,
        "/status": state,
        "/health": {"status": "ok"},
    }
    if path == "/terminals/codex/output":
        text = """Plan
[x] Reproduce the timeout
[x] Reuse the payment request on retry
[x] Verify the checkout flow

Agent
After a timeout, retry created a second payment request. I’ll reuse the first request.

update · src/checkout/payment.ts
add · src/checkout/retry.test.ts

Shell · pnpm test checkout
Shell · Completed (exit 0)
3 files passed
18 tests passed

Shell · pnpm build
Shell · Completed (exit 0)
Built in 1.82s

Agent
Checkout reuses the original request. A regression test covers double taps."""
        return r.fulfill(json=dict(source="agent", output=text, start_byte=0))
    if path.endswith("/output"):
        return r.fulfill(json=dict(source="xterm", output=shell, rows=36, cols=86, start_byte=0))
    r.fulfill(json=data.get(path, []))


def socket(ws):
    if "/ws/state" in ws.url:
        ws.send(json.dumps(dict(type="state", data=state)))
    if "/terminals/" in ws.url:
        ws.send(shell.encode())


def main():
    out.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            channel=os.getenv("RDC_SCREENSHOT_CHANNEL"),
            headless=True,
            args=["--disable-background-networking"],
        )
        for layout, w, h in [("desktop", 1440, 900), ("mobile", 390, 844), ("kiosk", 1440, 900)]:
            p = b.new_page(
                viewport=dict(width=w, height=h),
                device_scale_factor=2 if layout == "mobile" else 1,
                has_touch=layout != "desktop",
                service_workers="block",
            )
            p.set_default_timeout(5000)
            p.route("**/*", serve)
            p.route_web_socket("**/*", socket)
            errors = []
            p.on("pageerror", lambda e: errors.append(e.name))
            storage = dict(
                rdc_token="demo",
                rdc_layout=layout,
                rdc_current_project="storefront",
                rdc_current_collection="studio",
                rdc_active_channel_id="checkout",
                rdc_kiosk_view="split",
                rdc_kiosk_split="true",
                rdc_client_name="Studio",
            )
            p.add_init_script("Object.assign(localStorage," + json.dumps(storage) + ")")
            p.goto("http://localhost/")
            p.get_by_text("shell", exact=True).first.wait_for()
            if layout == "desktop":
                p.get_by_text("v" + version, exact=True).first.wait_for()

            def shot(name):
                p.evaluate("document.fonts.ready")
                p.wait_for_timeout(500)
                if errors:
                    raise RuntimeError(errors)
                if name.endswith("-log"):
                    p.get_by_label("Terminal output").filter(has_text="Plan").wait_for()
                if name.endswith("-goals"):
                    p.get_by_text("Prevent duplicate orders on retry", exact=False).first.wait_for()
                print(name, flush=True)
                p.screenshot(path=out / ("rdc-" + name + ".png"), animations="disabled")

            shot("desktop-control" if layout == "desktop" else layout)
            if layout != "kiosk":

                def click(label):
                    p.get_by_text(label, exact=True).first.click()

                click("Goals")
                shot(layout + "-goals")
                if layout == "desktop":
                    click("Board")
                    shot("desktop-board")
                else:
                    p.get_by_role("tab", name="Project Control").click()
                click("shell")
                shot("desktop" if layout == "desktop" else "mobile-terminal")
                if layout == "mobile":
                    p.reload()
                    p.get_by_text("shell", exact=True).first.wait_for()
                click("codex")
                click("Log")
                shot(layout + "-log")
            p.close()
        b.close()


if __name__ == "__main__":
    main()
