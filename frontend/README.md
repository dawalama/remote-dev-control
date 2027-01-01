# RDC dashboard

The desktop, mobile and kiosk layouts share a React and TypeScript frontend. For setup and sign-in, see [Quick setup](../SETUP.md). For controls and workflows, see the [human guide](../docs/human-guide.md).

## Run locally

Start the RDC backend on port 8420. From `frontend/`, run the following with pnpm and Node.js 22. Use Node.js 22.18 or newer for direct TypeScript imports in the test suite.

```bash
pnpm install --frozen-lockfile
pnpm run dev
```

Open the local URL printed by Vite. The development proxy targets `http://localhost:8420`. A source install served by RDC uses the built dashboard. Run `pnpm run build` after changing the UI or its version in `package.json`.

## Check a change

```bash
node --test tests/*.test.mjs
pnpm run lint
pnpm run build
```

## Where behavior lives

| Area | Start here |
|---|---|
| Workstream filtering across layouts | [Shared filter](src/features/channels/use-workstream-filter.ts) and [persisted preference](src/stores/channel-store.ts) |
| Assignment and settings | [Workstream settings](src/features/channels/channel-settings.tsx), [project settings](src/features/modals/project-settings.tsx) and [assignment helpers](src/lib/project-assignment.ts) |
| Live terminal input | [Terminal view](src/features/terminal/terminal-view.tsx), [touch keys](src/features/terminal/terminal-key-bar.tsx) and [dictation submission](src/features/terminal/submit-dictation.ts) |
| Mobile and kiosk attachments | [Context picker](src/features/mobile/contexts-card.tsx) and [terminal overlay](src/features/mobile/terminal-overlay.tsx) |
| Read-only output | [Shared reader](src/components/log-reader.tsx), [terminal history](src/features/terminal/terminal-log-view.tsx) and [Goal viewer](src/features/sessions/session-viewer.tsx) |

The reader accepts plain text. The terminal adapter requests automatic rendering and passes PTY pages through [detached xterm replay](src/features/terminal/replay-terminal-log.ts) when needed. The Goal adapter requests recorded activity. See the [output API](../docs/ai-agent-guide.md#read-output-without-sending-input).

When testing the reader, check a narrow portrait screen, landscape, kiosk Split and desktop. Scroll up, load an older page, search across pages and close search. The same passage should stay in view. Verify that **Go to bottom** gets the latest snapshot and that Goal refreshes leave readers in place when they scroll up.

## Refresh documentation screenshots

Run these commands from the repository root with Playwright 1.48 or newer and its Chromium browser installed.

```bash
pnpm --dir frontend run build
.venv/bin/python scripts/capture_docs.py
```

To use an installed copy of Chrome, set `RDC_SCREENSHOT_CHANNEL=chrome`. The script opens the production build with sample HTTP and WebSocket responses. It checks the displayed version and writes desktop, mobile and kiosk captures to `docs/assets/`. It requires no running RDC server.

Review the images, update the version label and screenshot query strings in `docs/index.html`, and check both galleries before pushing. GitHub Pages serves the `docs/` folder on `main`.
