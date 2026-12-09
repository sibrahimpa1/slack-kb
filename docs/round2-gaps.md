# Round 2 audit: gaps against the serious-system bar (2026-12-09)

What already holds: permission-aware retrieval decided in code and tested (filter before ranking, channel
intersection, private replies, discoverable restricted pages), checked model drafts, the leak sweep, the
website chat with redaction and handover rules, one Zendesk ticket per conversation, jobs with retries,
backoff, idempotency keys and dead jobs, the hash-chained audit log with a tamper drill, adapters with mocks,
structured logs, Docker and CI with an offline demo and a browser parity test.

## Gaps found

| Area | Gap | Why it matters |
|---|---|---|
| State | The gap queue, feedback, page reviews, published answers and sharing changes live in memory in `Workspace`. The database keeps the questions only. A restart loses every open gap and every answer an owner published. | A client's service restarts on every deploy; the knowledge the team added must survive it. |
| API | No endpoint for feedback or page reviews. Owners can't list their own gaps (only admins can). Gap actions have no version check, so two owners can answer the same gap at once. | The Slack buttons and the desk need these; lost updates are silent. |
| Slack | The signed Slack handler exists (`slack_app.py`) but the HTTP service doesn't expose it, and event de-duplication is in memory. | Slack retries after a restart would answer twice. |
| Auth | Only an `X-User` header (stand-in for SSO). No API keys for scripts and integrations, no revocation. | Zendesk, a help-center sync or a BI tool needs a key, not a person's name. |
| Limits | No rate limit, including on the public website chat. | Anyone can loop the chat endpoint and run up model costs. |
| Webhooks | No signed incoming webhook from Zendesk (ticket solved) and no outgoing webhooks. | Support tools push status; clients want to hook published answers into their own systems. |
| Lists | No paging, search or filters on questions, gaps, tickets or the audit log. No exports. | Hundreds of questions a week; knowledge managers report in spreadsheets. |
| Schema | One `CREATE IF NOT EXISTS` list and a version number that never moves. | A new table on a live database needs ordered migrations. |
| Worker | Jobs run only when someone calls `POST /api/jobs/run`; `sync_every_minutes` is a setting nothing reads. | Nothing syncs or sends overnight. |
| Smart parts | The same unanswered question asked by five people becomes five gaps; nothing ranks gaps by demand. Nothing notices a page that keeps getting "not helpful". Owners get one DM per gap and no summary. | Clients pay for the assistant telling them which missing answers and bad pages cost the most. |
| Demo | The new service parts are not visible; no first-run path explains where to start. | A client clicking the demo should see the system, not only the chat. |

Workspaces per tenant are left out on purpose: a knowledge assistant serves one company, and its sources,
groups and Slack app are per company. Separate deployments are simpler and safer than mixing tenants in one index.

## Tonight's plan

1. Persist the whole workspace state (questions, feedback, gaps, reviews, published answers, sharing changes) and rebuild it on start; ordered migrations; version checks on gap actions; feedback and review endpoints.
2. API keys (hashed, revocable, per user and role), rate limits per caller and per website visitor, the signed Slack Events endpoint with de-duplication in the database, a signed Zendesk webhook, outgoing webhooks signed with HMAC and delivered as jobs.
3. Paging, search and filters on questions, gaps, tickets and the audit log; CSV exports.
4. A worker process with a schedule (source sync, weekly digest) in Docker Compose.
5. Smart: duplicate questions merged into one gap ranked by demand; page health from feedback with an alert to the owner; a weekly digest per owner.
6. Live demo: a Demand view (gaps ranked, page health, the digest), API and webhooks in Operations, and a guided first-run path.
