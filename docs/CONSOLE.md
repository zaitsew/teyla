# The console: Teyla's admin sections

Status: 2026-11-04. The Mac and iPhone apps become one admin for a solo founder's development,
products and go-to-market. This file is the data contract every section follows.

## Seven destinations

The same words on both devices. Each screen answers one question and leads with one number.

| Section | The question | The number |
|---|---|---|
| Home | What needs me now? | Decisions due |
| Decisions | What can only I answer? | Open decisions |
| Products | Which product gets the next push? | Products nobody has tried to sell yet |
| Growth | Did every channel get its post today? | Posts today against the target, and qualified conversations this week |
| Money | What leaves my accounts? | Actual cost per month (subscriptions plus billed API over the included credits), kept apart from the potential API cost at list price |
| Operations | What failed or needs capacity? | Unresolved failures |
| Playbook | What have we learned and standardized? | Unresolved contradictions |

Settings sits at the foot of the sidebar. The phone shows Home, Decisions, Products, Growth and More.
A CLI command does not get its own screen. Model news, quotes and CPU graphs are parts of a screen.

## Data

`teyla console [SECTION] --json` returns one object per section. A failing source gives that section
`{"error": "..."}`; the others still load. The cache is `~/.teyla/console-cache.json`, mode 0600.
`teyla state` carries the compact part under `console`, so the phone reads it through the relay.

Every section has `headline: {label, value, detail}`. Numbers are never invented: an unknown value
is `null`, and the screen shows a dash with the reason. List-price figures are always labelled.

### operations (`console_operations.py`)
- `machine`: `verdict`, `reason`, `ram_gb`, `swap_used_gb`, `swap_total_gb`, `compressor_gb`, `pressure`,
  `disk_free_gb`, `disk_total_gb`, `cpu_load`, `cores`, `sims`, `builds`, `agents {claude, codex, grok}`, `lanes`,
  `top [{name, gb}]`, `series {disk [], swap []}` (24 h, `[epoch, GB]` pairs, at most 96).
- `leave`: `ok`, `blockers []`. Can the owner close the lid and go: the machine is not WORSENING or CRITICAL, the disk is
  over the guard's critical line, and no headless agent lane or build is running. `ok` is `null` when the machine
  could not be read.
- `failures [{title, detail, severity, product, kind, action}]`, from `attention`, offline. The headline counts those with
  severity `act`; `info` rows are sources that are old or unread.
- `schedules`: `counts {attention, ok, other}`, `rows [{source, name, state, cadence, last_run, note}]`, worst first.
- `harnesses [{name, installed, version, policy, note}]` (`policy`: `synced`, `not wired` or `null`), and
  `policy_sync {status, drift [], inbox, repos {ok, differ, missing, none, to_fix []}, last_sync}`: `drift` lists the
  generated `~/.codex/AGENTS.md` and `~/.grok/AGENTS.md` that differ from what `teyla policy sync` would write, `inbox`
  the hand edits waiting for review, `repos` the AGENTS.md / CLAUDE.md pairs.
- `security {shield_issues, leak_findings, deps_vulns, unreviewed_prs, as_of {leak, deps, reviews}, notes []}`, from the
  last cached `teyla leak --published`, `teyla deps --all` and `teyla reviews` runs. `shield_issues` stays `null`: shield
  keeps no result between runs.
- `notes {part: reason}`: a part that failed or was late is `null` and says why here; the others still load.
- `compact`: the headline, `machine {verdict, disk_free_gb}`, `leave_ok` and the top three failures.

### money (`console_money.py`)
Two kinds of number, kept apart. Actual cost comes from what the owner lists and what the providers billed; potential
cost comes from the sessions at API list price and is never billed.
- `headline {label: "Actual cost per month", value, detail}`: `actual.monthly_usd`. `value` is `null` when nothing is
  listed or the file is broken; `detail` reads like "$350 subscriptions + $0 API over credits; Anthropic API not
  read" and also names every row with no price and every credit with no provider.
- `actual {label, subscriptions_usd, api [{provider, billed_usd_30d, credits_usd, over_credit_usd, reason}],
  api_over_credit_usd, monthly_usd, unknown [providers], unassigned_credits [{name, credits_usd}]}`.
  `monthly_usd = subscriptions_usd + api_over_credit_usd`. A credit belongs to the provider named in the
  subscription's `provider` field (`teyla subs set NAME --provider anthropic`), never guessed from the name.
  `over_credit_usd = max(0, billed - credits)`, or `billed` when the provider has no credit. A provider whose billed
  figure is `null` (no admin key) is listed in `unknown` with its `reason`; its `over_credit_usd` is `null`, not 0.
- `potential {label: "Potential API cost", note, week_usd, month_usd, as_of}`: the 7 and 30 day list price of the local
  AI sessions. Not billed; never added to `actual`.
- `forecast {monthly_usd, priced, unpriced [names], by_category {}, renewals [{name, renews, days, monthly_usd}]}`.
- `subscriptions [{name, monthly_usd, category, renews, credits_usd, provider, note}]`, from the owner's
  `~/.teyla/subscriptions.toml` (`teyla subs`). Bills not listed there are `null`, never estimated.
- `spend {label, as_of, days7, days30}`, each `{list_usd, sub_usd, sessions, billed_usd}`. `list_usd` is the API list
  price of the local AI sessions and is never added to the actual cost; `billed_usd` is what the providers' cost APIs billed for
  the products, `null` when no admin key could be read. Plus `by_product []`, `by_model []`, `by_day []` (30 days).
- `credits [{name, credits_usd, monthly_usd, provider}]`, `credits_total_usd`; `providers {provider: {billed_usd_30d, reason}}`.
- `cloud []`: the cloud and domain subscriptions, and one `usage` row per GitHub account with its Actions minutes.
  `actions {minutes_used, minutes_included, paid_usd, accounts []}`. Hosting that nobody listed is absent, not zero.
- `notes {part: reason}` and `file` (the path of the subscriptions file).
- The session scan takes about 30 seconds, so `section()` never runs it. `prepare()` does, from `teyla console --refresh`
  and the detached refresh, at most every 6 hours, and caches it in `~/.teyla/console-money.json` (mode 0600). With no
  cache the usage fields are `null` and `notes.usage` says to refresh.
- `compact`: the headline, `actual_monthly_usd`, `monthly_usd` (listed subscriptions only), the count of unpriced rows,
  `list_usd_7d`, `list_usd_30d` and the next renewal.

### playbook (`console_playbook.py`)
- `headline`: "Unresolved contradictions", the count `teyla you` computes: themes that came back after a rule was
  written. A dash (`null`) until `teyla you` has run.
- `guidelines [{id, title, path, updated, summary, exists}]`: the UX standard, writing, voice chart, UI copy, the
  owner's policy file, and the count of product `DESIGN.md` files. `updated` is the last commit date. The Mac app opens `path`.
- `models`: `ladder [{provider, label, orchestrate, volume, triage, note}]`, `drift []` (from `teyla models`, no
  session scan), `new []` (catalogue models nobody acknowledged, from local caches), `arena {as_of, url, stale, top [], note,
  last_fetch, status}`. Every arena row says "candidate, not a decision". Teyla never switches a model by itself. See
  `teyla models arena`: the board page is behind a bot check, so the source is a snapshot the owner pastes into `~/.teyla/models/arena.json`.
- `knowledge {wiki, intent, corrections, taste}`: wiki pages by status, intent entries by product, correction counts,
  design decisions by kind (`fix`, `rule`, `reject`).
- `you`: local only, see `docs/YOU.md`. It stays off the relay unless `[you] relay = true`, and then
  `compact()` carries the quote of the day and the number of open chores, nothing else.
### growth (`growth.py`)
- `target {posts_per_day_per_channel}`, `today [{platform, language, posted, target}]`, `last_public_days`, `pipeline {ideas, filming, cutting, review, ready, live}`, `episodes [{id, idea, stage, question, job, minutes, footage, clips}]`, `next_ride` (null today),
  `trends [{title, score, hook, source, url}]`, `outreach {drafts, sent_week, replies_week, calls_week, sources []}`,
  `ads []`, `channels [{platform, language, connected, last_post}]` (`connected`: a Keychain item from `teyla growth connect`
  exists; no token is read), `engage {day, scanned, total, done, goal}` (today's reply list, counted from its cache).
- `gaps`: the slots today that no draft fills. `not_tried [id]`: the registered products with no sale attempt (`null` when the
  registry cannot be read). The phone's `compact()` carries both, and `engage`, beside the headline, `target`, `today`, `last_public_days`,
  `queue_days`, `pipeline` and `qualified_week`; it carries no draft, trend, episode or outreach source.
- Stored in `~/.teyla/growth/`, never in a repo. The drafts waiting for review are not in the report: the Mac app reads
  `~/.teyla/growth/items/*.json` itself, because `teyla growth review` has no `--json`.

### products (in `teyla product show`)
- `sale_attempts {posts, marketing, icp_meetings, last}` per product, as `teyla growth sale-attempts` prints it (text only today; the
  Mac app counts `~/.teyla/growth/ledger.jsonl` itself). Zero attempts means "not tried yet". Rows an agent logged (`by: "agent"`)
  are `claimed` and count for nothing, in the CLI and in the Mac app's reader alike; the app says how many it skipped. A `personal` product is never "not tried yet".
  That product gets the next marketing slot. Teyla never proposes closing a product nobody tried to sell.

### startup (in `teyla portfolio`, from `docs/STARTUP.md`)
- Each product may carry a `startup` block: type, earned stage, ladder rungs, five metric groups and the YC count. The Mac
  app decodes it as is and computes nothing. An absent or null block reads "The startup facts are not available for this product.". It adds no sidebar destination:
  the block sits on the product page, and the stage sits beside each product on Products, which leads with the focus product
  (`focus` of `teyla startup --json`; the full app reads it, the store build does not).
- The YC sheet opens from the product page of a venture or unset-type product. The full app reads
  `teyla startup yc <id> --json` and writes `teyla startup yc -- answer <id> <box> <text>`. Answers are customer text: they stay
  in the sheet and in `~/.teyla/startup/`, never in `state` and never on the relay. The store build shows the count only.

## Limits every section keeps

- Teyla publishes only what the owner approved, and it never sends a DM or cold email by itself:
  platforms ban automated DMs, likes and follows, and cold-email law varies by country.
- Anything that starts a charge needs the owner's explicit yes, with the price.
- A new network call needs a row in `docs/PRIVACY.md`.
- The phone's snapshot stays small: `compact()` per section, and no quote or draft in it unless asked for.
