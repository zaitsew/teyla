# How to work with AI agents

**The Teyla manual, rev. 8**

For a product manager or solo founder who is not a full-time engineer and runs
Claude Code, Codex, Grok or Hermes daily. One policy, one loop for running work,
one mechanism that makes a correction stick, one spine for building software.

Rev. 8 is written against measurements taken on a real multi-product setup.
The headline finding reorders the whole document: **the products shipped and
nobody used them.** Combined daily usage, read from their own usage counters,
was approximately zero. None failed
technically. Every one failed at the only gate that matters.

Outside numbers are marked where unverified. Anything that could have been
checked by a command and was not says so.

---

## 0. The policy

One file, read by every harness: `~/.agents/POLICY.md` (template:
`templates/POLICY.md`). `teyla policy init` writes it; `teyla policy sync` wires it
into Claude Code (an `@` import in `~/.claude/CLAUDE.md`), Codex and Grok
(`AGENTS.md` symlinks) and Hermes (a section in `~/.hermes/SOUL.md`). Edit the
source, never a copy; `teyla policy status` shows which harness drifted. Its eight
sections — model ladder, cross-provider second opinions, tool ladder, ask about
product decisions not permission, stop only at a real blocker, deliver
plug-and-play, merging, honest reporting — are not restated here.


## 1. Skill, rule, fact

Three objects, three stores, three lifecycles. Collapsing them into "the agent
updates its own instructions" rots a working setup into contradictory prose in
about a month.

|  | **Skill** | **Rule** | **Fact** |
|---|---|---|---|
| Answers | How is this job done? | What must always/never be true of the output? | What is currently the case? |
| Lives in | `.claude/skills/<name>/SKILL.md`, in git | `.claude/rules/*.md`, mirrored into `AGENTS.md` | `NOTES.md` beside the work |
| Changed by | You, when the process changes | A correction: `/teyla:correct`, then `/teyla:rule` | You or the run; rewritten in place |
| Applied by | Loaded on demand, description match | Path glob — loads when work touches matching files | Read by the agent (ripgrep over the tree) |
| Changes | Monthly, if that | A few a week early, tapering hard | Every run |
| If wrong | Does the wrong job | Does the right job badly, the same way, forever | Answers from half a brain |

**The test when you cannot tell which you are writing:** would this sentence make
sense in a different job? If yes it is a rule. Rules are portable across a track;
skills are not portable at all.

**Everything is a file in git** — the deliberate difference from memory-layer
products (§7). A rule you can diff, review and revert is one you can trust.

**Two files, one content.** `AGENTS.md` is the cross-tool instruction file that
Codex, Cursor, Zed, Grok and Hermes read natively; `CLAUDE.md` is Anthropic's
convention and the others do not read it. If you route work to foreign models as
critics — and §2 says you must — a repo with only `CLAUDE.md` starts every critic
blind. `teyla policy sync-repo <path>` symlinks whichever is missing.

**Keep it short.** Under ~200 lines, exact commands ahead of prose. Attention
degrades with input length and does not error when it does; a 600-line
instruction file hides your important rules inside your unimportant ones. Use
`/init` as a skeleton, then delete aggressively. `teyla rule` prints a warning
when a file it wrote is past ~200 lines, and `teyla doctor` lists every
`CLAUDE.md`, `AGENTS.md` and `.claude/rules/*.md` under your code root that is —
per file, because each one loads whole.

**Rules have a lifecycle.** A rule file `teyla rule` writes carries `created:`,
`hits:`, `last_hit:` and `expires:` (created + 90 days) in its frontmatter.

```
teyla rules propose [--days 7] [--min 2]   # proposed diff from human corrections; writes nothing
teyla rules propose --write                # write the proposed rules and the hit counts
teyla rules stale                          # expired / never-hit rules: removal candidates
```

`propose` reads only **human** corrections: records from `teyla correct`
(`source: correct`) and inbox rejections with a note (`source: inbox-reject`).
The capture hook's regex guesses (`source: hook`) are ignored — the 0.12 review
found that the large majority of them were not corrections. (A pre-0.14 record without a `source`
is a `teyla correct` one when its `text` key comes before `cwd`; the hook wrote
`cwd` first.) A correction that matches an existing rule is a *hit*: the rule
exists and was not followed, so sharpen it or narrow its scope; `--write` adds
it to `hits`, moves `last_hit`, and pushes `expires` to `last_hit` + 90 days.
Corrections no rule covers are clustered by shared words, and a cluster of two
or more is shown as a new rule file. Prefer rewriting it as the constraint and
running `teyla rule` over `--write`: a correction says what went wrong, a rule
says what to do. Expired rules, and rules never hit in 30 days, are listed as
removal candidates; Teyla never deletes one. The weekly digest names repos with
something to propose.

**Hidden characters are refused.** `teyla rule`, `teyla correct` and every
`teyla policy` write exit non-zero, writing nothing, when the text holds bidi
controls (U+202A–E, U+2066–9, U+200E/F), zero-width characters (U+200B–D,
U+2060, U+FEFF) or tag characters (U+E0000–E007F). They make the text an agent
obeys differ from the text you review. The message names the line and column.

---

## 2. Routines

### From "I prompted my way to a result" to a routine

You already do step one: open a harness and push until you get something usable.
What turns a pile of those into a routine is: **run them separately, then harvest
them all in one sitting.** Separately, because context degrades — by run seven the
model works from a summary of runs one to six and inherits their mistakes as
precedent — and because the separation criterion falls out of the variation: *what
you did the same way every time is the skill; what you corrected in most runs is a
rule.* You cannot see that split inside one session; there is only one run of it.

### The project root is a decision with a deadline

The project root is the directory you launch from; it keys the transcript store,
the memory directory and the learnings file. **Keep it coarse; folders inside it
are free.** A root per routine feels tidier and fragments all three: dozens of roots, most
sessions piled into a handful of them. Each new root
restarts accumulation at zero. Split roots only on boundaries that are **real** —
data ownership, a legal line, a separate remote, different collaborators — never
on taxonomy.

```
~/ops                        # everything that is not a code repo. One root.
~/repos/<repo>               # flat, one level, one directory per git repo
~/.worktrees/<repo>/<branch> # parallel agents, one branch each
```

For software this is one line: **launch from the repo root, always.** Not from a
parent directory, not from a subdirectory. Launch from the wrong place and the
repo's instruction file does not load, its hooks do not fire, and every gate you
wired is repo-local, so none apply.

### The harvest

It takes the path where the manual runs happened and emits four things:

1. **The skill** — only what you did the same way every time. One screen.
2. **Candidate rules** — everything that varied or that you corrected. Explicitly
   *not* in the skill.
3. **The manifest** — artifact, trigger, scope, and a capabilities list built only
   from tools it observed you using. If you sent every message by hand, the send
   capability is not in it and cannot be granted by accident.
4. **The done-test** — drafted, never decided. Only you know the number at which
   you would kill the routine, and that number is the point.

The instruction that keeps the skill clean is *"do NOT put any of these in the
skill."* Without it the model folds every correction into the procedure and you
get a 400-line skill containing two instructions that contradict each other.

`teyla harvest <path>` does the machine half: it finds sessions that touched the
path and prints each one's tool spine and correction-shaped turns. It refuses
below two sessions — with one run you cannot tell a procedure from an accident.

**The trigger nobody notices.** The harvest was designed, documented and never
run once, because noticing "I have now done this three times" is exactly what a
busy person does not. So the monitor does the noticing: when two or more sessions
touch the same path, it suggests the harvest. A process you must remember to
start will not run.

### The run loop, and where the gate sits

Each routine has a manifest binding a trigger to a **named** skill and declaring
scope. Nothing is inferred.

```yaml
routine: weekly-digest
trigger: { type: schedule, at: "0 7 * * 1", tz: Europe/London }
skill:   digest-draft        # named, not chosen by a model
scope:   { task: reporting, artifact: "runs/{date}/digest.md" }
gate:    { position: pre, surface: file }
capabilities: [Read, Write]  # send is NOT granted
```

The loop: trigger → load skill → match rules → retrieve facts → draft → check →
**gate** → act → receipt. Two retrieval mechanisms, deliberately different:
**rules are matched by exact scope, facts are retrieved by meaning.** Missing a
fact costs a worse draft; missing a rule costs a repeated mistake — only one is
allowed to be fuzzy. The rule you most need is the one the draft does not
resemble: "never mention pricing in a first message" ranks low in a similarity
search exactly when it is working.

**The model is subject to the loop, not the author of it.** The loop is code; the
model is called inside the draft step and nowhere else, so it cannot skip the
gate.

| Gate position | What it means | What earns the next one |
|---|---|---|
| **A · before** | Nothing leaves without your approval of that exact version | Approved unedited ~9 of the last 10, over ≥30 runs |
| **B · after** | It acts, then shows what it did, with an undo that works | 30 consecutive clean runs, zero undos used, a receipt each |
| **C · delegated** | A critic model checks output against the same rules | Nothing. Most capabilities never reach it |

Four things must exist before anything moves off A: an **idempotency key** on
every side effect; a **kill switch you have used at least once**, because
untested ones are decoration; a **receipt per run** naming what it touched and
which rules governed it; and **machine output going to a machine queue**, never
the list you personally work from. Per capability or nothing.

**The gate must be the path the artifact actually travels.** Fix the draft
somewhere else — in the destination app, in a browser — and nothing is captured;
you will make that correction forever. That is why the gate is built early.

### Where to run it

Your OS scheduler (`launchd`, cron) is the default and most routines never
outgrow it. Escalate only on a limit you have hit: scheduler → CI (when it must
run with the laptop shut) → a durable workflow engine (when you need multi-step
state that survives a crash).

---

## 3. Building software

### Stage 0 is a refusal, and it is the highest-leverage one you have

**Is this software?** A codebase is the most expensive artifact you can create,
because it is the only one that must be maintained after you stop caring about
it. Four cheaper things usually come first: a **routine** (if the output is a
document, message or decision), a **skill** (if you want X done the same way
every time), a **config change**, a **spreadsheet**.

Build software when the thing genuinely needs to run without you, hold state
between runs, or be used by someone who will never read a prompt. That is the
whole list.

### The nine-stage spine

| # | Stage | Who | Note |
|---|---|---|---|
| 0 | Frame | you | Stage 0 above. No tool. |
| 1 | Constitution | you | The repo's non-negotiables. Once per repo. |
| 2 | Spec chain | you → machine | Specify, clarify, plan, tasks. |
| 3 | **Gates** | you | **Wired before the first line of implementation.** |
| 4 | Implement | machine | One task, one commit. |
| 5 | Verify | machine + you | Diff review, cross-provider review, then *run it*. |
| 6 | Land | machine proposes | The PR. The merge decision is the human's. |
| 7 | Operate | machine | Deploy, then watch. A canary nobody reads is a log file. |
| 8 | Harvest | you | What should stick becomes a rule or a skill. |

Stage 3 is routinely misplaced. **A gate added after the fact has never blocked
anything**, so it has never been tested, so you do not know whether it works. A
gate wired first blocks its first bad write within the hour.

### Four scenarios, one spine, different lengths

The subset you use is decided by **who gets hurt if it is wrong.**

**A · Personal tool.** Frame → implement → run it → harvest. No spec chain, no
CI, no PR. Live in `~/repos/<tool>` from day one anyway — a tool in a scratch
directory is one you rewrite instead of find. Promotion test: used twice a week
for a month, or used by one other person. Until then process is the waste.

**B · Fork and tailor.** The first question is never "how do I change this" but
*can this be a config, a plugin or a wrapper* — a setting costs nothing forever, a
patch costs an afternoon every time upstream moves. When you must patch: upstream
on its own branch, one named commit per patch, never squashed. Health test: *can
I replay my patches onto this month's upstream in one afternoon?* When the answer
is no you have a second product, not a fork.

**C · Your own product.** All nine stages, four gates with at least one genuine
wall, staging, a canary, a receipt per run. The expense is the point: somebody who
is not you depends on it.

**D · PR to their repo.** Read `CONTRIBUTING.md` and the project's AI policy
first — projects range from "disclose it" to "pre-approved issues only" to
outright bans. Disclose that an agent wrote it. One logical unit. Include the
test. **You never merge.**

### Gates before code

One sentence decides whether you have any: **a check nobody requires is not a
gate.** A repo can have excellent CI, green on every commit, and no gate, because
nothing requires the check before merge.

- **Pre-tool hook** — fires before the tool runs *and before the permission
  check*, so a denial holds even under a bypass mode. The right home for rules
  that must not be probabilistic: no `--no-verify`, no force-push, no squash
  merge, no `rm -rf` on a worktree, and the merge allowlist.
- **Pre-commit hook** — the cheap local pass. Two additions from rev. 8: grep for
  **hard-coded single-user keys** (a smoke test with one user's identifier
  compiled in shipped twice), and grep for **booking or record locators** in
  anything about to be published.
- **Required status check** — the wall. Branch protection with the CI job named
  as *required*, not merely present.
- **The human gate** — position A/B/C above.

And: **a smoke test must never touch the live data store.** Point it at a fixture
or a scratch instance. A smoke test that writes to production is not a test, it
is an unreviewed deploy on a timer.

### The spec chain

| Step | Produces | Who |
|---|---|---|
| Constitution | Non-negotiables: language, test policy, what may never be committed, how errors surface. Committed. | you |
| Specify | User-visible behaviour, done-test, non-goals. No implementation nouns. | you |
| Clarify | The ambiguities surfaced as questions, before anything is guessed. | you |
| Plan | Components, data, migrations. You read this for blast radius, not correctness. | machine |
| Tasks | The plan cut into units. One task = one commit; if it cannot be, it is two tasks. | machine |
| Implement | Code, against the tasks, one at a time. | machine |

The first five steps are about deciding what is true for users and what must
never happen — a product manager's job description, not an engineer's.

**Clarify is the step not to skip.** The alternative to answering an
underspecified question is not "no decision"; it is the same decision made
silently inside an implementation, where you will never see it.

Three things your spec has that a model's will not: the **non-goals**, the
**done-test** (the number at which you call it finished), and the **kill-test**
(the number at which you delete it). The last is the one everybody omits and the
only one that saves real money.

### Reviewing code you cannot read

Five questions, none requiring you to read the implementation:

1. **What did it touch that I did not ask about?** `git diff --stat`. A
   one-sentence change touching fourteen files is not that change.
2. **Show me the test that fails without this** — red on the old code, green on
   the new. Better: write the test first, so done is defined where the agent
   cannot fake it.
3. **What did you delete?** A model asked to make a test pass will sometimes
   remove the assertion.
4. **What happens on the unhappy path?** Empty, offline, slow, wrong password,
   second click, expired token.
5. **What is the undo?** If it involves a migration, a deleted file or a sent
   message, the review standard goes up.

Four diff shapes justify slowing down regardless of what a critic said: a new
dependency, a new environment variable or secret, a CI-config change inside a
feature PR, and a file added to a directory you have never seen. Then **run it** —
green CI says the code does what the code says, not that the feature works.

### The merge rule

**An allowlist of repositories where an agent may merge without asking. That list
is the whole permission.** Not a default, not a starting point, not extended by
inference — not by write access, not by org membership, not by a green build, not
by "the fix is obviously correct". Everywhere else: open the PR, then stop and
say what it changes, why, and who owns the repo.

Two corollaries: **the list is edited by the human, in the
human's own file** (§0 §8). And **never force-push, never push a diverged main** —
if local `main` is both ahead and behind, push it as a named branch and report
what you found.

---

## 4. Session discipline

The shape of a bad fortnight: transcripts of tens of MB, sessions of dozens of
hours, **zero compactions**, cache-read to output ratios in the hundreds to one. A session
like that re-reads an enormous context every turn to produce a few hundred
tokens, and by hour thirty the model is working from a summary of its own earlier
mistakes.

| Signal | Threshold | What to do |
|---|---|---|
| Transcript size | ~5 MB; **8 MB is a defect** | Check compaction fired (`autoCompactWindow` 335000) and reading went to subagents |
| Wall-clock duration | 12 h | Same |
| Compactions | not a signal | Expected: one session per project compacts in place |
| Cache-read : output | >150:1 | Compaction at ~300k; subagents for reading; summaries, not whole files |

**One session per project**, launched from the repo
root and compacted in place: `autoCompactWindow` 335000 compacts at ~300k, and
a context-budget hook (shipped in the plugin, opt-in) writes a handoff at 240k/270k and re-injects it
after compaction. Larger windows re-read more context per turn; a trigger as low as 250k
compacted mid-task too often). Inside it, **one PR per logical unit** — what you would review
in one sitting.

**Scope before code** (§0 §4): the agent's first output is a written scope,
priority order and non-goals, not an implementation.

**Status check-ins are not sessions.** "Did the overnight job run?", asked every
morning in identical words, is a script and a digest. Anything you ask daily in
the same shape should be a cron job writing a file you read.

**Unattended overnight runs need two things** attended ones do not: **checkpoint
commits**, so a run killed at 04:00 leaves recoverable work, and a **check-in time
set against the limits you actually face** — session caps, plan expiry, token
budgets. A run that dies at 02:00 and is found at 09:00 costs you the night twice.

---

## 4b. Keeping it current — what runs without anyone remembering

A tool that audits whether routines run has to be one. Teyla's own maintenance is two
launchd agents, one hook and one command:

| when | what | writes |
|---|---|---|
| daily 07:00 (`com.zaitsew.teyla.daily`) | `teyla update --quiet`, `teyla doctor --quiet`, `teyla schedules --quiet`, `teyla testflight --quiet`, `teyla play --quiet` (none fails the daily; safe mode skips the last two), `teyla policy sync --quiet` (local files only, safe mode too), catch-up, storage clean | `~/Library/Logs/teyla-daily.log`, `~/.teyla/doctor.summary`, `~/.teyla/banner.items`, `~/.teyla/schedules.json`, `~/.teyla/schedules.problems`, `~/.teyla/testflight.problems`, `~/.teyla/play.problems` |
| Friday 20:45 (`com.zaitsew.teyla.weekly`) | `monitor --days 7`, `routines`, `products`, `models`, `models watch`, `tidy --quiet` (report only), `lang --quiet` (non-Latin text in tracked files), `reviews --quiet` (merged PRs nobody reviewed), `scout design --quiet` (the design feeds, at most two rule proposals), `deps --all --quiet`, `leak --published --quiet` (what is already public on GitHub), then `digest --write` | `<ops>/runs/<date>/`, `~/.teyla/digest.md` |
| every session start (plugin hook) | prints what is new in `banner.items` since the last start (nothing when nothing is), and the digest headline once per week; if the last update check is older than a day, starts `teyla update --check` in the background | `~/.teyla/update-check.json` |
| on demand | `teyla doctor` — the checklist with a fix per line; exit 1 when a FIX is pending | `~/.teyla/doctor.json` |

`teyla routine catch-up` (run by the daily wrapper and in the background at every session start)
first repairs the routines: when `routine install --if-stale` would change anything — a plist
deleted, a wrapper naming a binary that is gone, an optional agent switched on but not installed —
it rewrites and reloads them and logs each line as `REPAIR:`. Wrappers and plists are written by
rename, so a wrapper that rewrites itself while bash runs it is safe.

Parallel agents also leave RAM behind: an `xcodebuild`, a `next dev` or a `python -m http.server`
started in a worktree that was then removed keeps running. `teyla storage procs` lists them (your
processes, no terminal, running 30+ minutes, working directory in a worktree or temp folder that no longer
exists) and `--kill` ends them: SIGTERM, 10 seconds, SIGKILL only for a
pid that still has the same start time and did not exit since the check. `teyla storage` and `teyla doctor` show what they hold.
`teyla config set storage.orphan_kill=true` lets the optional `storage.sims_agent` do it every 10 minutes.

Heavy folders on an external drive. When the simulators, DerivedData, the Android SDK or the Gradle caches are
symlinks to another drive, Teyla sees it without any setting. If the drive is absent, the links dangle, and a tool
that sees "No such file" may recreate the folder on the internal disk, which fills up unseen. `teyla storage` and
`teyla doctor` say which paths dangle (an absent drive is a note, not a failure: doctor exits 0), and the session-start
hook tells the agent never to `mkdir` them. The drive is optional: the next `teyla load --admit sim|build` points the
dangling links at an internal folder, `~/.teyla/fallback`, and switches them back when the drive
returns and nothing uses the path; the fallback folder is kept for an hour (caches) or until `teyla storage fallback --purge --apply` (simulators, AVDs). `teyla storage fallback` does it by hand. `storage.when_detached=refuse` brings back the
old refusal, and `teyla config set storage.volumes_required=/Volumes/External` makes the absence a doctor failure and a
refusal. Nothing is deleted except a cache fallback folder Teyla made. See docs/LOW-ON-DISK.md and docs/COMMANDS.md.

Apps you leave open for days hold memory too. `teyla storage apps` lists the running foreground apps with
their memory and the hours since each was last in front. Name the ones that may go, and let the guard quit
them while memory is tight:

    teyla config set guard.apps_quit_list="Slack,Zoom"
    teyla config set guard.apps_quit=dry        # a week of would-quit rows, one notice, nothing quit
    teyla storage apps --report                 # what it would have done
    teyla config set guard.apps_quit=on

It needs the guard agent (`guard.agent=true`, `teyla routine install`). An app goes only when it is listed,
not in front, idle for `guard.apps_quit_idle_h` hours (4) and memory is tight: kernel pressure warn or
worse, the compressor at `guard.compressor_crit_pct` of RAM, or swap-out at `guard.swapout_mb_s`. A full disk or a
busy CPU does not count. One app per `guard.apps_quit_every_min` minutes (5), the largest first. The quit is the
Cmd-Q request: an app with unsaved changes stays open and is not asked again until you have used it.
Finder, Teyla, Claude, ChatGPT, Codex, your terminals and editors, Xcode, Simulator and the browsers are
protected and cannot be listed. Docker is quit only when it runs no container. `teyla storage apps --quit`
does one pass now, whatever the memory; `--dry` shows it first.

`teyla reviews` reads the review ledger (`review.ledger`) against `gh pr list --state merged` and
counts, per repo, PRs merged without a review, merged with a P1 still open, and skipped with a
logged reason. PRs under `review.min_lines` changed lines (default 7) and docs-only PRs are exempt.
It leaves its totals in `~/.teyla/reviews.json`; the digest shows the line while the debt is above zero.

`teyla schedules` answers "did my scheduled tasks run?" for the tasks no repo declares. Four places
hold them and none of them says whether a task ran:

- Claude desktop scheduled tasks. The definition is a folder `~/.claude/scheduled-tasks/<id>/SKILL.md`;
  the app's own record is `scheduled-tasks.json` under `~/Library/Application Support/Claude/`
  (`claude-code-sessions/*/*/` and `local-agent-mode-sessions/*/*/`). A definition no record names is
  UNREGISTERED: the app has no schedule for it, so it never fires. A record whose SKILL.md is gone is
  MISSING DEFINITION; a one-shot (`fireAt`) that ran is DONE.
- launchd agents with a `StartCalendarInterval` or `StartInterval`. `launchctl list` gives the last exit
  status (non-zero is FAILING), not times, so the last run is the newest modification time of the
  plist's `StandardOutPath` / `StandardErrorPath`. Disabled labels (`launchctl print-disabled`) and
  plists renamed to `.bak` / `.disabled` are DISABLED. Vendor labels are skipped (`com.apple.*`, and
  `schedules.ignore_prefixes`, which by default covers `com.openai.`, `com.google.`, `com.microsoft.`,
  `com.adobe.`, `homebrew.mxcl.` and a few more).
- Claude cloud routines have no local store. The only trace is the session transcripts in which a
  `RemoteTrigger` call returned it (name, cron, enabled, last fired), so the entry reads "last known as
  of <date>" and is UNKNOWN, or DISABLED when the last result said `enabled: false`: whether it ran can
  only be seen in Claude. Session crons (`CronCreate`) die with the session
  and are only counted in one line.
- GitHub `schedule:` crons in `<code_root>/*/.github/workflows/`. The last run needs `gh` and the
  network, so safe mode shows "last run: not checked" unless `--allow-network` is given.

STALE means the last run is older than the expected interval x 1.5 + 2 hours; NEVER RAN, an enabled
recurring task with no run record that is older than one interval. `~/.teyla/schedules.json` keeps every
id ever seen (first and last day, last snapshot): an id that was there and is gone is VANISHED, with "last
seen <date>", for 30 days.
A task you removed on purpose (a dropped desktop task, a routine deleted from `teyla.toml`) would show as
VANISHED, a problem in the banner, for those 30 days. `teyla schedules forget KEY [KEY...]` acknowledges it:
the entry leaves the registry and `schedules.problems` at once. KEY is the id `teyla schedules --json` shows
(`claude-desktop:my-task`, `routines:accounts:example`) or a unique name or suffix (`my-task`); an ambiguous
name is refused with the candidates, and so is a task that is not VANISHED, because one that still exists
would be registered again by the next run. All keys are checked first: if one is refused, none is forgotten.
A cloud routine deleted in a session is still visible in the transcripts, so forgetting it leaves a
tombstone in the registry (`forgotten`) until the deletion is older than the listing window. `--quiet` is the daily form: it prints nothing, updates that registry and writes
the problems to `~/.teyla/schedules.problems`, which the session-start banner and the weekly digest read.
`teyla testflight --quiet` does the same for builds that did not reach the tester
(`~/.teyla/testflight.problems`), and `teyla play --quiet` for Android builds that did not reach Google Play's testers (`~/.teyla/play.problems`).

A one-off fact with a deadline — a key that expires, a trial that ends — gets its own line:
`teyla remind add "<what>" <YYYY-MM-DD> [--how "..."]`, folded into `teyla doctor` as OK
until 30 days out, then WARN, then FIX once overdue, `how` printed as the fix.

`teyla update` decides how it was installed (uv tool, pipx, pip, or a git checkout) and
upgrades the same way, from the latest *published* GitHub release of the repo in
`~/.teyla/config.toml` (`[update] repo`) — never a bare `v*` tag. It installs the commit the
release tag resolves to (`git+…@<sha>`), then checks that `teyla --version` is that release
and puts the previous version back if not; tag and sha go into `update-check.json` and
`~/.teyla/installed.json`. `teyla config set update.pin=0.12.0` (or a commit sha) freezes it
to exactly that; `update.channel=none` keeps the daily routine from updating at all. A git
checkout is never pulled: the command is printed. Then, in a fresh process so the new code
does the wiring:

1. `policy sync` — the import line, the Codex/Grok symlinks, the Hermes section.
2. `policy refresh` — the template shipped with the new version, merged into
   `~/.agents/POLICY.md` with `git merge-file` against the template as last applied
   (`~/.teyla/policy-base.md`). Your edits survive; a real conflict is written to
   `~/.teyla/policy-merge-conflict.md`, your file is left alone, and doctor nags until you
   run `teyla policy refresh --resolved`. In safe mode nothing is merged: the result goes to
   `~/.teyla/policy-proposed.md` and doctor prints the `diff -u` to review it.
3. `plugin refresh` — Claude Code loads a *copy* of the plugin under `~/.claude/plugins/cache`;
   this brings that copy to the CLI's version, with or without the `claude` binary.
4. `routine install --if-stale` — rewrites the wrappers only if they name a binary that moved
   or no longer carry the `[env]` block from config.
5. `doctor --quiet`.

**The environment none of this inherits.** launchd runs `/bin/bash daily.sh` with
`PATH=/usr/bin:/bin:/usr/sbin:/sbin`; the desktop app's session hook runs `sh -c` from a
GUI process; neither reads a shell rc. On a managed laptop behind a TLS-inspecting proxy
that is the difference between a machine that self-maintains and one that has quietly
stopped: `git` and `curl` verify through the keychain and work, Python verifies through
OpenSSL's bundle and does not. So the environment Teyla needs lives in
`~/.teyla/config.toml` and nowhere else:

```
teyla config set env.SSL_CERT_FILE=~/.teyla/ca-bundle.pem env.HTTPS_PROXY=http://127.0.0.1:9000
teyla routine install
```

Every `teyla` process applies `[env]` at startup (a variable the shell already set wins),
and `routine install` writes it, with `PATH`, into both plists and both wrappers. Because
the generator reads config on every write, the update that regenerates those files keeps
the adaptation instead of erasing it. `teyla config show` prints the effective file.

**Rule files rot too.** `~/.agents/POLICY.md`, `~/.claude/CLAUDE.md`, memory and each repo's
`CLAUDE.md` / `AGENTS.md` / `.claude/rules/` collect dated anecdotes, copies of each other and
pointers to files that moved, and an always-loaded file nobody can read in one sitting is not
read. `teyla tidy` finds that without a model (duplicates, dead references, size, stale
"for now" lines) and the weekly routine files the report; the digest names the count. It never
rewrites prose: `--apply` is limited to whitespace and an exact duplicate bullet, with a backup,
and code fences and `<!-- teyla:protect -->` regions are skipped outright. Shortening an
anecdote into a rule is the `tidy` skill's job, as a diff you approve.

What it never does: edit a repo. Repos missing their `AGENTS.md ⇄ CLAUDE.md` pairing are a
WARN in doctor with the `teyla policy sync-repo` command to run; that creates a file in
someone's working tree and stays a human's call. Likewise `~/.claude/CLAUDE.md` is yours:
Teyla adds one import line and otherwise reads it only to notice (advice A10, `policy ack`)
when it changed without you.

Different machines, different scope: absent harnesses and absent CLIs are INFO lines, not
failures. A managed laptop with only the Claude Code desktop app and no `gh`, `codex` or
`grok` is a valid install; doctor says what the second-opinion fallback is there.

Releasing: `scripts/release.sh 0.7.1` runs in a temporary clean worktree at `origin/main` (your own
checkout may be dirty or on any branch; it is not touched, and the worktree is removed at the end).
It runs `./check.sh`, moves everything under "## Unreleased" in `CHANGELOG.md` into a dated
`## 0.7.1 — <date>` heading (it refuses when that section is empty), bumps the version strings
(package, `__init__`, plugin, listing, apps), merges the bump PR, tags, and creates the GitHub release
from the laptop (no Actions). Every machine's `teyla update` sees it; the script ends by running `teyla update` on
this Mac. Install a release only with `teyla update`, never a bare `uv tool install --force git+...`:
that drops the installed extras (`work`, `reel`) and leaves `~/.teyla/installed.json` stale.

## 5. Measuring

Teyla reads the local session logs of every harness it finds — Claude Code, Codex,
Grok, Hermes — and aggregates them. Nothing is uploaded; the report is a file on
your disk. `teyla doctor` says which stores it can actually see.

```
teyla monitor --days 30 --out runs/teyla/$(date +%F).md
teyla advise --days 30          # just the findings
teyla sessions --days 30        # one line per session
teyla corrections --cluster     # correction-shaped turns, grouped
teyla harvest <path>            # tool spine + corrections for a path
teyla policy status | sync      # is the policy wired into every harness
```

It reports output tokens; cache-read / cache-write / fresh input; a cost estimate
at list prices; the share of output on orchestrate-tier models; subagent calls and
how many inherited the top model; human turns and how many were
correction-shaped; cache-read per output token; and the count of giant sessions.

A human turn is what a person typed in an interactive session. Never counted: any prompt
of a `claude -p`, `codex exec`/`codex review`/spawned Codex agent, `grok -p` or `hermes -z`
session; harness-injected turns (`<task-notification>`, `<system-reminder>`-only turns,
artifact comment relays, Codex's `<recommended_plugins>` preamble); and retries ("Try
again", "continue") — bare, or right after an API error. "Correction-shaped" is one
heuristic (`teyla.adapters.is_correction`, English and Russian) tuned for precision: an
instruction such as "don't forget to deploy" is not a correction, "don't use GitHub
Actions at all" and "you use too much GitHub Actions" are.

### The advice ids

Each finding carries a severity, an evidence line with numbers, and one
imperative action. A finding you cannot trace to a number is noise.

| id | Fires when | Meaning |
|---|---|---|
| **A1** | ≥10 subagent calls, >50% with no `model:` | Subagents inherited the orchestrator. |
| **A2** | >60% of output on orchestrate-tier models, >1M output tokens | Volume work on the expensive model. |
| **A3** | Any session >8 MB or >12 active h | Giant sessions; names the worst with its numbers. |
| **A4** | Cache-read : output > 150:1 | Long contexts re-read every turn. |
| **A5** | ≥50 human turns | Correction rate. >15% high, >8% medium. |
| **A6** | >50 agent calls, no review skill invoked | No pre-merge or cross-provider review (§0 §2). |
| **A7** | Session cwd ends in `/repos` | Launched from the parent directory; transcripts land under the wrong project. |
| **A8** | A harness missing the policy wiring | Run `teyla policy sync`. |
| **A9** | The same correction shape (fingerprint) appears twice | Each is a rule nobody wrote down; the text stays local. A retry ("Try again" after an API error) never counts. |
| **A10** | A session wrote `~/.claude/CLAUDE.md` | [high] only for edits after the last `teyla policy ack`, with "N of M"; never acked → one [medium] asking you to review and ack, shown once per version of the file. |

To act on a finding, promote it into a file: `/teyla:correct "<what was wrong>"`
records the correction and proposes a rule; `/teyla:rule "<rule>" --scope <glob>`
writes `.claude/rules/<slug>.md` and mirrors it into a real `AGENTS.md` if one
exists. The correction command deliberately does not promote on its own — a
correction is a data point, not yet a decision that it generalises.

### Correction rate and re-offense rate

**Correction rate** is the share of your typed turns that look like corrections
("no, not like that", "I said", "revert", "why did you"), detected by a broad
regex over turns under 800 characters — long turns are briefs, not corrections.
Watch it over time rather than trusting the absolute count: rising while session
count is flat means the rules are not landing.

**Re-offense rate** is the share of corrections that recur *after* a rule was
written for them — the metric that answers "is this system learning?", and the
one nobody else reports. Honestly: Teyla approximates it today with A9
(corrections repeating verbatim). A true re-offense rate needs per-run receipts
recording which rule ids governed each run, and **those receipts are designed and
not yet shipped.** Do not read A9 as a measured re-offense rate.

### Why introspection is unreliable

In a randomised controlled trial, experienced developers working in their own
mature repositories on 246 real tasks were **19% slower** with AI assistance and
believed afterwards they had been **20% faster** — a 39-point error, in the
flattering direction (METR, 2025-07-10; a larger 2026 follow-up was withdrawn
from interpretation by its authors over selection bias, so treat the original as
load-bearing and the follow-up as unavailable).

The consequence is not "distrust AI". It is that **every routine and every tool
needs a done-test with a number in it**, because "this feels much faster" is the
exact sentence that study measured as wrong. Count something: PRs needing a
second round, bugs found after merge, spec-to-merge time, daily uses of the thing
you built. Any of them beats introspection, and introspection is the alternative.

Two further findings shape the manual, both reported rather than verified here:
after AI adoption, median PR review time and incidents per PR rise sharply while
median main-branch throughput falls — the bottleneck moved from writing to
reviewing; and agent-authored PRs merge at a materially lower rate, the recorded
reasons being **incomplete implementation and inadequate testing**, not style.
Both are catchable by question 2 in §3. The gap between what an agent produces
and what is mergeable is a verification gap, and verification is the half you
own.

---

## 6. Built, not used — and the scaffold that prevents half of it

### The trap

Several products, all shipped and working, combined daily usage approximately
zero — measured, not felt. The rule goes at the top of every sprint:

> **Read the product's own usage counters before scoping any sprint. If usage is
> zero, the next sprint is "make one input free" — not a feature.**

"Make one input free" means: find the single thing a user must do before the
product can do anything, and remove the work from it — pre-fill it, import it,
infer it, or accept a worse version. A product needing ten minutes of setup before
its first output has a conversion funnel, and the funnel is where the users went.

Second half: **routines that create the habit come before machinery.** A daily
prompt, a weekly digest, a reminder arriving where you already look — cheaper than
any feature, and what converts a working product into a used one. Build the digest
before the dashboard. If usage is still zero after the habit routine ships, that
is the kill-test firing, and the answer is to stop building.

### Scaffold on day one

Seven repos, each missing a different subset of this, each needing the same
half-hour later, none of them getting it. Ship all of it on the first commit:

| File | Why |
|---|---|
| `AGENTS.md` (+ `CLAUDE.md` symlink) | Your foreign-model critics read `AGENTS.md` and nothing else. |
| `check.sh` | First-run check: prints what is missing (env vars, toolchain, tests), exits non-zero with a list. §0 §6, made concrete. |
| `.env.example` | Every variable the code reads, commented. `check.sh` reads it to know what to check. |
| `LICENSE` | Decide once, at creation. Retrofitting one onto a repo with contributors is a conversation. |
| CI workflow | And then **name it as a required status check**, or it is not a gate. |
| `.claude/rules/README.md` | So the first correction has somewhere to land. |
| `routines/` | One example manifest, so the first routine is a copy, not a design exercise. |
| `runs/` (gitignored) | Generated artifacts live here and are never committed. |
| `docs/DECISIONS.md` | Facts, beside the work, rewritten in place. |

Teyla ships this set as templates under `templates/repo/`, and
`teyla scaffold <path> --name X --kind cli|app|service|ios [--license apache|mit]`
writes them into a new repo, substitutes the placeholders, links `CLAUDE.md →
AGENTS.md` and runs `git init`. It never overwrites an existing file. For a repo
that already exists, `teyla policy sync-repo <path>` does the `AGENTS.md` /
`CLAUDE.md` half on its own.

The general form: **`runs/` is data, `NOTES.md` is state.** If rerunning the
routine would regenerate it, it is gitignored. If it is a decision the next run
must respect, it is committed.

---

## 6b. Productizing — the distance between "works for me" and "works for you"

Section 6 is about things built and never used. This one is about the thing used every day
by exactly one person, which is a different failure and a more painful one: somebody wants
it, and you cannot hand it over.

Audit a handful of solo-built apps and the same six findings come back, none of them a
mistake, each locally correct for someone with no second user:

1. **One shared key instead of accounts.** Holding the string is being you. Nothing to give
   a second person that is not also permission to be the first.
2. **No `user_id` on any table.** Two people share one dataset. The most expensive to fix,
   because the fix is a migration plus an auth change plus every query, on live data.
3. **The backend on the builder's laptop.** It sleeps when the lid closes.
4. **No distribution path.** Xcode, an unpacked extension, a sideloaded APK — all of them
   "works on the developer's machine" wearing different hats.
5. **The builder's model key on someone else's device**, unmetered and uncapped.
6. **No onboarding doc.** The README is a build guide, written for the author.

Sharing is a plumbing problem, and solo work never forces the plumbing. So do it on day
one, when it is free: identity from the platform, `user_id` and row-level security from
migration 0001, no backend on a laptop, model calls metered or brought by the user,
a TestFlight build and a PWA the first week, config out of code, an onboarding doc before
the first invite, and a `[[check]]` that says *a second user completed onboarding* — which
stays `untested` until one actually has.

Two commands hold this. **`teyla platform`** is the manifest of what you buy once and reuse
forever — server, domain, identity provider, mail sender, Apple key, Play Console, model
key, and one mode-0600 secrets file — and reports what is set up, what is missing, and for
each missing thing the URL where it is created plus the file and key name where the value
goes. It stores identifiers and env-var *names*; never a value. **`teyla productize`** reads
a `[productize]` block in each repo's `teyla.toml` and checks eleven requirements against the
target: identity is not a shared key (unless the app is genuinely per-device), tenancy is
not `single`, the backend is not a laptop, every declared platform has a real distribution
path, the onboarding doc exists, every named secret is in an `.env.example`, a cost cap
exists wherever your key pays for someone else's use; for a `public` target only, the
platform can send mail to strangers; and for `family` and `public`, the app opens on a
sign-in (skippable only when no account is truly needed) and never shows sample data as the
user's own; and, whatever the target, a product with more than one platform names its
`primary` and gives every other platform a dated trigger in `[productize.triggers]`.

A `family` or `testers` target is deliberately easier than `public`: an internal TestFlight
group and a PWA genuinely are enough for four people. `--owner-steps` merges every product's
owner blockers with the platform's missing resources into one numbered list, platform first,
because one mail sender unblocks three products at once.

The full method, the cost table, and four worked case studies are in `docs/PRODUCTIZE.md`.

**`teyla testflight [path...] [--json]`** answers POLICY §14's "did it reach a person". For each
product whose `[productize.distribution]` ios or macos is a TestFlight value or `app-store`, or
whose `teyla.toml` sets `[release] apple_bundle_id`, it runs your release tool (`[apple]
release_tool` in `~/.teyla/platform.toml`) as `beta reached --bundle-id ID --email EMAIL --json`,
with `[apple] tester` as the email, and prints one line per platform: newest upload, newest build
that tester can install, and what blocks the ones in between. Exit 0 when every platform is
current, 1 otherwise (behind, nothing installable, tester not on the team, tool error), so a
routine can use it. It reaches Apple through your tool, so safe mode needs `--allow-network`.

`teyla testflight --china` is the store-review check of POLICY §15: China mainland is excluded from the first
submission (generative AI there needs a Chinese permit, and any app needs an ICP filing). For each in-scope
product it runs `<release_tool> availability --bundle-id ID --json`, which prints `{"bundle_id": ID,
"territories": [{"territory": "CHN", "available": true}, ...]}` (from App Store Connect's
`appAvailabilityV2` and `territoryAvailabilities?include=territory`), and prints one line per product still
available in `CHN` with the fix: exclude CHN in availability, app-wide. It prints nothing when none is. A tool
that cannot answer is a line of its own, not a pass. Exit 1 when any line is printed. `--quiet` runs this
check too and adds it to `testflight.problems` (key `testflight|<product>|CHN`).

**`teyla play [path...] [--json]`** is the Android twin. For each product whose
`[productize.distribution]` android is `play-internal` or `play`, or whose `teyla.toml` sets
`[release] android_package`, it runs your release tool (`[android] release_tool`) as `status
--package ID --json` and prints one line: the newest version code on the internal track and its
release status, what production serves (`completed` or `inProgress`, with the rollout fraction), and the
closed test (the `alpha` track) with the days seen out of the 14 a personal Play account needs. An
organization account has no such rule: `[android] account = "organization"` drops the day count and the
requirement, and a live production release makes it moot for a personal one. The API gives no start date, so the day count is Teyla's own,
kept in `~/.teyla/play-seen.json` (it restarts if the closed track ever has no live release). A
young closed test is reported, not a problem. Exit 1 when nothing is on the internal track, the
newest internal release is not `completed` (a first draft is reported as possibly in Google's review: the
API does not expose review state), internal is older than production, a `play` product on a personal
account has nothing live on production and no live closed test, or the tool failed. Safe mode needs `--allow-network`.

## 7. Prior art, and how Teyla differs

Every piece of this exists somewhere, made well, by someone else. The combination
is what is missing.

**gstack** — <https://github.com/garrytan/gstack>. A large library of pre-built
role skills (CEO, designer, eng manager, QA, release) working across several
agents. *Difference:* gstack ships you the skills; Teyla harvests them from your
own transcripts. They compose.

**TRACE** — <https://arxiv.org/abs/2606.13174>, with reference implementation
**tellonce** at <https://github.com/YujunZhou/tellonce>. The closest prior art to
the correction→rule mechanism: it mines corrections and compiles them into
runtime-enforced rules, reporting large reductions in preference violations over a
memory-only baseline. *Difference:* a paper plus one dogfooded skill versus a
packaged multi-harness tool — and Teyla refuses to mine corrections silently
(below). Its numbers are one unreplicated result: sound mechanism, figures not for
external quotation.

**ccusage** (<https://ccusage.com/>), **claude-code-otel**
(<https://github.com/ColeMurray/claude-code-otel>), **cctime**
(<https://github.com/dioptx/cctime>), and Anthropic's own monitoring
(<https://code.claude.com/docs/en/monitoring-usage>). Excellent on tokens, cost,
cache hit rate, session time; cctime is the only one found that looks for stuck
loops. *Difference:* none reports a correction rate, a re-offense rate, or the
subagent model mix — the three numbers that say whether your *habits* are
improving rather than what they cost.

**AGENTS.md** — <https://agents.md>. The cross-tool instruction-file standard,
stewarded under a Linux Foundation umbrella and read natively by a long list of
agents. *Difference:* none. Teyla is a consumer of the standard; `teyla policy
sync` exists to keep your files conformant.

**Cursor memories**, and agent-memory layers generally (Mem0, Letta). A background
model proposes durable facts and corrections; the user approves. *Difference, and
it is the load-bearing design choice:* those memories are not versioned, not
committed, not shared with collaborators. Teyla's rules are files in git —
diffable, revertable, reviewed by a human before they bind anything.

**Org-level AI adoption dashboards** (Waydev, Jellyfish, LinearB, and the DORA
research programme) operate at PR and ticket level, as hosted SaaS, for
organisations. *Difference:* Teyla is local-first, transcript-level, one person.
DORA's central finding — AI amplifies the strengths of an organisation that has
its act together, and the dysfunction of one that does not — is why §3 wires the
gate before the code.

### What Teyla deliberately will not do

| It will not | Because |
|---|---|
| Mine your chat for rules automatically | Measured on a real corpus: a handful of durable rules in the whole thing, a base rate around 0.5%. At that prevalence a detector with 80% recall and 99% specificity still lands under 30% precision. Corrections come through `/teyla:correct` or the gate, or they do not exist. |
| Rewrite skill files unattended | It destroys attributability, and self-generated skill search is sparse rather than steadily improving. |
| Summarise or consolidate the rule set | A measured rewrite compressed a context to a fraction of its size and dropped accuracy *below* the no-context baseline. Merge by supersession only. |
| Record your screen or audio | An enormous noise surface feeding a signal measured at 0.5%, plus storage and consent problems you would then own. |
| Use one global autonomy dial | Per capability or nothing. |
| Automate a job you have not run by hand | A routine built from imagination automates a job nobody has done. |
| Edit the human's governance files | §0 §8. The allowlist is the human's. |

### The honest expectation

The best-measured "learn from my edits" results in the literature are single-digit
improvements, and roughly 70% of what people change in AI-written prose is
meaning-preserving style. Expect drafts to get quietly less annoying, not to become
right. The compounding is real and gradual; a system sold on a step change gets
abandoned in week three.

Enforcement is proven for the class of rule a grep would have handled — simple
negative lexical constraints. For tone, structure and sequence, which is most of
what anyone actually corrects, the rule is injected and not deterministically
verified. That is a real product and a smaller one than "enforcement" usually
implies, and saying so is cheaper than having you discover it.

---

*Rev. 8 · 2026-09-09. Rev. 7 covered routines, the skill/rule/fact split, the run
loop, gate positions and the harvest; its annex covered the nine-stage spine, the
four scenarios and the spec chain. This revision folds both into one document and
adds §0 (the policy first, not as an appendix), §4 (session discipline), §6
(built-not-used and the scaffold) and the governance rule in §0 §8 — each written
against something that went wrong.*
