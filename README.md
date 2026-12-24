# Lantern: an AI knowledge assistant for staff in Slack and customers on your website

Lantern answers staff questions in Slack from the company's own Confluence, Google Drive and Notion pages, and answers customers in a website chat from the public help center, handing them to a person with a Zendesk ticket when it should. It cites the page every answer comes from and searches only what the person asking may read. In a channel it uses only what every member may read, and answers privately when it needs more. When a page exists but isn't yours, it says who owns it without revealing what's in it. When nothing is written down, it asks the right owner and turns their reply into an answer the next person gets. A model phrases the answers, and code checks every citation and number before anyone sees them.

**Live demo: https://sibrahimpa1.github.io/slack-kb/**

The demo runs a made-up 140-person company, Fernhill, with six people, three channels and pages from three sources, plus the website of its product, Fernhill Dispatch, with a help center and a support inbox. A short guide opens on the first visit and walks through it. Switch who you are on the left and ask the same question again, open **Demand** to see what people are waiting for, or open **Website chat** and ask as a customer.

![A channel where Lantern answers in public, privately, or routes the question to an owner](docs/screenshots/channel.png)

## What it does

- **Answers with the source.** Each reply links to the page and section it used, opens it beside the chat and highlights the passage.
- **Permission-aware retrieval.** Pages the asker can't read are filtered out before ranking, so they can't shape the answer. Channel answers use the intersection of what all members can read. If the asker could see more, the fuller answer goes to them privately (`chat.postEphemeral`).
- **Honest about what it can't use.** A restricted page that would answer is named with its owner, if the page is marked discoverable. Pages that are not (a draft reorg, the board pack) are never named, not even to say they exist.
- **Current policy over the archived one.** Old versions rank lower and can never be the only source. The reply says an older version exists.
- **Checked model drafts.** Claude drafts the reply from the retrieved passages. Code rejects the draft if it cites a passage the reader wasn't given, cites an archived version, or states a number that isn't in the cited text. The reader then gets the passage as written, and the rejection is logged.
- **Pages that disagree.** Code finds sentences on two current pages that give different figures for the same thing. The page owned by the person responsible for the topic wins, then the page within its review date. If only their age differs, the answer gives both values, says so and names who decides. A ruling can be undone, and lapses when the page changes. Every answer carries high, medium or low confidence with the reason.
- **Sharing drift.** When a source starts sharing a confidential page more widely, Lantern keeps the old readers and asks the owner first, showing who would gain access and which past answers would change. Access taken away applies at once. Anyone can check why they can or can't read a page; admins can trace a question for someone else.
- **From thread to page.** An unanswered question goes to the person most likely to know, by pages owned, similar questions answered and current load, and moves on if they don't reply. Replies in the Slack thread become a draft, without guesses and corrected statements. Before publishing, the draft is replayed against the waiting and past questions: it is stopped if nobody would find it, if it takes over another answer, if it contradicts a page, or if it repeats something its readers may not see. Askers get the answer in a DM, and publishing can be undone.
- **Knowledge gaps.** Unanswered questions and "not helpful" replies go to an owner. The owner writes the answer and chooses who may read it, and publishing makes it a source Lantern cites. The flow is open → assigned → answered → published, or dismissed, with role checks at each step.
- **Gaps that merge, ranked by demand.** The same question asked in other words ("Can I bring my dog to work?", "Are dogs allowed in the office?") joins the open gap instead of opening a new one and pinging the owner again. The match is a weighted word overlap, where generic words such as "policy" or "scheme" count half and cannot match on their own. Gaps are ranked by how many different people are waiting, and the asker is told they've been added. Help-center gaps and staff gaps never mix.
- **Page health from reactions.** A daily scan reads the 👍/👎/outdated reactions on answers and flags a page once enough people reacted and at least half of them say it isn't helping. Its owner gets one review task, one Slack DM a day at most, and the evidence: which answers, who reacted, to what question.
- **Monday digest.** Each owner gets one Slack DM a week with the questions waiting for them (and how many people asked), their flagged pages and their review tasks, instead of a message per question.
- **Page reviews.** Pages past their review date, and pages someone flags as outdated, become review tasks for their owner. Answers from them carry a note.
- **Admin console.** Sources and sync, a who-can-read-what matrix (admins can simulate a sharing change at the source), answer settings and the audit log. The log records every question, the pages used and how many were withheld. Storing the question wording can be switched off.
- **Slack app.** It verifies Slack request signatures (v0 HMAC, 5-minute replay window) and handles `app_mention` with threaded replies, DMs and the `/ask` slash command. Feedback buttons use Block Kit. Slack's retries are de-duplicated by event id, and bot and unknown users are ignored.

## For customers: the website chat

- **A separate index.** Customers are answered from published help-center articles only (Zendesk Guide in production). Internal pages are never in that index, so no wording of a question can reach them; a test asks the chat the exact text of every internal page.
- **Personal data out first.** Email addresses, card numbers and phone numbers are removed before a message is searched, stored, logged or sent to a model.
- **Code decides when a person takes over.** Asked for a person; refund, cancellation or complaint (marked urgent and posted to Slack); anything about their own account, which the assistant can't see; or no answer in the help center. Prompt injection is refused.
- **One ticket per conversation.** The handover becomes a Zendesk ticket with the redacted transcript, the reason, the priority and the articles that may help. The conversation id is the idempotency key, so a retry after an outage or a second handover adds to the same ticket.
- **Gaps grow the help center.** A question the help center can't answer goes to the support lead as a gap.

## The service

`lantern/service.py` runs it all as one service: SQLite storage with ordered migrations (Postgres-ready), so gaps, reviews, published answers, settings and sharing changes survive a restart; background jobs with retries, backoff and idempotency keys, roles checked on every action, an append-only audit log with a hash chain, adapters for Confluence, Google Drive, Notion, Zendesk Guide, Zendesk Support and Slack (mocks; outgoing webhooks have a real client), structured JSON logs and an HTTP API (`lantern/api.py`, FastAPI):

```
source.sync (Confluence, Drive, Notion, Zendesk Guide) -> index.rebuild
Slack question -> answer, or gap (new or merged) -> gap.notify (Slack DM to the owner, once per gap)
website chat -> answer, or handoff -> ticket.create (Zendesk) -> slack.post (urgent only)
health.scan (daily) -> review task + slack.dm      digest.weekly -> digest.send per owner
gap.published / ticket.created / page.flagged -> webhook.deliver (signed, retried)
```

- **Auth and limits.** API keys (`X-API-Key`, stored hashed, shown once, revocable) act as one person, so the same role checks apply. Every caller is rate-limited (token bucket, `429` with `Retry-After`); the public chat is limited per conversation and per address. The served app accepts keys only; `LANTERN_AUTH=dev` also trusts the `X-User` header, for local use. The first key comes from `python -m lantern key --as ruth`. A website conversation belongs to whoever holds the token its first reply returned.
- **Signed webhooks in.** `POST /slack/events` checks Slack's signature and answers the Events API URL check; `POST /api/webhooks/zendesk` checks Zendesk's signature. Stale, forged and repeated deliveries are refused and recorded, and a repeated event id is handled once.
- **Signed webhooks out.** Subscribers (public https addresses only, checked again at delivery, no redirects) get `gap.published`, `ticket.created`, `page.flagged` and `sharing.held`, signed with HMAC-SHA256 over timestamp and body, delivered as jobs with retries and a stable event id.
- **Safe edits, lists and exports.** Gap actions take `If-Match` with the gap's version, so two people acting on the same gap can't overwrite each other (`409`). Lists page, filter and search; owners see their own gaps. Questions, gaps, tickets and the audit log export as CSV.
- **Worker.** `python -m lantern worker` runs the schedule (source sync, the daily health scan, the Monday digest) and the job queue; each scheduled run has an idempotency key per period, so two workers or a restart never queue a digest twice. A job holds a lease, so one whose worker died is picked up by the next. The API and the worker change state inside one database write transaction and reload what the other has stored.

The **Operations** view in the demo shows a recorded morning of it: a Notion rate limit and a Zendesk outage that recover, an urgent ticket posted to a Slack channel that didn't exist (parked, the setting fixed, posted again), a refused settings change, the audit chain verified and a tamper drill. Its **Webhooks** tab shows a Slack event delivered twice and handled once, a forged and a replayed Zendesk call refused, and an outgoing webhook that failed once and was retried; **API and keys** lists the keys (one revoked) and the endpoints.

```bash
docker compose up            # the API on http://localhost:8000/docs and the worker, sharing one SQLite volume
curl -X POST localhost:8000/api/chat/W-1 -H 'content-type: application/json' -d '{"message":"What is the API rate limit?"}'
curl localhost:8000/api/tickets -H 'X-User: sam'
```

## Run it

Python 3.9 or newer. The core, the evals and the offline demo use only the standard library.

```bash
python -m lantern demo                       # a walk through the main behaviours
python -m lantern ask "How much annual leave do I get?" --as dev
python -m lantern ask "Who approves a discount above 20%?" --as ana --in ask-people-ops
python -m lantern eval                       # question set, leak sweep, gap merging, page health
python -m lantern worker --once              # one pass of the schedule and the job queue
python -m lantern site                       # rebuild site/index.html
pip install -r requirements.txt && python -m pytest -q
```

Live mode: set `ANTHROPIC_API_KEY` and `LANTERN_LIVE=1` (see `.env.example`) to have Claude draft answers instead of replaying the recorded drafts. The same checks apply. To run it in a real workspace, install `slack_bolt`, set `SLACK_BOT_TOKEN` and `SLACK_SIGNING_SECRET`, and serve `lantern.slack_app.bolt_app(Workspace())`. The connectors are mocked: point them at your Confluence, Drive and Notion APIs and map their groups in `lantern/connectors.py`.

## How it works

| Part | File | What it decides |
|---|---|---|
| Retrieval | `lantern/engine.py` | BM25 over page sections, an access filter before ranking, archived versions down-weighted, and the decision to answer, name a restricted page, or route the question. Also channel intersection and private replies. |
| Drafts | `lantern/answer.py` | Claude drafts from the allowed passages (JSON schema output). Code validates citations, archive use and every number. Offline replay comes from `recorded.json`. |
| Insights | `lantern/insights.py` | Which questions are the same gap, demand, page health with its evidence, and each owner's weekly digest. `web/engine.js` ports the matching and a parity test requires the same scores. |
| Workspace | `lantern/workspace.py` | Feedback, gap queue with roles, settings with limits, sharing changes that apply to the next question, the audit log. |
| Slack | `lantern/slack_app.py` | Signing, event routing, de-duplication, Block Kit replies, the slash command, buttons, the Bolt adapter. |
| Connectors | `lantern/connectors.py` | Maps each source's native sharing to directory groups. Principals it can't map are dropped (fails closed). |
| Evals | `lantern/evals.py` | The question set in `cases.py`, labelled pairs for gap merging (same question or not) and page-health cases, plus a leak sweep. The sweep asks every person the exact wording of every page they may not read and fails on any canary phrase, any hidden page title, or any answer from a page they can't read. |
| Customers | `lantern/support.py` | The help-center index, redaction, handover rules, the ticket an agent gets. `web/support.js` ports the rules for the live chat and `tests/test_parity.py` requires the same decisions. |
| Service | `lantern/service.py`, `lantern/api.py`, `lantern/platform/` | Storage and migrations, jobs and the schedule, roles, API keys and rate limits, signed webhooks in and out, audit log, adapters, logs and the HTTP API. |
| Demo | `web/`, `lantern/site.py` | The static demo. `web/engine.js` is a port of the engine for free-text questions, and `tests/test_parity.py` runs it under node and requires identical decisions. |

CI runs the tests, the evals, the offline demo and one worker pass on a fresh database on Python 3.9 and 3.12. It also checks that the committed demo page matches what the code builds.

## Design choices

- **Code decides, the model writes.** Whether to answer, from which page and for whom is decided by code that can be tested. The model only turns passages into a readable reply, and that reply is checked.
- **Filter before ranking, not after.** Filtering results after search can still let a hidden page push an answer out or leak through a summary. Here hidden pages never reach the ranking for that reader.
- **Channels are the hard case.** One person asking in a channel is answering for everyone in it. Lantern answers in the open only from pages the whole channel can read.
- **"I don't know" has a next step.** Every unanswered question gets an owner, and the answer becomes a page with its own sharing. This is how the knowledge base grows from real questions.
- **Count people, not messages.** Five people asking the same thing is one gap with five people waiting, and the owner hears about it once. That ranking is what tells a team which page to write first.
- **A Slack-shaped demo.** The live demo looks like the place people will actually use it: channels, threads, private replies and source pages that open beside the chat. The admin work lives in a separate knowledge desk.

## Screenshots

| | |
|---|---|
| ![Private answer and restricted page](docs/screenshots/dm.png) | ![Knowledge gaps board](docs/screenshots/gaps.png) |
| ![Who can read what](docs/screenshots/access.png) | ![Evals](docs/screenshots/evals.png) |
| ![Website chat: a refund handed to a person, card number removed](docs/screenshots/chat.png) | ![Support inbox: the ticket with the redacted transcript](docs/screenshots/inbox.png) |
| ![Operations: jobs, retries and idempotency keys](docs/screenshots/operations.png) | ![Webhooks: signed events in and out, replays refused, a retried delivery](docs/screenshots/webhooks.png) |
| ![Demand: gaps ranked by people waiting, page health and the Monday digest](docs/screenshots/demand.png) | |

## License

MIT, see [LICENSE](LICENSE). All data is synthetic.
