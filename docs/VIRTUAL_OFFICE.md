# Virtual Office

An isometric 3D office at `/office` where the app's AI agents sit at their desks and the app's modules are rooms.
Layout, art and name are our own; every shape is built in code with three.js (no third-party models), except
Mira, who uses `apps/web/public/models/nova.glb`.

## Switching it on

The page and its menu entry appear only when the web app is built or started with `NEXT_PUBLIC_OFFICE_ENABLED=1`
(in `apps/web/.env.local` for development). No API change is needed: the office reads existing endpoints.

## Phase 1 (this version)

| Room | Opens | Who is there |
| --- | --- | --- |
| Creative Studio | `/jobs` | planner, content, image, document, video, qa |
| Sales & Finance | `/qtc` | sales intake, quotation, finance, collection |
| Café Counter | `/cafe` | (only when `NEXT_PUBLIC_CAFE_ENABLED=1`) |
| AI Team Desks | `/team` | members of the AI teams (up to 9 desks) |
| Mira's Lounge | `/assistant` | Mira |
| Meeting Room | `/team` | attendees of the running AI team meeting |

Statuses come from real data only (`apps/web/src/lib/office.ts`):

- **Creative agents**, from `GET /v1/jobs` (live and waiting jobs) and `GET /v1/jobs/{id}/tasks` (up to 8 live jobs),
  every 8 s: *working* when one of the agent's tasks is queued or running (the planner also while a job is planned),
  *reviewing* for QA while it checks or while a job waits for a person's approval, *no worker* when
  `offline_queues` from `GET /v1/dashboard/summary` lists the agent's queue, otherwise *idle*.
- **Sales & Finance agents** run only when asked and keep no run records, so they show *ready* with the real count of
  items waiting in their area from `GET /v1/qtc/dashboard` (open quotations, quotations awaiting approval, unpaid
  invoices, overdue invoices). Without access to those figures, no number is shown.
- **AI team members**, from `GET /v1/ai-team/teams` and `GET /v1/ai-team/meetings`: when a meeting is queued or running,
  its attendees glide to the meeting table, the latest speaker is highlighted and the side panel shows the live
  transcript (followed with `after_seq` polling, as on the meeting page).

Clicking an agent opens a panel with its role, status, current jobs and links (give work, open the module, ask Mira).
Clicking a room opens its module. A text list of rooms and agents is always shown beside the scene, so the page also
works without WebGL and with a screen reader.

### Phones and performance

- Pixel ratio capped at 1.5, no real-time shadows, simple shapes only (roughly 150 meshes), drawing pauses with the tab.
- Mira's model is 8 MB, so it loads only on wide screens with a mouse and never with data saving on; phones get a
  simple figure.
- On narrow screens the side panel stacks below the scene.

## Later phases

1. **Own character models per agent**: licensed or original GLB files (aim for 1–2 MB each, ideally rigged), selected
   per agent and per AI team member. A smaller, compressed Nova (Draco/meshopt) for phones.
2. **Real-time updates** over WebSocket or server-sent events instead of polling.
3. **Presence of real staff**: who is online, where they are in the office, simple avatars; needs a presence service.
4. **Walking avatars**: rigged models with walk cycles and path finding between rooms (Nova has no skeleton today).
5. **Decoration editing**: move furniture, choose themes and room layouts, saved per organization.
6. **More rooms** as modules arrive (POS, members, reports), and per-room activity such as the café's live sessions.
7. **Voice in the office**: talk to Mira from the office and watch her hand work to the agents at their desks.
