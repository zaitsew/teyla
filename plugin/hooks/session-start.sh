#!/bin/sh
# SessionStart: one or two lines of orientation, never a failure.
#
# - If .claude/rules/*.md exist in the current repo, print how many.
# - Print only what is NEW since the last session start: doctor and `teyla routines`
#   precompute ~/.teyla/banner.items (key<TAB>text per thing that needs a human); the
#   keys shown last time are in ~/.teyla/banner.seen. One awk call prints
#   "teyla: new — …; N known (teyla doctor)", or nothing when nothing is new. The old
#   one-liner (~/.teyla/doctor.summary) showed on 44 of 44 starts with the same items
#   for 13 days and stopped being read. Without banner.items (a CLI older than this
#   hook) the summary is printed as before.
# - If ~/.teyla/load.alert is under 5 minutes old (`teyla guard tick`, run every minute by the
#   optional load agent, keeps it while the machine is CRITICAL), print its first line FIRST:
#   "teyla: machine CRITICAL since 20:21 — swap …. Do not start builds or boot simulators; run
#   teyla load." An older file is ignored: a dead agent must not cry wolf.
# - If a drive that heavy paths link into is not attached (~/.teyla/volumes.list, written by `teyla doctor`),
#   print one informational line, first: which drive, how many paths, and that Teyla switches them to an
#   internal fallback (never mkdir them yourself). No file, no line.
# - If ~/.teyla/spend.alert exists (the daily `teyla spend --alert` writes the current spend
#   alerts there and removes the file when there are none), print its first line and how many
#   more: "teyla: spend alert — …". One extra line at most.
# - If ~/.teyla/asks.count (written by `teyla asks`, which the daily routine and the background
#   refresh below run) is under 3 days old, print its first line: "teyla: 3 questions wait for
#   you — teyla asks". The hook reads one small file and scans nothing; at most once an hour it
#   starts `teyla asks --quiet` in the background (stamp: ~/.teyla/asks.stamp).
# - Once per weekly digest (~/.teyla/digest.md newer than ~/.teyla/digest.seen), print
#   its headline: the top action of the week and its command.
# - If ./docs/parity.toml exists (the parity gate, POLICY §14), print the one line `teyla parity status --line`
#   gives: which secondary platforms are closed or open and how far behind they are.
# - If ./teyla.toml names a product and the daily routine left a one-line routines
#   summary for it (~/.teyla/routines/<product>.line), print that line: "did it run?"
#   is then answered before the question is asked, and `teyla routines .` is named
#   for the fresh table.
# - If `teyla freshness` found that repo's README, a README image or its store text stale
#   (~/.teyla/freshness.problems, refreshed daily), print each finding, at most three, in every
#   session until it is fixed: the session working in the repo is the one that can fix it.
# - If ~/.teyla/intent/<product>.md exists for the session's cwd (`teyla intent`: the owner's
#   own long prompts, kept word for word), print one line with its path, entry count and latest
#   date, and tell the session to read it before planning. The product is worked out here in sh
#   exactly as `teyla.intent.product_for` does (worktree paths map to their repo); no transcript
#   is scanned and no Python started.
# - If Teyla was set up here (~/.teyla/config.toml exists) and no update check happened in the last day
#   and `teyla` can be found — on PATH,
#   or at ~/.local/bin/teyla (uv tool / pipx), since a GUI app inherits no shell PATH —
#   start one in the background, followed by `teyla routine catch-up`, which runs the
#   daily or weekly launchd job if the Mac was off at its minute (launchd skips those).
#   teyla itself applies ~/.teyla/config.toml [env] (SSL_CERT_FILE, a proxy) at startup,
#   so this needs no shell rc either. This is the auto-update path on machines where
#   launchd agents cannot be installed (a managed laptop): every session start becomes
#   a chance to notice a new release. The next session shows the result.
# - If ~/.codex/AGENTS.md or ~/.grok/AGENTS.md is the text `teyla policy sync` generates
#   (POLICY.md + the owner's rules from ~/.claude/CLAUDE.md: Codex cannot import a file) and
#   CLAUDE.md or POLICY.md is newer than it, start `teyla policy sync --quiet` in the
#   background: an edit to the merge list reaches Codex by the next session, not by the next
#   update. Two `-nt` tests per file; sync is offline, so safe mode runs it too.
# - In --codex mode, print the project's memory index: Claude Code keeps per-project memory
#   in ~/.claude/projects/<key>/memory/ (<key>: the main checkout's absolute path, every / and
#   . made -), and the generated AGENTS.md tells Codex to read and add to the same directory.
#   The first 40 lines of its MEMORY.md, at most ~4 KB, only when it exists.
# - Safe mode (`[safe] enabled = true` in ~/.teyla/config.toml, or TEYLA_SAFE=1): no update
#   check at all — only doctor and catch-up, which are offline in safe mode — and the
#   once-a-day test uses doctor.json's age, since update-check.json is never refreshed then.
#
# Every failure here is silently swallowed and exit 0 always wins: a broken
# hook must never break someone's session start.
#
# One script for every harness; the argument says which caller it is, because the
# harnesses differ in how the orientation lines reach the model:
#
#   (none)            Claude Code SessionStart, Cursor sessionStart, Grok SessionStart,
#                     Hermes on_session_start. Plain stdout. Claude Code injects it into the
#                     model's context; the other three ignore it (see docs/HARNESSES.md).
#   --codex           Codex SessionStart (~/.codex/hooks.json). Codex also injects plain
#                     stdout, as a developer message tagged `hooks.additional_context`
#                     (verified with `codex exec` 0.153.4 and 0.158.0-alpha.2.1). The JSON payload on stdin names `transcript_path`; a
#                     rollout whose session_meta says `"originator":"codex_exec"` is a
#                     `codex exec` batch run (a script wrote its prompt): it gets nothing,
#                     neither the lines (no person reads them) nor the background check
#                     (most Codex sessions are batch).
#   --context-json    Hermes pre_llm_call. Hermes ignores what on_session_start prints, but
#                     injects `{"context": "..."}` from a pre_llm_call shell hook into the
#                     user message (hermes-agent 0.20.4 agent/shell_hooks.py
#                     `_parse_response`; website/docs/user-guide/features/hooks.md). It
#                     fires every turn, so this mode prints only when the payload says
#                     `"is_first_turn": true`, and prints only the orientation: the
#                     background update/catch-up is on_session_start's job, and two
#                     starters racing on one stale stamp would run two updates.
#
# Only --codex and --context-json read stdin: the other callers may leave it open, and a
# `cat` waiting on it would outlive the 5-second hook timeout.

mode="${1:-}"
payload=""
if [ "$mode" = "--codex" ] || [ "$mode" = "--context-json" ]; then
  payload=$(cat 2>/dev/null)
fi

if [ "$mode" = "--context-json" ]; then
  case "$payload" in
    *'"is_first_turn": true'*|*'"is_first_turn":true'*) ;;
    *) exit 0 ;;
  esac
fi

if [ "$mode" = "--codex" ]; then
  transcript=$(printf '%s' "$payload" | sed -n 's/.*"transcript_path" *: *"\([^"]*\)".*/\1/p' 2>/dev/null)
  if [ -n "$transcript" ] && [ -f "$transcript" ] && head -c 8192 "$transcript" 2>/dev/null | grep -q '"originator" *: *"codex_exec"'; then
    exit 0
  fi
fi

orientation() {
  volumes_line
  load_alert="$HOME/.teyla/load.alert"
  if [ -s "$load_alert" ] && [ -n "$(find "$load_alert" -mmin -5 2>/dev/null)" ]; then
    line=$(head -n 1 "$load_alert" 2>/dev/null)
    [ -n "$line" ] && echo "teyla: ${line}"
  fi
  if [ -d ".claude/rules" ]; then
    count=$(find ".claude/rules" -maxdepth 1 -type f -name '*.md' 2>/dev/null | wc -l | tr -d ' ')
    if [ -n "$count" ] && [ "$count" -gt 0 ] 2>/dev/null; then
      echo "teyla: ${count} rule file(s) in .claude/rules/"
    fi
  fi
  summary="$HOME/.teyla/doctor.summary"
  items="$HOME/.teyla/banner.items"
  seen="$HOME/.teyla/banner.seen"
  if [ -f "$items" ]; then
    [ -f "$seen" ] || : > "$seen"
    awk -F '\t' 'FILENAME == ARGV[1] { s[$1] = 1; next }
      ($1 in s) { k++; next }
      { n++; if (n <= 3) t = t (n > 1 ? "; " : "") $2 }
      END { if (n) { l = "teyla: new — " t; if (n > 3) l = l " (+" n - 3 " more)"; if (k) l = l "; " k " known"; print l " (teyla doctor)" } }' "$seen" "$items"
    cut -f1 "$items" > "$seen.tmp" && mv "$seen.tmp" "$seen"
  elif [ -s "$summary" ]; then
    line=$(head -n 1 "$summary" 2>/dev/null)
    [ -n "$line" ] && echo "$line"
  fi
  # `teyla spend --alert` (daily) leaves its current alerts here, one per line, and removes the
  # file when there are none: show the first and count the rest. Not shown once it is a day and
  # a half old (the daily job has not run since, so it no longer says what is true).
  alert="$HOME/.teyla/spend.alert"
  if [ -s "$alert" ] && [ -n "$(find "$alert" -mmin -2160 2>/dev/null)" ]; then
    line=$(head -n 1 "$alert" 2>/dev/null)
    n=$(wc -l < "$alert" 2>/dev/null | tr -d ' ')
    more=""
    [ "${n:-1}" -gt 1 ] 2>/dev/null && more=" (+$((n - 1)) more)"
    [ -n "$line" ] && echo "teyla: spend alert — ${line}${more}"
  fi
  asks="$HOME/.teyla/asks.count"
  if [ -s "$asks" ] && [ -n "$(find "$asks" -mmin -4320 2>/dev/null)" ]; then
    line=$(head -n 1 "$asks" 2>/dev/null)
    [ -n "$line" ] && echo "teyla: ${line}"
  fi
  digest="$HOME/.teyla/digest.md"
  if [ -s "$digest" ] && { [ ! -f "$HOME/.teyla/digest.seen" ] || [ "$digest" -nt "$HOME/.teyla/digest.seen" ]; }; then
    head -n 1 "$digest"
    touch "$HOME/.teyla/digest.seen"
  fi
  if [ -f "teyla.toml" ]; then
    product=$(sed -n 's/^name *= *"\([^"]*\)".*/\1/p' teyla.toml 2>/dev/null | head -n 1)
    if [ -n "$product" ] && [ -s "$HOME/.teyla/routines/$product.line" ]; then
      echo "teyla: $(head -n 1 "$HOME/.teyla/routines/$product.line")"
    fi
    # The parity gate (docs/parity.toml): one line per repo with a ledger, from `teyla parity status --line`.
    if [ -f "docs/parity.toml" ]; then
      pbin=""
      if command -v teyla >/dev/null 2>&1; then pbin=teyla; elif [ -x "$HOME/.local/bin/teyla" ]; then pbin="$HOME/.local/bin/teyla"; fi
      [ -n "$pbin" ] && "$pbin" parity status --line 2>/dev/null | head -n 1
    fi
    # This repo's stale README, README image or store text (`teyla freshness`, refreshed daily). Shown in
    # every session until it is fixed: the session working in the repo is the one that can fix it.
    fresh="$HOME/.teyla/freshness.problems"
    if [ -n "$product" ] && [ -s "$fresh" ]; then
      awk -F '\t' -v p="freshness|$product|" 'index($1, p) == 1 { print "teyla: stale, fix it in this session: " $2 }' \
        "$fresh" 2>/dev/null | head -n 3
    fi
  fi
  intent_line
}

# A drive a heavy path (simulators, DerivedData, Android SDK, Gradle caches) is a symlink into, when it is not
# attached. `teyla doctor` and `teyla storage` write ~/.teyla/volumes.list, one `<volume><TAB><path><TAB><state>`
# line per such path; state is dangling (builds are refused: the fallback is off), switchable (the next build
# switches it to Teyla's internal fallback), fallback (already switched; the path works) or replaced. Whether the
# path is reachable is tested here, live, so a stale file never reports a drive that is back. Nothing is printed
# when no file exists (a machine with no drive) or the drive is attached. An absent drive is a normal state for a
# laptop that leaves the desk: the line informs, it does not stop anything.
volumes_line() {
  list="${TEYLA_HOME:-$HOME/.teyla}/volumes.list"
  [ -s "$list" ] || return 0
  tab=$(printf '\t')
  missing=$(while IFS="$tab" read -r vol path state; do
    [ -n "$vol" ] && [ -n "$path" ] || continue
    case "$state" in
      (replaced|fallback) [ -d "$vol" ] || printf '%s\t%s\n' "$state" "$vol" ;;
      (*) [ -e "$path" ] || printf '%s\t%s\n' "$state" "$vol" ;;
    esac
  done < "$list" 2>/dev/null)
  [ -n "$missing" ] || return 0
  printf '%s\n' "$missing" | sort | uniq -c | while IFS="$tab" read -r head vol; do
    set -- $head; n=$1; state=$2
    case "$state" in
      fallback) echo "teyla: $vol is not attached; $n path(s) (simulators, DerivedData, Android SDK or Gradle caches) use Teyla's internal fallback in ~/.teyla/fallback and switch back when the drive returns. Never mkdir those folders yourself." ;;
      switchable) echo "teyla: $vol is not attached; $n path(s) point into it (simulators, DerivedData, Android SDK or Gradle caches). The next build, or \`teyla storage fallback --apply\`, switches them to an internal fallback. Never mkdir those folders yourself." ;;
      *) echo "teyla: $vol is not attached; $n path(s) point into it (simulators, DerivedData, Android SDK or Gradle caches). Do not recreate these paths on the internal disk; builds that need them are refused until the drive is back." ;;
    esac
  done
}

# The owner's own words for the session's product, when `teyla intent` kept any.
intent_line() {
  dir=$(printf '%s' "$payload" | sed -n 's/.*"cwd" *: *"\([^"]*\)".*/\1/p' 2>/dev/null)
  [ -n "$dir" ] && [ -d "$dir" ] || dir="$PWD"
  case "$dir" in
    */.claude/worktrees/*) name=$(basename "${dir%%/.claude/worktrees/*}") ;;
    */.worktrees/*) rest="${dir#*/.worktrees/}"; name="${rest%%/*}" ;;
    *)
      d="$dir"
      while [ -n "$d" ] && [ "$d" != "/" ] && [ ! -e "$d/.git" ]; do d=$(dirname "$d"); done
      if [ -f "$d/.git" ]; then  # a worktree elsewhere: its .git file names the main checkout's git dir
        g=$(sed -n 's/^gitdir: *//p' "$d/.git" 2>/dev/null | head -n 1)
        case "$g" in */.git/worktrees/*) d="${g%%/.git/worktrees/*}" ;; esac
      fi
      if [ -e "$d/.git" ]; then name=$(basename "$d"); else name=general; fi ;;
  esac
  name=$(printf '%s' "$name" | tr -cs 'A-Za-z0-9._-' '-' | sed 's/^[-.]*//; s/[-.]*$//')
  [ -n "$name" ] || name=misc
  file="${TEYLA_HOME:-$HOME/.teyla}/intent/$name.md"
  [ -s "$file" ] || return 0
  heads=$(grep '^## [0-9-]\{10\} [0-9:]\{5\} ' "$file" 2>/dev/null)
  [ -n "$heads" ] || return 0
  n=$(printf '%s\n' "$heads" | wc -l | tr -d ' ')
  latest=$(printf '%s\n' "$heads" | sed -n 's/^## \([0-9-]\{10\}\) .*/\1/p' | sort | tail -n 1)
  echo "Owner's own words for $name: $file ($n entries, latest $latest). Read them before planning; quote the sentences a plan serves.$(owed_clause "$name" "$n")"
}

# What is still owed on those words, as a clause on the same line (a second line on every start
# stops being read): from the table `teyla intent audit|mark|load` rewrites (product, audited
# entries, open, partial, epoch of the oldest owed entry). No row: never audited. Nothing owed: nothing.
owed_clause() {
  cov="${TEYLA_HOME:-$HOME/.teyla}/intent/.coverage.tsv"
  row=""
  [ -s "$cov" ] && row=$(awk -F '\t' -v p="$1" '$1 == p { print; exit }' "$cov" 2>/dev/null)
  if [ -z "$row" ]; then
    printf ' None audited for delivery yet: `teyla intent audit %s`.' "$1"
    return 0
  fi
  audited=$(printf '%s' "$row" | cut -f2); open=$(printf '%s' "$row" | cut -f3)
  partial=$(printf '%s' "$row" | cut -f4); since=$(printf '%s' "$row" | cut -f5)
  case "$audited$open$partial$since" in *[!0-9]*) return 0 ;; esac
  left=$(( $2 - audited )); [ "$left" -ge 0 ] || left=0
  [ $(( open + partial + left )) -gt 0 ] || return 0
  msg=" Owed requests: $open open"
  [ "$partial" -gt 0 ] && msg="$msg, $partial partial"
  if [ "$since" -gt 0 ]; then
    days=$(( ( $(date +%s) - since ) / 86400 ))
    msg="$msg, oldest $days days"
  fi
  [ "$left" -gt 0 ] && msg="$msg; entries not audited: $left"
  printf '%s (`teyla intent audit %s --open`).' "$msg" "$1"
}

# Claude Code's project-memory directory for the session's repo: the main checkout for a
# worktree (the parent of the common git dir), else the directory itself.
memory_index() {
  dir=$(printf '%s' "$payload" | sed -n 's/.*"cwd" *: *"\([^"]*\)".*/\1/p' 2>/dev/null)
  [ -n "$dir" ] && [ -d "$dir" ] || dir="$PWD"
  common=""
  # /usr/bin/git on a Mac without the developer tools pops an install dialog instead of running.
  if command -v git >/dev/null 2>&1 &&
     { [ "$(command -v git)" != /usr/bin/git ] || [ "$(uname)" != Darwin ] || xcode-select -p >/dev/null 2>&1; }; then
    common=$(git -C "$dir" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) ||
      common=$(cd "$dir" && c=$(git rev-parse --git-common-dir 2>/dev/null) && cd "$c" && pwd -P)  # git < 2.31
  fi
  if [ -n "$common" ]; then
    root=$(dirname "$common")
  else
    root="$dir"
  fi
  key=$(printf '%s' "$root" | tr '/.' '--')
  mem="$HOME/.claude/projects/$key/memory"
  if [ -f "$mem/MEMORY.md" ]; then
    echo "teyla: project memory (shared with Claude Code): $mem"
    printf '%s\n' "$(head -n 40 "$mem/MEMORY.md" | head -c 4000)"
  fi
}

if [ "$mode" = "--context-json" ]; then
  text=$(orientation 2>/dev/null)
  if [ -n "$text" ]; then
    # JSON-escape in sh: \ and " escaped, one \n per line, tabs and other control characters
    # turned into spaces.
    esc=$(printf '%s' "$text" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/$/\\n/' \
      | tr '\000-\011\013-\037' ' ' | tr -d '\n')
    printf '{"context": "%s"}\n' "${esc%\\n}"
  fi
  exit 0
fi

{
  orientation
  [ "$mode" = "--codex" ] && memory_index
  stamp="$HOME/.teyla/update-check.json"
  teyla_bin=""
  if command -v teyla >/dev/null 2>&1; then
    teyla_bin="teyla"
  elif [ -x "$HOME/.local/bin/teyla" ]; then
    teyla_bin="$HOME/.local/bin/teyla"
  fi
  if [ -z "$teyla_bin" ] && [ -f "$HOME/.teyla/config.toml" ]; then
    # Teyla was set up here (config exists) but no binary answers: a failed
    # `uv tool install --force` removes the old tool before building the new one.
    echo "teyla: no \`teyla\` binary found although ~/.teyla/config.toml exists — reinstall: uv tool install --force --python 3.12 git+https://github.com/zaitsew/teyla (or pipx)"
  fi
  safe=""
  case "$TEYLA_SAFE" in 1|true|TRUE|True|yes|on) safe=1 ;; esac
  if [ -z "$safe" ] && [ -n "$TEYLA_SAFE" ]; then
    # Fail closed, as config.safe_mode() does: only an explicit false word leaves it off.
    case "$TEYLA_SAFE" in 0|false|FALSE|False|no|off) ;; *) safe=1 ;; esac
  fi
  if [ -z "$safe" ] && [ -f "$HOME/.teyla/config.toml" ]; then
    val=$(sed -n '/^\[safe\]/,/^\[/p' "$HOME/.teyla/config.toml" 2>/dev/null | sed -n 's/^enabled *= *//p' | head -n 1 | tr -d '" \r' | tr 'A-Z' 'a-z')
    case "$val" in ""|false|0|no|off) ;; *) safe=1 ;; esac
  fi
  # Background work (update check, doctor, routine catch-up, asks, policy sync) starts only on a
  # machine where Teyla was set up on purpose: ~/.teyla/config.toml is written by `teyla policy
  # init` and `teyla config set`, never by installing the CLI or the plugin. Without it a
  # plugin install starts nothing: `routine catch-up` can write launchd agents and `update
  # --check` reaches api.github.com, and neither may happen before the owner asked for Teyla.
  if [ -n "$teyla_bin" ] && [ -f "$HOME/.teyla/config.toml" ]; then
    # The generated file is stale when a source is newer: POLICY.md, CLAUDE.md, or a file
    # CLAUDE.md pulls in with an `@~/...` line (Codex review, P2). A symlink still
    # pointing at POLICY.md is stale once CLAUDE.md changes after the last sync — it may have
    # gained rules — so the sync stamp, not the link, is compared then.
    sources="$HOME/.agents/POLICY.md $HOME/.claude/CLAUDE.md"
    if [ -f "$HOME/.claude/CLAUDE.md" ]; then
      for imp in $(sed -n 's#^@~/\([^ ]*\)[[:space:]]*$#\1#p' "$HOME/.claude/CLAUDE.md" 2>/dev/null); do
        sources="$sources $HOME/$imp"
      done
    fi
    sync_stamp="$HOME/.teyla/policy-sync.stamp"
    for agents in "$HOME/.codex/AGENTS.md" "$HOME/.grok/AGENTS.md"; do
      stale=""
      if [ -L "$agents" ]; then
        [ -f "$HOME/.claude/CLAUDE.md" ] && { [ ! -f "$sync_stamp" ] || [ "$HOME/.claude/CLAUDE.md" -nt "$sync_stamp" ]; } && stale=1
      elif [ -f "$agents" ] && head -n 1 "$agents" | grep -q '^<!-- generated by teyla policy sync'; then
        for src in $sources; do [ "$src" -nt "$agents" ] && stale=1; done
      fi
      if [ -n "$stale" ]; then
        mkdir -p "$HOME/.teyla" && touch "$sync_stamp"
        (nohup "$teyla_bin" policy sync --quiet >/dev/null 2>&1 &)
        break
      fi
    done
    # `teyla asks --quiet` refreshes ~/.teyla/asks.count (the line orientation() prints). At most
    # hourly; when the daily chain below starts it rides on the end of that chain instead of racing it.
    asks_stamp="$HOME/.teyla/asks.stamp"
    asks_due=""
    if [ ! -f "$asks_stamp" ] || [ -n "$(find "$asks_stamp" -mmin +60 2>/dev/null)" ]; then
      asks_due=1
      mkdir -p "$HOME/.teyla" && touch "$asks_stamp"
    fi
    asks_tail=""
    [ -n "$asks_due" ] && asks_tail="; nice \"$teyla_bin\" asks --quiet >/dev/null 2>&1"
    chained=""
    if [ -n "$safe" ]; then
      stamp="$HOME/.teyla/doctor.json"
      if [ ! -f "$stamp" ] || [ -n "$(find "$stamp" -mmin +1440 2>/dev/null)" ]; then
        chained=1
        (nohup sh -c "\"$teyla_bin\" doctor --quiet >/dev/null 2>&1; nice \"$teyla_bin\" routine catch-up --quiet >/dev/null 2>&1$asks_tail" >/dev/null 2>&1 &)
      fi
    elif [ ! -f "$stamp" ] || [ -n "$(find "$stamp" -mmin +1440 2>/dev/null)" ]; then
      chained=1
      (nohup sh -c "\"$teyla_bin\" update --check --quiet >/dev/null 2>&1; \"$teyla_bin\" doctor --quiet >/dev/null 2>&1; nice \"$teyla_bin\" routine catch-up --quiet >/dev/null 2>&1$asks_tail" >/dev/null 2>&1 &)
    fi
    if [ -n "$asks_due" ] && [ -z "$chained" ]; then
      (nohup nice "$teyla_bin" asks --quiet >/dev/null 2>&1 &)
    fi
  fi
} 2>/dev/null

exit 0
