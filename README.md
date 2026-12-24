# Lantern

A company knowledge assistant. Staff ask in Slack and get an answer from the Confluence, Google Drive and Notion pages they may read. Customers ask in the website chat and get an answer from the public help center, or a person. What nobody has written down goes to someone who may know, and their reply becomes a page.

**Live demo: https://sibrahimpa1.github.io/slack-kb/** (synthetic data, runs in the browser)

![Home: questions by half hour, what needs you, the question most people wait for](docs/screenshots/home.png)

![A Slack channel beside the page the answer came from](docs/screenshots/chat.png)

## What it does

**Pages that disagree.** Lantern finds sentences on two current pages that give different figures for the same thing. The page whose owner is responsible for the topic counts, then the one that is within its review date. If only their age differs, the answer gives both values and names who decides. A ruling can be undone and lapses when either page changes. Answers carry high, medium or low confidence with the reason.

![Two pages with different meal allowances, side by side](docs/screenshots/pages.png)

**Answers that get corrected.** When a ruling goes against a page, or a published answer is withdrawn or rewritten, Lantern finds the people who were given the old answer. It shows who was told what and the message they would get, and one click sends it: in the channel where the answer was open, otherwise as a direct message. Each person gets it once, however often they asked. Someone who can't open the page that counts now learns only that the old answer is wrong and whom to ask.

![Two people were told EUR 55, the page that counts says EUR 50](docs/screenshots/corrections.png)

**Access you can check.** Pages are filtered by reader before ranking. In a channel, only pages everyone there can read are quoted openly; otherwise the asker gets a private reply. When a source opens a confidential page more widely, the change waits for the page's owner, who sees who would gain access and which past answers would change. Access taken away applies at once. Admins can trace what a question finds for someone else, and never learn of a page they may not know about.

![A salary file opened to the whole company, held for its owner](docs/screenshots/access.png)

**From thread to page.** An unanswered question goes to the person most likely to know, by pages owned, similar questions answered, topic and workload, and moves on if they don't answer. The Slack thread becomes a draft without the guesses, the chatter and the statements someone corrected. Before it goes live the draft is tested against the waiting and past questions. It is stopped if nobody would find it, if it takes over someone else's answer, if it contradicts a page that counts, or if it repeats something its readers can't open. That last one can't be overridden. The people who asked get the answer by DM, and publishing can be undone.

![A draft from a Slack thread with its readers and check](docs/screenshots/questions.png)

**Website chat.** Customers are answered from published help articles only. Email addresses, card and phone numbers are removed before a message is stored or searched. Refunds, complaints, account questions and unanswered questions become one Zendesk ticket per conversation. What the customer writes later is added to it, opens it again if it was solved, and makes it urgent if it turns into a refund or a complaint.

![A refund request handed to a person](docs/screenshots/support.png)

Also: the same question in other words joins the open one, readers' reactions flag weak pages, owners confirm pages when their review date passes, and each owner gets one digest a week.

## Run it

Python 3.9 or newer. The core, the evals and the demo use only the standard library.

```bash
python -m lantern ask "How much are meals on business travel?" --as maya
python -m lantern eval        # question set, leak sweep, contradictions, merging, page health
python -m lantern site        # rebuild site/index.html
pip install -r requirements.txt && python -m pytest -q
```

The service, with the API on http://localhost:8000/docs and a worker beside it:

```bash
docker compose up
curl localhost:8000/api/conflicts -H 'X-User: ana'
```

`docker compose` trusts the `X-User` header and publishes the port on this machine only. Anywhere else set `LANTERN_AUTH=keys` and the signing secrets in `.env.example`, and make the first key with `python -m lantern key --as ruth`.

## How it is built

| File in `lantern/` | Decides |
|---|---|
| `engine.py` | BM25 search over the pages a reader may see; answer, name a restricted page, or ask someone |
| `evidence.py` | which sentences contradict each other, which one counts, and confidence |
| `sharing.py` | why someone can read a page, what a sharing change does, what waits for the owner |
| `corrections.py` | which past answers a decision made wrong, and what each person is told |
| `routing.py`, `publishing.py` | who to ask, the draft from a thread, the test before publishing |
| `answer.py` | whether a model's draft may be shown: citations, numbers and links must come from the chosen page |
| `support.py` | the website chat: redaction, handover, tickets |
| `service.py`, `api.py`, `platform/` | storage, jobs, roles, audit log, signed webhooks, HTTP API |

- **Code decides, a model only phrases.** Whether to answer, from which page and for whom is tested code. A draft that fails a check is replaced by the passage as written.
- **One write transaction.** The API and the worker are separate processes on one SQLite file. Each change reloads what the other has stored, applies, and queues its follow-up jobs in the same transaction. Jobs hold a lease, so a dead worker's job is taken over, and effects have their own keys, so a second run doesn't repeat them.
- **The browser demo runs the same rules.** `web/engine.js`, `desk.js` and `support.js` are ports, and a parity test runs both sides on the same input.
- **Requests from outside.** Slack and Zendesk requests must be signed, fresh and new. Webhooks go only to public https addresses, checked again at delivery, without redirects. API keys are stored hashed, a website conversation needs the token its first reply returned, and CSV cells can't be formulas.

## Limits

- The Confluence, Drive, Notion, Zendesk and Slack clients are mocks; `slack_app.bolt_app` connects a real Slack app but hasn't been run in a real workspace. Outgoing webhooks have a real client (`PRODUCT_LIVE=1`).
- The drafted replies in the demo are sample text written by hand, some wrong on purpose to show the checks. `LANTERN_LIVE=1` with an API key asks a model instead; that path is tested only with a stand-in.
- Contradictions are found in figures (amounts, percentages, durations, times), not in opinions or wording.
- Corrections follow decisions made in Lantern: rulings and published answers. The mock sources don't deliver edited page text, so an edit made in Confluence corrects nobody yet. What a customer was told on the website is not traced.
- Search is by words and synonyms, in English. The directory, topics and people are in `corpus.py`; a real install would read them from your identity provider.

MIT, see [LICENSE](LICENSE). Fernhill and everyone in it are made up.
