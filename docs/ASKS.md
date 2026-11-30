# teyla asks

One list of every question an AI session left waiting on you. A session ends on a
question, the desktop app archives it, and nobody reads it again. In 14 days 40 Claude
Code sessions ended that way and 1 got an answer. `teyla asks` finds them.

## Use

    teyla asks                       open items, one group per product, parked products muted
    teyla asks --flat                the old list: one header per product, oldest product first
    teyla asks --html --open         the same as one page (~/.teyla/asks.html), readable on a phone
    teyla asks done <id> [--note T]  close one; a prefix of 3+ characters is enough
    teyla asks undo <id>...          reopen a done one, or an ask Teyla closed (see below)
    teyla asks triage [--json]       which asks need you, which an agent can act on, which look closable
    teyla asks accept-close [id...]  close the "look closable" ones together; prints the undo line
    teyla asks snooze <id> <days>    hide one until the days pass
    teyla asks done --older-than 3   close every question older than 3 days (--product P for one)
    teyla asks --all --json          include done, snoozed and muted items; machine-readable
    teyla asks --days 60 --product P widen the window, or keep one product
    teyla asks --why <id>            which rule put one ask under its product, and what it matched
    teyla product assign <id> <P>    a question sits under the wrong product: move its session

The product of an item comes from the product registry, not from a guess at the directory name:
see [PRODUCTS.md](PRODUCTS.md). Sessions the registry does not place are listed under `unassigned`.

## Which product, and why

An ask is filed by this order: your `[assign]` correction, the one product the session title names,
the repo of the session's PR link, the registered directory the session ran in, the one product the
question names (only when the directory is not registered), an unregistered checkout, else
`unassigned`. A session that ran outside any repo, or asked about another product, still lands on the
right one when its title or PR link names it. `--json` gives each ask
`attributed_by` (`assign`, `title`, `pr`, `path`, `text`, `checkout` or `unassigned`), and `--why` prints the
evidence on one line:

    teyla asks --why 4dba3b64
    4dba3b64 → app-b (by pr: PR example/app-b)

Gates and reminders have a fixed product and an empty `attributed_by`.

## Whole questions

A question never starts in the middle of a sentence.

- **A clipped tail.** A final message is cut to 400 characters from the front so the question
  survives. When the cut falls inside a sentence, the question starts at that sentence's first word
  instead, up to the 600-character limit; a sentence too long for that is skipped, and the question
  starts at the next one. A question that begins with an ellipsis, a lowercase letter or a closing
  bracket or punctuation mark is backed up the same way, across a paragraph break if need be. Text with no
  sentence end keeps the old cut and its leading ellipsis.
- **A bare instruction.** A short instruction that makes no sense alone (fewer than 7 words, no
  question mark, an imperative verb or a lowercase letter first) is stored as `<session title>:
  <instruction>`.

Both change the stored question, not only the display. The limit stays 600 characters.

## Grouped by product

The default listing prints one header per product, `<display name>  <n> waiting  [stage]`, and the
product's asks under it, oldest first. Products with `focus = true` come first, then the rest by their
oldest ask, and `unassigned` is last. `--flat` prints the old list. `--json` keeps its keys and adds
`groups`, `[{product, display_name, stage, focus, count, ids}]`, plus `muted` (a count) and
`muted_products`. `--html` uses the same groups, with headings only.

## Asks you can trust: the gate

Some asks never needed you, and `teyla asks` closes or hides them itself. `settle` runs these steps in this
order, each through the done store in `~/.teyla/asks.json`, so `teyla asks undo <id>` reverses any of them:

| Step | What it takes out | Note in the store |
|---|---|---|
| 1. PR state | an ask whose PR was merged or closed after the ask | `auto: PR merged <url>` |
| 2. Reports | a status report shown as a question (kind `report`) | `auto: report` |
| 2b. Session statuses | the desktop app's own status summary (kind `blocked`) when the session asked nothing in the chat (kind `status`) | `auto: session status, not asked` |
| 3. Repeats | earlier runs of one job, near-identical questions, and repeats of one manual chore, folded into the newest | `auto: repeat run of <id>`, `auto: duplicate of <id>`, `auto: same chore <id>` |
| 4. Scheduled task off | an ask from a scheduled task that is disabled or deleted | `auto: scheduled task off <task id>` |
| 5. TestFlight | a request to tap "View in TestFlight" when the tester can already install | `auto: testflight current <product>` |

The default listing hides what they took out and ends with one line, naming each reason that happened:

    filtered: 3 resolved (PR merged/closed), 22 duplicates (20 repeat runs), 1 scheduled task off, 2 reports, 1 session statuses — teyla asks --all

`teyla asks --all` shows them, marked `done` or `duplicate`, with the note under the question. Age alone closes
nothing: an old ask stays until a rule above, a later prompt in its session, or you close it.

**1. Resolved by PR state.** An ask whose `pr` link points to a PR that is MERGED or CLOSED, and became
so after the ask's last activity, is done. A PR merged before the ask was written does not count. The state is
read from, in order:

1. the open PRs in the backlog cache (`state-backlog.json`, when under 30 minutes old): open;
2. `~/.teyla/pr-state.json`, entries under 30 minutes old;
3. one batched `gh api graphql` query for the rest (state, `mergedAt`, `closedAt`).

Only `teyla asks` runs the query. `teyla state`, the relay and the other readers use the caches and
never wait on the network. Without `gh`, in safe mode, with no network, on an error or an answer that
does not parse, nothing resolves and nothing fails. After a failed query the next one waits five minutes.

**2. Reports are not questions.** An ask is a report when it has no question mark and no options, and its text
starts with a heading (`## Status`), a bold label (`**Result:**`) or a report label (`Not verified:`, `Result:`,
`Status:`, `Summary:`, `Done —`), or holds three or more bullet lines. It gets kind `report`, is left out of the
waiting list and every count, and shows under `--all` as `[done, report]`. The rule is conservative. An ask that
starts with an imperative verb ("Sign in to X", "Run the migration") or holds a request word ("please",
"approve", "confirm", "sign in", "reply", "let me know") stays an ask, and so does any ask that offers options.

**2b. Session statuses are not questions.** The desktop app writes its own post-turn summary (`needs_action`, or a
`blocked` status). When the session asked nothing in the chat (no wrap-up `ask`, no trailing question), that summary is
not a decision. It gets kind `status`, is closed with `auto: session status, not asked`, and shows under `--all`.
`teyla asks undo <id>` reopens it as kind `blocked`, and it stays open. A chore named in it is still visible to
`teyla you` (its delegation reads every ask, open or done) and on the session's own card.

**3. Repeats.** Within one product:

- *Repeat runs of one job.* Asks of kind `question` or `blocked` with the same product and title that come from
  the same scheduled task collapse into the newest. The task is named by the desktop session metadata
  (`scheduledTaskId`). Without a task, three or more asks with an identical title, product and harness in three or
  more different sessions are treated as one job. Asks aimed at different versions or builds ("1.3 (5)" and
  "1.4 (2)", "build 12" and "build 13", `v2.1.0` and `v2.2.0`) never collapse. No similarity is used here.
- *Near-identical questions.* A `question` ask that repeats a newer one: the same session and the same normalised
  question (lower case, whitespace collapsed, `*`, `_` and backticks removed), or a token-set Jaccard of at least
  0.8 over the words of 3 or more letters when both questions have at least 6 such words. `blocked` asks, gates
  and reminders are never matched by similarity.
- *Same chore.* Asks for one manual chore ("Sign Chrome in" in seven wordings, "Open Play Console" in three) fold into
  the newest, per product and per chore key. The key comes from `src/teyla/chores.py`: rules over the title and the
  question, not a model and not a similarity, and only for these chores: `chrome_signin`, `gcloud_auth`,
  `developer_apple`, `app_store_connect`, `play_console`, `scheduled_task_cleanup`. An ask folds only when it is
  a short request (an action word, 280 characters or fewer), offers no options and no choice ("which", "should I"),
  is not aimed at another version, and does not `needs_owner`. A key, a TestFlight tap, a check on a device and a DNS
  record are chores too, but they never fold: they are a secret, a step on your device, a thing only you can do, or one
  record out of several. A step on a device wins over a portal name ("Open Play Console on your phone"). The note is
  `auto: same chore <id>`; `undo` of the kept ask puts the repeats back under it. A question that merely mentions
  a portal ("Which Play Console track?") is not a chore and stays.

The kept ask shows `(+N similar)`, and `--json` gives it `dupes: [ids]`. The collapsed ones are hidden, not marked
done. When the kept ask is done, its repeats are done too. Asks of different products never collapse. An older
ask that was already closed by hand stays as it is.

**4. A job that is off closes its cards.** The source of `teyla schedules` holds the Claude desktop app's task
records (`scheduled-tasks.json`) and the definitions in `~/.claude/scheduled-tasks/`. If the ask's task is a recurring
task that is disabled, or that no longer exists, the ask closes. A definition with no record closes nothing, and neither does a store that cannot be read. The
read is from local files only. Three cases keep the ask: a one-shot task that switched itself off after it ran;
no task record readable at all (a missing store never reads as "everything deleted"); and an ask that
`needs_owner`. Re-enabling a task does not reopen what was closed; use `undo`.

**5. TestFlight.** An ask that only asks you to tap "View in TestFlight" (it names the button, has no question mark
or options, and is at most 450 characters) closes when `portfolio-cache.json` (the cache `teyla portfolio` keeps;
`teyla state` never calls the network for it) holds TestFlight rows for the ask's product and every one is
`current`: the tester can install the newest build. The rows must have been read after the ask was written and
within 48 hours. A missing product, an old read, a row that is `blocked`, `behind` or `unknown`, or one platform
that is not current leaves the ask open.

**The hard floor.** `needs_owner(ask)` is true when the ask's text names a price or currency amount (`$9.99`,
`10 EUR`, "price", "billing", "invoice"), a key, secret, password, token or credential, or another person (a
capitalised name after a cue word such as "ask" or "from", a First Last pair, a possessive, an `@handle`; platform
and registered product names are not people). Steps 4 and 5 never close such an ask, and it collapses into
another only when the text is identical. The test errs toward keeping.

**Undo.** `teyla asks undo <id>...` removes the done mark. An ask you undo is remembered (`undone` in
`asks.json`): no step touches it again, and an undone report stays a question. Undoing a kept ask puts the repeats
that were closed because of it back under it; undoing a hidden repeat shows it as its own ask.

`teyla asks --json` adds `resolved` and `duplicates` (counts of PR-resolved asks, and of every repeat including
repeat runs) and `filtered`, the count by reason:

    "filtered": {"resolved": 0, "duplicates": 0, "repeat_runs": 20, "same_chore": 0, "scheduled_off": 1, "testflight_current": 0, "reports": 2, "statuses": 0}

Here `same_chore` counts the chore repeats of step 3, `duplicates` counts near-identical questions only, so the top-level `duplicates` is `duplicates + repeat_runs`.
`teyla state --json` adds `resolved` and `duplicates` to `totals`. The version of the snapshot stays 2.

## Triage: what needs you

"Focus on important, clean the list up": most open questions are not decisions. `teyla asks triage` sorts them,
and `teyla state --json` carries the result as `asks[].triage` (`docs/APP.md`, "Ask triage").

| Bucket | Meaning | Counts as waiting on you |
|---|---|---|
| `owner` | only you can answer: `pay` (a price or charge), `decide` (a person, a choice), `do` (a key, a login, a step on your device) | yes |
| `agent` | an agent can act on it with nothing from you | no |
| `close` | looks answered or obsolete; stays open until you accept | no |

**Rules run first and decide alone.** An ask that `needs_owner` (a price, a key or secret, a person) is `owner`:
`pay` for a price or charge, `do` for a key or login, `decide` for a person. Then a reminder is `owner`/`do`, a gate
`owner`/`decide`, and a "tap", "sign in", "on your iPhone" step
`owner`/`do`. A short permission question about a routine step ("Want me to add the test?": one question mark, no
choice, none of merge, deploy, release, publish, delete, send, pay, install, review) is `agent`. An ask you
reopened with `undo` is `owner`. Everything else goes to the model, if it is on.

**The model** classifies only what the rules left. It is the brief's model (`claude-haiku-5-5` through `claude -p`),
behind the same setting (`teyla config set state.model_brief=true`), in the same detached `teyla state
--refresh-brief`: first the triage call, then the brief from the owner questions. A run sends at most 15
questions, the blocked ones first, then the newest. Each answer is cached per ask id and per text in
`~/.teyla/state-triage.json`, so a question is classified once, until its words change. The question text is data:
the prompt says so, and the parser accepts only the exact values `owner`, `agent`, `close` and `pay`, `decide`,
`do`, `""`. Anything else, an unknown or repeated id, or a field that is not text discards the whole reply. `why`
is cut to 12 words and `default` to 20 words. A reply that skips a question keeps the rest and leaves the skipped
one for the next run, after the five-minute back-off.

**The floor is code, not a prompt.**

- A rule is applied before the cache is read, so a model answer never changes a rule's bucket: price text stays
  `owner`/`pay` if the model says `close`, and a named person stays `owner`/`decide` if it says `agent`.
- A model `close` closes nothing. The ask stays open, in bucket `close`. `teyla asks accept-close` is the only way
  to close them; it takes the whole bucket or the ids you name, writes the note `accepted: triage close` (not
  `auto:`), and prints `undo: teyla asks undo <ids>`. An ask you undo is `owner` from then on.
- A model `agent` only moves the ask out of the owner count. Nothing dispatches it: it waits for a click on
  "Use default". A model `agent` on a merge, a deploy, a release or a delete stays `owner`/`decide`.
- Options alone decide nothing: sessions attach yes/no to routine questions. Such an ask goes to the model, and
  without the model it has no triage and counts as yours.
- Age closes nothing, and similarity merges nothing here. Only the identity rules of the gate above merge.
- With the setting off, or after a failed call, the asks the rules left have no `triage` and count as owner
  questions. A failure never hides a question.

`teyla asks triage` reads the done store and the cache, calls no model and writes nothing. `--json` gives
`{generated, model, counts, items, auto_closed}`; `counts` is `{owner, agent, close, untriaged, raw, owner_count}`.

**What Teyla closed on its own.** `teyla state --json` lists, as `auto_closed`, the questions the gate closed
in the last 24 hours (the `auto:` notes above, judged by the time stored in the done record). What you closed
yourself is not in it, and a hidden repeat that was never written to the done store is not either.

## Parked products stay quiet

An ask in a product with `stage = "parked"` is muted: it is left out of the list and out of the
session-start count, and the listing ends with one line:

    2 muted in parked products (atlas, lens) — teyla asks --all, or teyla product wake <id>

`teyla asks --all` shows muted asks, and so does `teyla asks --product <parked id>`. `teyla product wake
<id>` ends the muting. `teyla state --json` keeps muted asks in `asks[]` with `muted: true`, ranked last
and left out of the brief and of `totals.questions`.

Muting never hides a critical ask. An ask is critical when its kind is `blocked`, or its title,
question or context contains one of these words (case-insensitive, whole words; `*` lets the word go on):

| Class | Terms |
|---|---|
| Security | security, vulnerab*, leak*, secret*, credential*, token expired |
| Money | charge*, billing, invoice, payment, price |
| Release failure | rejected, rejection, crash*, build failed, release failed, upload failed |

A critical ask in a parked product shows in its group, marked `parked`. The list is
`CRITICAL_TERMS` in `src/teyla/asks.py`.

The header reads "N waiting on you (M in archived sessions)". Each item shows the question
word for word, a short context line, the options the agent offered, and a link that reopens the
session (`claude://claude.ai/epitaxy/local_...`, or `codex resume <id>` for Codex).

## Where items come from

| Source | An item is |
|---|---|
| Claude desktop session metadata | a session whose summary is `blocked` or has a `needs_action` line; `scheduledTaskId` names the scheduled task that started it |
| Claude Code transcripts | a last turn that calls `wrap_up` with an `ask`, or ends with a question |
| Codex rollouts | a `request_user_input_async` call with no output, or a final message ending in a question |
| Teyla | a pending gated run (`teyla inbox`); a reminder overdue or due within 7 days |

A desktop session and its transcript are one item. Question text priority: the `ask`, then
`needs_action`, then the trailing question. `codex exec` runs, spawned agents and `claude -p`
sessions are automation and are skipped. Everything is read-only; secrets are scrubbed and
text is cut at 600 characters (see Whole questions).

An item closes by itself when a later human prompt appears in its session. Done and snoozed
items live in `~/.teyla/asks.json`. The default window is 21 days.

## Session start

The daily routine and a background refresh (at most hourly, started by the session-start hook)
run `teyla asks --quiet`, which writes `~/.teyla/asks.count`. The hook prints that one line when
the file is under 3 days old: "3 questions wait for you — teyla asks". It scans nothing itself.
The count is what the default listing shows, so muted asks are not in it.
Reminders are not counted; they already reach the banner.

## Telegram

`teyla tg` puts the queue in a private chat with your own Telegram bot. One widget card shows the question
in front: the product, the question (at most 200 characters), the recommended answer first and highlighted,
up to two more answers, and Snooze 1d, Done already and Skip. The header counts what is left ("41 left").
One tap answers. The bot's reply to the tap carries the next card, so the card advances in place.

    teyla tg setup [--no-agent]     paste the bot token (read hidden), pair your account, start the agent
    teyla tg check [--json]         token, bot, pairing, agent, last poll; prints OK when all hold
    teyla tg send                   send the card again (the same as /asks in the chat)
    teyla tg digest HH:MM|off       a morning line with the count of waiting questions; off by default
    teyla tg off                    stop the agent; the token and the pairing stay

**Set up.** In Telegram, open @BotFather, send `/newbot`, pick a name and a username, and copy the token.
Run `teyla tg setup` and paste it. Setup prints a `t.me/<bot>?start=<code>` link: open it on your phone and
tap Start. The code is new on every run, so only you can pair. The first card arrives within a minute.

**The card.** The queue is the order of `teyla asks triage`: questions that need you first, muted ones left
out. The answers are the options the session attached (a `wrap_up` puts its pick first). A question with no
options offers triage's proposed answer, when there is one, else "Answer in text". When triage thinks a
question is already answered, Done already is highlighted. A gate, a reminder and any question whose session
cannot be reached from here show "Answer this one on the Mac" and only Snooze, Done already and Skip. Skip
moves a question behind the others; it changes nothing in `teyla asks`.

**A typed answer.** Widgets have no keyboard. Send a normal text message while a card is up: the bot sends a
confirm card that shows exactly that text, with Send and Cancel. Only Send delivers it. The text must fit the
card (about 300 characters).

**Commands.** `/asks` sends the card again. `/help` says how it works.

**When the laptop sleeps.** There is no server. The launchd agent `com.zaitsew.teyla.tg` long-polls the Bot
API from the Mac and rewrites the card every 5 minutes. A card older than 15 minutes shows "Laptop offline
since HH:MM". A tap that gets no answer in 15 seconds shows "No answer from the laptop. Tap again". The retry
is safe: a card's nonce delivers once, and a second tap with it gets "Already handled".

### Activity widget

`teyla tg activity` (or `/activity` in the chat) sends a second widget: two contribution grids, "Growth" (your
growth ledger: posts, comments, emails, meetings) and "GitHub" (your contribution calendar), 26 weeks each, with
today's number and the streak next to each. The agent updates it every 5 minutes, and only when the numbers
changed (at least every 15 minutes, so the offline note stays right). When `gh` is not signed in, the GitHub row
says "not connected". Today's numbers show a dash when the data is from another day than your local today.
`teyla tg activity off` forgets the message: no more edits, and the old message stays in the chat. Nobody gets the
widget until you ask for it. The widget is `src/teyla/tg_activity.py`; `tests/test_tg_activity.py` measures it.

### What a tap can do

A tap can make Teyla type into a coding session that runs with bypassed permissions. So the Telegram path does
what `teyla answer`, `teyla asks done` and `teyla asks snooze 1` do, and nothing more.

| Rule | How |
|---|---|
| One person | Only the Telegram user paired by `setup`, in its private chat with the bot, can act. Telegram authenticates `from`. Every other update is dropped and logged as `ignored`, without its content. |
| No text from the widget | A tap sends `<op>.<nonce>`: one character from `012zdscx` and the card's 8-character nonce. The opcode picks an option stored on the Mac; the text sent to a session is that stored option. |
| Once | The nonce is claimed before any work starts. The update offset is saved before an update is handled. A lock file lets one `serve` run at a time. A tap cut off by a crash shows "interrupted" on the next start and is never retried. |
| Same delivery | `answer.answer(ask, text, clipboard=False)`, the call of `teyla answer` and the iPhone relay, with its transcript confirmation. A question that only copy-and-open could reach says "needs the Mac". Before delivery the question must still be open and unchanged since the card was drawn. |
| A typed answer needs a tap | The confirm card shows the exact text. |
| Rate limit | At most 20 answers an hour, and one every 5 seconds. |
| The token | In the macOS Keychain (service `teyla-telegram`), written through `security -i` on stdin. Never printed, logged or written to a file. |
| Your ids | In `~/.teyla/tg.json`, mode 600. Never in a repo. |

The widget is one static HTML file (`src/teyla/tg_card.py`), 3 KB raw and 1.5 KB compressed against the
32 KB and 4 KB limits; `tests/test_tg.py` measures it. It draws text with `textContent` only and uses
`--tg-theme-*` colours only. What goes to Telegram is row 58 of [PRIVACY.md](PRIVACY.md).

## Privacy

`teyla asks` output holds session text. It never goes into `monitor --share` or `feedback`;
the Telegram card is the one exception you switch on yourself (see Telegram above);
`tests/test_share_leaks.py` plants a waiting session and checks that. Override the desktop
metadata root with `TEYLA_CLAUDE_SESSIONS` (tests do).
