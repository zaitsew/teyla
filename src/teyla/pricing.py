"""Per-token prices, USD per million tokens. EDIT THIS TABLE — it is data, not a claim.

Values marked verified=False were not checked against a vendor price page at the time of writing.
`teyla monitor` computes cost only for models present here and labels the total "estimate".
Tiers: which rung of the model ladder a model sits on (orchestrate / volume / triage), per POLICY.md.

`~/.teyla/prices.json`, written by `teyla models --write-prices` from the models.dev catalogue,
overrides this table when present (`effective_prices()`); PRICES itself is always the fallback so
a fresh install with no cache still prices something. `teyla models` flags a >20% gap between the
two, or a model missing from PRICES, as PRICE-STALE.
"""
import json
import pathlib
import re

PRICES = {
    # model prefix: (input, cache_write, cache_read, output, tier, verified)  — USD per 1M tokens
    # cache_write is the 5-minute TTL price (1.25x input); a 1-hour write costs 2x input and is
    # priced from `input` in cost_usd, not from this column.
    # Anthropic: input/output checked against the claude-api skill's price table
    # and its prompt-caching page (reads $0.20 on Fable 5.2, Opus 5.5 and
    # Sonnet 5.5, 0.1x input elsewhere; writes 1.25x / 2x).
    # Fable 5.2: $8 in / $10 5m write / $0.20 read / $40 out, from Anthropic's pricing page
    # (platform.claude.com/docs/en/about-claude/pricing), read 2026-11-09.
    "claude-fable-5-2": (8.0, 10.0, 0.2, 40.0, "orchestrate", True),
    "claude-opus-5-5": (4.0, 5.0, 0.2, 20.0, "volume", True),
    "claude-sonnet-5-5": (2.0, 2.5, 0.2, 10.0, "volume", True),
    # Haiku 5.5 has two rate cards by prompt length: these are the <=100K-token rates; above that
    # it is $0.50/$2.50 (5x), which this table does not model. The ladder's triage tier since 2026-10-07.
    "claude-haiku-5-5": (0.1, 0.125, 0.01, 0.5, "triage", True),
    # Previous generations stay so old transcripts still price. Fable 5.1 (reads $0.25) is the
    # previous top tier (lookup takes the longest prefix, so it never falls to "claude-fable-5").
    "claude-fable-5-1": (10.0, 12.5, 0.25, 50.0, "orchestrate", True),
    "claude-haiku-4-5": (1.0, 1.25, 0.1, 5.0, "triage", True),
    # Fable 5's reads were 0.1x input: the $0.25 read rate arrived with Fable 5.1.
    "claude-fable-5": (10.0, 12.5, 1.0, 50.0, "orchestrate", True),
    "claude-opus-5": (5.0, 6.25, 0.5, 25.0, "volume", True),
    "claude-opus-4": (5.0, 6.25, 0.5, 25.0, "volume", True),
    "claude-sonnet-5": (2.0, 2.5, 0.2, 10.0, "volume", True),
    "claude-sonnet-4": (3.0, 3.75, 0.3, 15.0, "volume", True),
    "claude-haiku-4": (1.0, 1.25, 0.1, 5.0, "triage", False),
    # OpenAI, per cloudzero / layer3labs 2026-09
    # Current generation, from the models.dev catalogue (base tier; the >272k-context surcharge is not modelled).
    # GPT-6.2 (2026-11-22): Sol keeps the 6.1 rates; Astra is $8 / $40 (6 Astra was $10 / $50). Third-party reports
    # of OpenAI's pricing page as of 2026-11-18, not read from the page itself. Cache writes are 1.25x input.
    # GPT-6.3 Astra (2026-12): same rates as 6.2 Astra. 6.2 stays so old usage still prices as top tier.
    "gpt-6.3-astra": (8.0, 10.0, 0.4, 40.0, "orchestrate", False),
    "gpt-6.2-astra": (8.0, 10.0, 0.4, 40.0, "orchestrate", False),
    "gpt-6.2-sol": (2.0, 2.5, 0.1, 10.0, "volume", False),
    "gpt-6-astra": (10.0, 12.5, 1.0, 50.0, "orchestrate", False),
    "gpt-6.1-sol": (2.0, 2.5, 0.1, 10.0, "volume", False),
    "gpt-6-luna": (0.1, 0.125, 0.01, 0.5, "triage", False),
    # Terra is half of Sol ($1 in / $5 out per 1M, POLICY §1 and the models.dev catalogue); the cache columns are
    # Sol's scaled by the same half (derived, not read from a price page). It was missing, so every Terra call
    # showed as "unknown" in `teyla monitor` and as $0 in `teyla spend`.
    "gpt-6.1-terra": (1.0, 1.25, 0.05, 5.0, "volume", False),
    # Previous generations stay so old transcripts still price.
    "gpt-5.6-sol": (4.0, 4.0, 1.0, 20.0, "volume", False),
    "gpt-5.6-terra": (2.0, 2.0, 0.5, 12.0, "volume", False),
    "gpt-5.6-luna": (0.2, 0.2, 0.05, 1.2, "triage", False),
    "gpt-5.5": (5.0, 5.0, 1.25, 30.0, "volume", False),
    # xAI, per mem0 / layer3labs 2026-09 (single public tier)
    # Current: grok-4.7 from models.dev. grok-4.7-build-fast is "2x the price" per the Grok CLI's own
    # model cache, so every rate doubled here (derived, not read from a price page). Needs its own row:
    # lookup() is a prefix match and would otherwise price it as grok-4.7.
    "grok-4.7": (2.0, 2.0, 0.5, 6.0, "orchestrate", False),
    "grok-4.7-build-fast": (4.0, 4.0, 1.0, 12.0, "volume", False),
    "grok-4.5": (2.0, 2.0, 0.5, 6.0, "volume", False),
    "grok-4.6": (2.0, 2.0, 0.5, 6.0, "orchestrate", False),
}


OVERRIDE_PATH = pathlib.Path.home() / ".teyla" / "prices.json"


def _load_overrides() -> dict:
    """~/.teyla/prices.json -> {prefix: (input, cache_write, cache_read, output, tier, verified)}.
    Malformed or absent -> {} so PRICES alone still works; each row is validated independently so
    one bad entry doesn't take down the rest."""
    try:
        raw = json.loads(OVERRIDE_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    out = {}
    for prefix, row in (raw or {}).items():
        try:
            out[prefix] = (row["input"], row.get("cache_write", row["input"]), row.get("cache_read", 0.0),
                           row["output"], row.get("tier", "unknown"), bool(row.get("verified", True)))
        except (KeyError, TypeError):
            continue
    return out


_merged: dict = {"stamp": None, "prices": None, "hits": {}}


def _stamp():
    try:
        st = OVERRIDE_PATH.stat()
        return (str(OVERRIDE_PATH), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(OVERRIDE_PATH), None, None)


def effective_prices() -> dict:
    """PRICES with ~/.teyla/prices.json layered on top (override wins per prefix). The file is
    re-read whenever its path, mtime or size changes, so a fresh --write-prices is picked up without a
    restart; between changes the merged table is reused (a session scan prices a million messages)."""
    stamp = _stamp()
    if _merged["stamp"] != stamp or _merged["prices"] is None:
        merged = dict(PRICES)
        merged.update(_load_overrides())
        _merged.update(stamp=stamp, prices=merged, hits={})
    return _merged["prices"]


def lookup(model: str):
    """Longest-prefix match so 'claude-opus-5-20260401' resolves to 'claude-opus-5'."""
    prices = effective_prices()
    own = _merged["prices"] is prices          # a test may swap effective_prices(); its table is not cached
    if own and model in _merged["hits"]:
        return _merged["hits"][model]
    best = None
    for k in prices:
        if model.startswith(k) and (best is None or len(k) > len(best)):
            best = k
    out = prices.get(best) if best else None
    if own:
        _merged["hits"][model] = out
    return out


def tier(model: str) -> str:
    p = lookup(model)
    return p[4] if p else "unknown"


FAMILIES = ("opus", "sonnet", "haiku", "fable", "other")


def family(model: str) -> str:
    """The model family a model id belongs to, for splitting cost by what ran it rather than by ladder
    tier (Opus and Sonnet share the "volume" tier, so the tier hides one creeping into the other's
    work): opus / sonnet / haiku / fable, else "other" (any other vendor, an unpriced or empty id)."""
    m = (model or "").lower()
    for f in FAMILIES[:-1]:
        if m.startswith(f"claude-{f}") or m == f:
            return f
    return "other"


def cost_parts(model: str, usage: dict) -> dict | None:
    """The four parts of `cost_usd`, in dollars: input, cache_write, cache_read, output. None when
    the model is not priced. `teyla start` reads the cache parts as the cost of context."""
    p = lookup(model)
    if not p:
        return None
    i, cw, cr, o = p[:4]
    written = usage.get("cache_creation_input_tokens", 0)
    # The 1-hour share of the writes (adapters.CACHE_1H_KEY) bills at 2x input; the rest at the
    # 5-minute rate. Claude Code writes only 1-hour cache, so pricing it at 1.25x under-counted.
    hour = min(usage.get("cache_creation_1h_input_tokens", 0), written)
    return dict(input=usage.get("input_tokens", 0) * i / 1e6,
                cache_write=((written - hour) * cw + hour * 2 * i) / 1e6,
                cache_read=usage.get("cache_read_input_tokens", 0) * cr / 1e6,
                output=usage.get("output_tokens", 0) * o / 1e6)


def cost_usd(model: str, usage: dict) -> float | None:
    p = lookup(model)
    if not p:
        return None
    i, cw, cr, o = p[:4]
    written = usage.get("cache_creation_input_tokens", 0)
    hour = min(usage.get("cache_creation_1h_input_tokens", 0), written)  # see cost_parts
    return (usage.get("input_tokens", 0) * i + (written - hour) * cw + hour * 2 * i
            + usage.get("cache_read_input_tokens", 0) * cr + usage.get("output_tokens", 0) * o) / 1e6


def _generation(key: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", key))


def _resolve(name: str) -> str | None:
    """The price-table prefix an explicit `model` parameter names: a full id by longest prefix, or
    the bare alias an Agent call takes ("opus", "sonnet[1m]", "claude-haiku") by the newest row of
    that family. None when nothing in the table matches."""
    n = re.sub(r"\[[^\]]*\]$", "", (name or "").strip().lower())
    if not n:
        return None
    prices = effective_prices()
    best = max((k for k in prices if n.startswith(k)), key=len, default=None)
    if best:
        return best
    family = n if n.startswith("claude-") else f"claude-{n}"
    kin = [k for k in prices if k == family or k.startswith(family + "-")]
    return max(kin, key=_generation, default=None)


def explicit_tier(name: str | None) -> str | None:
    """The ladder tier of a model named in an Agent call's `model` parameter; None when the call
    named none (it inherits the parent's) or the name resolves to nothing priced."""
    key = _resolve(name) if name else None
    return effective_prices()[key][4] if key else None


def is_top_tier(name: str | None, extra=()) -> bool:
    """True when an explicit model is on the orchestrate tier of the ladder (the tier advice A2
    counts). A provider whose rows name no orchestrate tier has no ladder to read: there its most
    expensive family (by output price) is the top. `extra` are names or aliases the owner counts
    as top tier whatever the table says (config `spend.a20_models`)."""
    if not name:
        return False
    low = re.sub(r"\[[^\]]*\]$", "", name.strip().lower())
    if low in {re.sub(r"\[[^\]]*\]$", "", str(x).strip().lower()) for x in extra}:
        return True
    key = _resolve(name)
    if not key:
        return False
    prices = effective_prices()
    if prices[key][4] == "orchestrate":
        return True
    provider = key.split("-", 1)[0]
    rows = {k: v for k, v in prices.items() if k.split("-", 1)[0] == provider}
    if any(v[4] == "orchestrate" for v in rows.values()):
        return False
    return prices[key][3] >= max(v[3] for v in rows.values())
