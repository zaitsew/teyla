#!/bin/sh
# PreToolUse (Bash): refuse a heavy shell command while the machine is already drowning.
#
# On 2026-10-09 a 24 GB Mac kernel-panicked while many agent sessions each booted simulators
# and ran xcodebuilds in parallel (swap 11+ GB, load average 500+). Each agent saw only its own
# task. This hook is the admission control: a command that starts heavy work (a build, a booted
# simulator, a headless agent lane) is first put to `teyla load --admit KIND`, which looks at
# the whole machine. Refused -> exit 2 and the refusal on stderr, which the harness shows to the
# model; the model is told what to do instead (reuse a booted simulator, `teyla load --wait`).
#
# THIS HOOK FAILS OPEN, unlike pre-tool-use.sh. The kill switch must never become "the hook
# broke, so the tool ran", because that hook is a safety control. This one is a courtesy to the
# machine: a guard that blocks real work because of its own bug (teyla missing, an older CLI
# without --admit, a python crash, a slow `ps`) gets uninstalled, and then nothing guards the
# machine at all. So every outcome except an explicit "teyla guard: ... refused" is exit 0.
# The only fail-closed control is ~/.teyla/KILL, in pre-tool-use.sh.
#
# Cost. It runs before EVERY Bash call, so the ordinary path is pure sh: TEYLA_GUARD=0 and a
# coarse `case` over the raw JSON after the command key, no process started except the one that
# reads stdin. Only a payload whose command mentions a heavy tool pays for one awk (to extract and classify the command),
# and only a command that really is heavy pays for the config read and `teyla`.
#
# What is heavy. The command is split at ; & | ( ` { $( and newlines, each segment loses its
# wrappers (VAR=1, env, time, sudo, nice, xcrun, if/then/do) and the first word decides, so
# `cd x && xcodebuild -scheme A test` is a build, `git commit -m "xcodebuild"` and
# `grep xcodebuild log` are not. Separators inside single or double quotes do not split
# (`git commit -m 'fix; xcodebuild test'` is one harmless segment); the quoted script of
# `sh -c` / `bash -c` is classified the same way, recursively. The body of a here-document is
# text, not commands: it is dropped before the split (2026-10-30: a `git commit -F - <<'EOF'`
# whose message said "simctl boot", then "xcodebuild", was refused as a sim and as a build).
# Except a body a shell reads (`bash <<EOF`, `... <<EOF | sh`) and an unquoted body that
# substitutes ($( ) or a backtick): those run, so they are classified.
#   build  xcodebuild (not -list -showsdks -version -showBuildSettings -showdestinations -help),
#          swift|cargo|bazel with `build` or `test` among the args before any `--`,
#          gradle/gradlew with a task
#   sim    simctl boot|create|clone, and `simctl bootstatus ... -b` (which boots)
#   lane   codex exec, codex-lane, codex-review, claude-review, claude -p|--print, grok -p|--prompt
# A `simctl --set DIR` path rides along to `teyla load --admit sim --simset DIR`: a detached drive
# refuses a sim, except into a private device set under a worktree's build/ (volumes.simset_allowed).
# Not gated: simctl list|io|launch|install|spawn|shutdown|terminate|erase|delete (they free
# resources or use an already-booted device).
#
# Where. Each kind goes to `teyla load --admit KIND --cwd DIR`, DIR being the last `cd`/`pushd`
# target before it, joined to the payload's "cwd" (else the hook's own directory); empty when the
# hook cannot know it (`cd $VAR`, `cd -`). The settle lease does not hold the worktree that took it,
# so this is how `cd /wt-a && xcodebuild` and `cd /wt-b && xcodebuild` from one session dir differ.
#
# Skipped (exit 0): TEYLA_GUARD=0; `[guard] enabled = false` in ~/.teyla/config.toml; and a kind
# the command has already waited for: `teyla load --wait [--kind K]` (K defaults to build, as in
# the CLI) covers K only, for the heavy words after it, so `teyla load --wait --kind build &&
# xcrun simctl boot X` still puts `sim` to admission. The idiom for an agent:
#   teyla load --wait --kind build && xcodebuild ...
#
# Wrappers. Heavy work behind a wrapper is the same work: `eval "xcodebuild ..."` and `sh -c "eval ..."` (the
# arguments are a script), `... | xargs [opts] xcodebuild ...`, `find ... -exec xcodebuild ... \;` (also
# -execdir, -ok, -okdir), and `python3 -c` / `perl|ruby|node -e` code that CALLS a spawn API with a heavy
# command (subprocess.run with a list, os.system, execSync): the string literals of one call are joined and
# classified like a word list. A script that only prints the word is not heavy. Not seen: a name built at
# run time (`eval "$cmd"`, `xargs "$tool"`), and a python script read from a here-document or a file.
# `ssh`, `mosh` and `scp` are never admitted: the command runs on another machine, so the load of this Mac
# says nothing about it. The host is not inspected (`ssh localhost xcodebuild` passes too).
#
# Timeout and cost. The classifier above takes about 10 ms. The decision is `teyla load --admit`: one
# sysctl and one ps, plus the start of Python. Measured 2026-11-20: 0.86-1.03 s on an idle Mac (1.23 s
# under load), because `teyla` imported every command module to parse its arguments. `teyla load` now
# builds only its own parser: 0.23-0.28 s instead of 2.3-3.2 s on a Mac at load average 100. The hook is
# registered with a 15 s timeout in every harness. A timed-out hook is a non-blocking error in
# Claude Code (the call proceeds) and fail-open in Codex and Grok, so there is no need for a
# watchdog process here; sh has no portable timeout and a hand-rolled one is how orphans start.
#
#   (none)    Claude Code and Codex: refusal text on stderr, exit 2.
#   --grok    Grok shows only the first stderr line of an exit 2, so the whole refusal also goes
#             to stdout as {"decision":"deny","reason":...} (Grok honours it on any exit code).
#
# TEYLA_HOME overrides ~/.teyla (tests, second profiles).

mode="${1:-}"

[ "${TEYLA_GUARD:-}" = 0 ] && exit 0

payload=$(cat 2>/dev/null)

# Coarse screen, no process spawned. It looks only at what follows the first "command" key, so
# the transcript path (".claude/projects/...") and cwd that precede it never trigger it, and only
# a command that names one of these tools goes on to the exact classifier. False positives (a
# .swift file, a description that says "gradle") just cost that one awk. No trailing-space
# requirement: `cargo\tbuild` arrives as a JSON \t.
after=${payload#*\"command\"}
[ "$after" = "$payload" ] && exit 0
case "$after" in
    *xcodebuild*|*swift*|*gradle*|*cargo*|*bazel*|*simctl*|*codex*|*claude*|*grok*) ;;
    *) exit 0 ;;
esac

kinds=$(printf '%s' "$payload" | awk '
  function strip(s) { gsub(/^["\047(]+/, "", s); gsub(/["\047)]+$/, "", s); return s }
  function base(s) { sub(/^.*\//, "", s); return s }
  function unesc(s) {
    gsub(/\\\\/, "\001", s); gsub(/\\n/, "\n", s); gsub(/\\[tr]/, " ", s)
    gsub(/\\"/, "\"", s); gsub(/\\\//, "/", s); gsub(/\\u0026/, "\\&", s)
    gsub(/\\u003[cC]/, "<", s); gsub(/\\u003[eE]/, ">", s)
    gsub(/\001/, "\\", s)
    return s
  }
  function wrapper(b) {
    return b ~ /^(env|time|sudo|nice|nohup|exec|command|caffeinate|arch|builtin|setsid|stdbuf|timeout|xcrun|if|then|do|else|elif|while|until|!)$/
  }
  function isshell(b) { return b ~ /^(sh|bash|zsh|dash)$/ }
  # Split at ; & | ( ` { $( and (already) newlines, but only OUTSIDE single and double quotes:
  # `git commit -m "fix; xcodebuild"` is one segment, `echo "a;b" && xcodebuild test` is two.
  function qsplit(s, out,    n, i, len, ch, q, cur) {
    split("", out); n = 0; cur = ""; q = ""; len = length(s)
    for (i = 1; i <= len; i++) {
      ch = substr(s, i, 1)
      if (q != "") {
        cur = cur ch
        if (ch == "\\" && q == "\"") { cur = cur substr(s, i + 1, 1); i++ }
        else if (ch == q) q = ""
        continue
      }
      if (ch == "\\") { cur = cur ch substr(s, i + 1, 1); i++; continue }
      if (ch == "\"" || ch == "\047") { q = ch; cur = cur ch; continue }
      if (ch == "$" && substr(s, i + 1, 1) == "(") { out[++n] = cur; cur = ""; i++; continue }
      # `{` opens a group only before whitespace; `{}` (find -exec, xargs -I{}) and ${VAR} are words.
      if (ch == "{" && i < len && substr(s, i + 1, 1) !~ /^[ \t\n]$/) { cur = cur ch; continue }
      if (ch ~ /[;&|(`{\n]/) { out[++n] = cur; cur = ""; continue }
      cur = cur ch
    }
    out[++n] = cur
    return n
  }
  # The script of `sh -c SCRIPT`: the quoted string, unquoted (or the rest when it is bare).
  function script_of(r,    q, i, len, ch, nx, o) {
    sub(/^[ \t]+/, "", r); q = substr(r, 1, 1)
    if (q != "\"" && q != "\047") return r
    o = ""; len = length(r)
    for (i = 2; i <= len; i++) {
      ch = substr(r, i, 1)
      if (q == "\"" && ch == "\\") {
        nx = substr(r, i + 1, 1)
        if (nx == "\"" || nx == "\\" || nx == "$") { o = o nx; i++; continue }
        o = o ch; continue
      }
      if (ch == q) break
      o = o ch
    }
    return o
  }
  # The script of `eval A B C`: every argument, unquoted one by one and joined with spaces, as eval joins
  # them. (`eval "echo ready;" "xcodebuild test"` runs the second string too.)
  function all_args(r,    o, rest, q, i, len, ch, nx, arg, n) {
    o = ""; rest = r
    while (1) {
      sub(/^[ \t]+/, "", rest)
      if (rest == "") break
      q = substr(rest, 1, 1); len = length(rest); arg = ""
      if (q == "\"" || q == "\047") {
        for (i = 2; i <= len; i++) {
          ch = substr(rest, i, 1)
          if (q == "\"" && ch == "\\") {
            nx = substr(rest, i + 1, 1)
            if (nx == "\"" || nx == "\\" || nx == "$") { arg = arg nx; i++; continue }
            arg = arg ch; continue
          }
          if (ch == q) break
          arg = arg ch
        }
        rest = substr(rest, i + 1)
      } else {
        match(rest, /^[^ \t]+/); arg = substr(rest, 1, RLENGTH); rest = substr(rest, RLENGTH + 1)
      }
      o = o (o == "" ? "" : " ") arg
    }
    return o
  }
  # Where the heavy command runs: the last `cd`/`pushd` before it, joined to the session cwd. A
  # target the hook cannot know ($VAR, a backtick, `cd -`) is UNK, printed as an empty dir.
  function chdir(t) {
    if (curdir == UNK) return
    if (t == "") { curdir = "~"; return }
    if (t ~ /[$`]/ || t == "-") { curdir = UNK; return }
    if (t ~ /^[\/~]/) { curdir = t; return }
    curdir = (curdir == "" ? pcwd : curdir) "/" t
  }
  function emit(k, st,    d) {
    if (k in waited) return
    d = (curdir == "" ? pcwd : (curdir == UNK ? "" : curdir))
    if (st == "") st = "-"
    if (!((k, d, st) in seen)) { seen[k, d, st] = 1; print k "\t" st "\t" d }
  }
  # Is "build" or "test" the subcommand? Looked for among the args up to a `--`, not as the
  # first non-dash token, so `bazel --output_base /tmp/x build` and `cargo --config k=v test` count.
  function has_sub(a, na,    i) {
    for (i = 1; i <= na; i++) {
      if (a[i] == "--") return 0
      if (a[i] == "build" || a[i] == "test") return 1
    }
    return 0
  }
  # The text of a here-document is data (a commit message, a PR body), not commands: a `git commit -F -` whose
  # heredoc message says "simctl boot" runs no simulator. Drop each body and its terminator line; the line that
  # opens it stays. Quote state is tracked so `echo "a << b"` and `<<<` open nothing, and a `<<` inside a
  # double-quoted $( ) does (the usual `-m "$(cat <<EOF ... EOF)"`). A delimiter that is never found strips nothing.
  function strip_heredocs(s,    out, len, i, ch, nx, st, ns, pend, np, j, w, dq, tabs, lim, e, line, found, k, sub1, cur, rem) {
    out = ""; len = length(s); ns = 1; st[1] = "c"; np = 0
    for (i = 1; i <= len; i++) {
      ch = substr(s, i, 1); nx = substr(s, i + 1, 1)
      if (st[ns] == "s") { out = out ch; if (ch == "\047") ns--; continue }
      if (ch == "\\") { out = out ch nx; i++; continue }
      if (st[ns] == "d") {
        if (ch == "\"") { out = out ch; ns--; continue }
        if (ch == "$" && nx == "(") { out = out "$("; i++; st[++ns] = "c1"; continue }
        out = out ch; continue
      }
      # code context: "c" is the top level, "cN" is inside a $( ) at paren depth N
      if (ch == "\047") { out = out ch; st[++ns] = "s"; continue }
      if (ch == "\"") { out = out ch; st[++ns] = "d"; continue }
      if (ns > 1) {
        if (ch == "(") { st[ns] = "c" (substr(st[ns], 2) + 1) }
        else if (ch == ")") {
          if (substr(st[ns], 2) + 0 <= 1) { out = out ch; ns--; continue }
          st[ns] = "c" (substr(st[ns], 2) - 1)
        }
      }
      if (ch == "<" && nx == "<" && substr(s, i + 2, 1) != "<" && substr(s, i - 1, 1) != "<") {
        j = i + 2; tabs = 0
        if (substr(s, j, 1) == "-") { tabs = 1; j++ }
        while (substr(s, j, 1) == " " || substr(s, j, 1) == "\t") j++
        w = ""; dq = substr(s, j, 1)
        if (dq == "\047" || dq == "\"") {
          j++
          while (j <= len && substr(s, j, 1) != dq) { w = w substr(s, j, 1); j++ }
          j++
        } else {
          if (dq == "\\") j++
          while (j <= len && substr(s, j, 1) !~ /[ \t\n;&|()<>\047"]/) { w = w substr(s, j, 1); j++ }
        }
        if (w != "") {
          # A body that a shell reads is script, not text: `bash <<EOF`, `cat <<EOF | sh`. So is an unquoted
          # body that substitutes ($( ) or a backtick). Those stay in the text and are classified.
          cur = out; sub(/^.*\n/, "", cur)
          rem = substr(s, j, index(substr(s, j) "\n", "\n") - 1)
          pend[++np] = w; pt[np] = tabs
          pk[np] = (cur ~ /(^|[ \t;&|(\/])(sh|bash|zsh|dash)([ \t]+-[^ \t]*)*[ \t]*$/ || rem ~ /\|[ \t]*([A-Za-z]+[ \t]+)?([^ \t]*\/)?(sh|bash|zsh|dash)([ \t]|$)/)
          pu[np] = (dq != "\047" && dq != "\"" && dq != "\\")
          out = out substr(s, i, j - i); i = j - 1; continue
        }
      }
      if (ch == "\n" && np > 0) {
        out = out ch; i++
        for (k = 1; k <= np; k++) {
          lim = pend[k]; found = 0; e = i
          while (e <= len) {
            sub1 = index(substr(s, e), "\n")
            line = (sub1 ? substr(s, e, sub1 - 1) : substr(s, e))
            if (pt[k]) sub(/^[ \t]+/, "", line)       # <<- strips tabs (unesc has already turned a JSON \t into a space)
            e = e + (sub1 ? sub1 : length(line) + 1)
            if (line == lim) { found = 1; break }
          }
          if (found && !pk[k] && !(pu[k] && substr(s, i, e - i) ~ /\$\(|`/)) i = e
        }
        np = 0; i--
        continue
      }
      out = out ch
    }
    return out
  }
  # The code of `python3 -c CODE` / `perl|ruby|node -e CODE`, left in icode. Returns 1 when c is such an interpreter.
  function interp_code(b, tok, p, m,    i, want, k) {
    if (b ~ /^python[0-9.]*$/) want = "c"
    else if (b ~ /^(perl|ruby|node|nodejs)$/) want = "e"
    else return 0
    icode = ""
    for (i = p + 1; i <= m; i++) {
      if (tok[i] ~ ("^-[A-Za-z]*" want "$")) {
        for (k = i + 1; k <= m; k++) icode = icode (icode == "" ? "" : " ") tok[k]
        return 1
      }
    }
    return 1
  }
  # What a spawn call in interpreter code would run. Only code that CALLS a spawn API counts
  # (subprocess.run(, os.system(, execSync(, system(, Popen(), so a script that only prints the word runs
  # nothing. Each run of string literals separated only by commas and spaces (a list
  # of names, or the one string of os.system) is joined into a command and
  # classified like a word list. A name built at run time cannot be seen.
  function spawn_literals(code, depth,    len, i, ch, q, lit, cmd, gap) {
    if (code !~ /(subprocess\.[A-Za-z_]+|os\.(system|popen|exec[a-z]*|spawn[a-z]*)|Popen|check_call|check_output|[Ee]xec(Sync|File|FileSync)?|[Ss]pawn(Sync)?|system|popen)[ \t]*\(/) return
    len = length(code); cmd = ""; gap = ""; q = ""
    for (i = 1; i <= len; i++) {
      ch = substr(code, i, 1)
      if (q != "") {
        if (ch == "\\") { lit = lit substr(code, i + 1, 1); i++; continue }
        if (ch == q) { cmd = cmd (cmd == "" ? "" : " ") lit; q = ""; gap = ""; continue }
        lit = lit ch; continue
      }
      if (ch == "\"" || ch == "\047") {
        if (cmd != "" && gap ~ /[^ \t\n,]/) { run(cmd, depth + 1); cmd = "" }
        q = ch; lit = ""; continue
      }
      gap = gap ch
    }
    if (cmd != "") run(cmd, depth + 1)
  }
  function run(script, depth,    segs, n, i) {
    n = qsplit(strip_heredocs(script), segs)
    for (i = 1; i <= n; i++) classify(segs[i], depth)
  }
  # Classify one segment and emit its kind (nothing when it is not heavy).
  function classify(seg, depth,    nt, raw, tok, m, k, p, t, b, c, a, na, i, a1, tasks, rest, hasw, kw, cw, saved, kk) {
    nt = split(seg, raw, /[ \t]+/); m = 0
    for (k = 1; k <= nt; k++) if (raw[k] != "") tok[++m] = raw[k]
    p = 1
    while (p <= m) {
      t = strip(tok[p]); b = base(t)
      if (t ~ /^[A-Za-z_][A-Za-z0-9_]*=/) { p++; continue }
      if (wrapper(b)) {
        p++
        while (p <= m && (tok[p] ~ /^-/ || tok[p] ~ /^[0-9.]+[smhd]?$/ || tok[p] ~ /^[A-Za-z_][A-Za-z0-9_]*=/)) {
          if (tok[p] ~ /^-?-(sdk|toolchain|u|g|n)$/) p++
          p++
        }
        continue
      }
      if (isshell(b) && p < m && strip(tok[p + 1]) ~ /^-[A-Za-z]*c$/) {
        rest = ""
        for (i = p + 2; i <= m; i++) rest = rest (rest == "" ? "" : " ") tok[i]
        saved = curdir                    # a cd inside the child shell does not move this one
        if (depth < 4) run(script_of(rest), depth + 1)
        curdir = saved
        return
      }
      if (isshell(b) && p < m && strip(tok[p + 1]) !~ /^-/) { p++; t = strip(tok[p]); b = base(t) }
      break
    }
    if (p > m) return
    c = base(strip(tok[p])); na = 0
    for (i = p + 1; i <= m; i++) a[++na] = strip(tok[i])
    a1 = ""; simset = ""
    for (i = 1; i <= na; i++) {
      if (a[i] == "--set" && i < na && c == "simctl") simset = a[i + 1]
      if (a[i] == "--set" || a[i] == "--sdk" || a[i] == "-sdk") { i++; continue }
      if (a[i] ~ /^-/ || a[i] ~ /^\+/) continue
      a1 = a[i]; break
    }
    # ssh runs its command on ANOTHER machine: that is not the load of this Mac, so it is not admitted here.
    # (The host is not inspected: `ssh localhost xcodebuild` passes too.)
    # (Nothing is emitted for it: it is not in the list of heavy tools below.)
    # `eval "xcodebuild ..."`: the arguments are a script, like sh -c.
    if (c == "eval") {
      rest = ""
      for (i = p + 1; i <= m; i++) rest = rest (rest == "" ? "" : " ") tok[i]
      saved = curdir
      if (depth < 4) run(all_args(rest), depth + 1)
      curdir = saved
      return
    }
    # `... | xargs [opts] CMD ...`: CMD runs once per batch of input.
    if (c == "xargs") {
      i = p + 1
      while (i <= m && tok[i] ~ /^-/) { if (tok[i] ~ /^-[IJLnPsEdaRS]$/) i++; i++ }
      rest = ""
      for (; i <= m; i++) rest = rest (rest == "" ? "" : " ") tok[i]
      if (rest != "" && depth < 4) classify(rest, depth + 1)
      return
    }
    # `find ... -exec CMD ... \;` (also -execdir, -ok, -okdir; ended by ; or +).
    if (c == "find") {
      for (i = 1; i <= na; i++) {
        if (a[i] ~ /^-(exec|execdir|ok|okdir)$/) {
          rest = ""
          for (kk = i + 1; kk <= na && a[kk] != ";" && a[kk] != "\\;" && a[kk] != "+"; kk++) rest = rest (rest == "" ? "" : " ") tok[p + kk]
          if (rest != "" && depth < 4) classify(rest, depth + 1)
          i = kk
        }
      }
      return
    }
    # python3 -c with a subprocess.run call whose list names xcodebuild
    if (interp_code(c, tok, p, m)) { if (depth < 4) spawn_literals(script_of(icode), depth); return }
    if (c == "cd" || c == "pushd") {
      rest = ""
      for (i = p + 1; i <= m; i++) rest = rest (rest == "" ? "" : " ") tok[i]
      sub(/^-[LPe@]+[ \t]+/, "", rest); sub(/^--[ \t]+/, "", rest)
      if (rest ~ /^["\047]/) chdir(script_of(rest))
      else { split(rest, cw, /[ \t]+/); chdir(cw[1]) }
      return
    }
    # `teyla load --wait [--kind K]` (K defaults to build, as in the CLI) covers K, for what follows.
    if (c == "teyla") {
      if (a1 != "load") return
      hasw = 0; kw = "build"
      for (i = 1; i <= na; i++) {
        if (a[i] == "--wait") hasw = 1
        if (a[i] == "--kind" && i < na) kw = a[i + 1]
        if (a[i] ~ /^--kind=/) kw = substr(a[i], 8)
      }
      if (hasw && (kw == "build" || kw == "sim" || kw == "lane")) waited[kw] = 1
      return
    }
    if (c == "xcodebuild") {
      for (i = 1; i <= na; i++)
        if (a[i] ~ /^-(list|showsdks|version|showBuildSettings|showBuildSettingsForIndex|showdestinations|help|usage|h|checkFirstLaunchStatus|runFirstLaunch|license)$/) return
      emit("build"); return
    }
    if (c == "swift" || c == "cargo" || c == "bazel" || c == "bazelisk") { if (has_sub(a, na)) emit("build"); return }
    if (c == "gradle" || c == "gradlew") {
      tasks = 0
      for (i = 1; i <= na; i++) {
        if (a[i] ~ /^(--stop|--status|--version|-v|-version|--help|-h|-\?)$/) return
        if (a[i] !~ /^-/) tasks++
      }
      if (tasks) emit("build"); return
    }
    if (c == "simctl") {
      if (a1 == "boot" || a1 == "create" || a1 == "clone") emit("sim", simset)
      else if (a1 == "bootstatus") for (i = 1; i <= na; i++) if (a[i] == "-b") { emit("sim", simset); break }
      return
    }
    if (c == "codex-lane" || c == "codex-review" || c == "claude-review") { emit("lane"); return }
    if (c == "codex") { for (i = 1; i <= na; i++) if (a[i] == "exec") { emit("lane"); return }; return }
    if (c == "claude") { for (i = 1; i <= na; i++) if (a[i] == "-p" || a[i] == "--print") { emit("lane"); return }; return }
    if (c == "grok") { for (i = 1; i <= na; i++) if (a[i] == "-p" || a[i] == "--prompt") { emit("lane"); return }; return }
  }
  { all = all $0 "\n" }
  END {
    UNK = "\001"; curdir = ""
    i = index(all, "\"command\"")
    if (!i) exit
    # The session cwd: the "cwd" key before the command (Claude Code, Codex); else where the hook runs.
    pcwd = ""
    j = index(all, "\"cwd\"")
    if (j && j < i) {
      v = substr(all, j + 5); sub(/^[ \t\n]*:[ \t\n]*"/, "", v)
      o = ""; nv = length(v)
      for (q = 1; q <= nv; q++) {
        ch = substr(v, q, 1)
        if (ch == "\\") { o = o ch substr(v, q + 1, 1); q++ }
        else if (ch == "\"") break
        else o = o ch
      }
      pcwd = unesc(o)
    }
    if (pcwd == "") pcwd = ENVIRON["PWD"]
    rest = substr(all, i + 9)
    sub(/^[ \t\n]*:[ \t\n]*/, "", rest)
    if (substr(rest, 1, 1) != "\"") exit
    rest = substr(rest, 2)
    out = ""; n = length(rest); if (n > 20000) n = 20000
    for (j = 1; j <= n; j++) {
      ch = substr(rest, j, 1)
      if (ch == "\\") { out = out ch substr(rest, j + 1, 1); j++ }
      else if (ch == "\"") break
      else out = out ch
    }
    run(unesc(out), 0)
  }' 2>/dev/null)

[ -n "$kinds" ] || exit 0

# `[guard] enabled = false` (false/0/no/off), TOML-ish like the other hooks: comments and
# quotes ignored, last wins. No file, no switch.
cfg="${TEYLA_HOME:-$HOME/.teyla}/config.toml"
if [ -f "$cfg" ]; then
    awk '
      /^[ \t]*\[/ { t = $0; sub(/#.*/, "", t); gsub(/[ \t\r]/, "", t); inside = (t == "[guard]"); next }
      inside {
        line = $0; sub(/#.*/, "", line); n = index(line, "="); if (!n) next
        k = substr(line, 1, n - 1); v = substr(line, n + 1)
        gsub(/[ \t"\047]/, "", k); gsub(/[ \t"\047\r]/, "", v)
        if (k == "enabled") { v = tolower(v); off = (v == "false" || v == "0" || v == "no" || v == "off") }
      }
      END { exit off ? 0 : 1 }' "$cfg" 2>/dev/null && exit 0
fi

# Only the installed `teyla` CLI answers; with none on this machine the guard allows.
teyla=$(command -v teyla 2>/dev/null)
[ -n "$teyla" ] && [ -x "$teyla" ] || teyla=""
[ -n "$teyla" ] || { [ -x "$HOME/.local/bin/teyla" ] && teyla="$HOME/.local/bin/teyla"; }
[ -n "$teyla" ] || exit 0

# The decision log (~/.teyla/guard-decisions.tsv) names the harness; Grok's hook runs in no
# environment that gives it away.
[ "$mode" = "--grok" ] && export TEYLA_HARNESS=grok

# One line per kind: "<kind><TAB><the --set path of a simctl call, or -><TAB><the dir the command
# runs in>" (empty when the hook cannot tell), so a lease knows which worktree took it. The --set
# path lets `teyla load --admit sim` allow a private device set while a drive is detached.
tab=$(printf '\t')
while IFS="$tab" read -r kind simset dir; do
    [ -n "$kind" ] || continue
    if [ "$simset" = "-" ]; then
        out=$("$teyla" load --admit "$kind" --cwd "$dir" 2>/dev/null)
    else
        out=$("$teyla" load --admit "$kind" --simset "$simset" --cwd "$dir" 2>/dev/null)
    fi
    status=$?
    # Exit 2 is also what argparse says to an older teyla that has no --admit; only the
    # guard's own refusal, which starts with this prefix, blocks.
    [ "$status" -eq 2 ] || continue
    case "$out" in
        "teyla guard:"*) ;;
        *) continue ;;
    esac
    printf '%s\n' "$out" >&2
    if [ "$mode" = "--grok" ]; then
        reason=$(printf '%s\n' "$out" | awk 'BEGIN { ORS = "\\n" } { gsub(/\\/, "\\\\"); gsub(/"/, "\\\""); gsub(/[\001-\037]/, " "); print }')
        printf '{"decision": "deny", "reason": "%s"}\n' "$reason"
    fi
    exit 2
done <<KINDS
$kinds
KINDS
exit 0
