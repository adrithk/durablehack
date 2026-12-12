"""Top-team reviewer: watches the public leaderboard and market data and works out what the leading teams are doing.

    python -m swarm.intel               # snapshot the leaderboard and write one analysis now
    python -m swarm.intel --every 300   # repeat every 300 ticks until run/STOP_REVIEWER exists
    python -m swarm.intel --no-llm      # only append to the leaderboard history (free)

Read-only on the daemon's DB; never touches the team token and never posts actions. Every run appends the public
leaderboard to run/review/lb_history.jsonl so growth rates can be measured, builds a pack (who is growing, how fast,
from assets or from cash; public utilities, listings, RFPs, sector prices) and asks the model (maximum reasoning
effort) what the leaders are doing and what we could copy. Output goes to run/review/intel_latest.json for a human or
the supervising engineer to check; nothing is applied automatically.
"""
import argparse, json, logging, re, time

from . import config
from .store import Store
from .world import World

log = logging.getLogger("intel")
OUT = config.RUN / "review"
HIST = OUT / "lb_history.jsonl"
STOP = config.RUN / "STOP_REVIEWER"
KEEP = ("net_economic_value", "physical_off_earth_assets_value", "contracts_completed", "contracts_defaulted", "utility_revenue",
        "vacuum_shipyard_deployed", "earth_orbit_achieved", "reliability_score", "rfp_wins", "consortium_wins", "booster_recovered_count")

SYSTEM = """You are a competitive-intelligence analyst for one team ("us") in a space-economy match. Score = net economic
value (NEV = cash + appraised hardware) at the final tick. You see only public data: leaderboard snapshots over time
(most per-company fields are hidden except NEV, off-Earth asset value and a few flags), public utilities and tariffs,
service listings, RFPs, sector prices and saturation, public messages, plus our own position.

Work out what the fastest-growing teams are most likely doing and which of their techniques we could adopt.
- Use growth per tick between snapshots, and whether growth is in assets or in the remainder (cash and other categories).
- Say for every inference how strong it is and what observation would confirm or kill it. Do not present guesses as facts.
- A technique is only worth listing with: prerequisites, rough cost, time to first dollar, expected gain by the final
  tick with arithmetic, the first cheap experiment that would prove it, and the main way it fails.
- Our strategy (compute + beamed-power pods at one LEO node) may simply be crowded; say so if the data shows it."""

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "leader_story": {"type": "string"},
        "strategies_seen": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"name": {"type": "string"}, "teams": {"type": "array", "items": {"type": "string"}},
                           "evidence": {"type": "array", "items": {"type": "string"}},
                           "nev_growth_per_tick_usd": {"type": "number"}, "inference_strength": {"type": "string", "enum": ["weak", "moderate", "strong"]}},
            "required": ["name", "teams", "evidence", "nev_growth_per_tick_usd", "inference_strength"]}},
        "techniques_for_us": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {"id": {"type": "string"}, "title": {"type": "string"}, "what_to_do": {"type": "string"},
                           "prerequisites": {"type": "string"}, "cost_usd": {"type": "number"}, "ticks_to_first_revenue": {"type": "number"},
                           "expected_nev_gain_usd": {"type": "number"}, "arithmetic": {"type": "string"},
                           "first_experiment": {"type": "string"}, "how_it_fails": {"type": "string"},
                           "confidence": {"type": "string", "enum": ["low", "medium", "high"]}},
            "required": ["id", "title", "what_to_do", "prerequisites", "cost_usd", "ticks_to_first_revenue", "expected_nev_gain_usd",
                         "arithmetic", "first_experiment", "how_it_fails", "confidence"]}},
        "our_strategy_outlook": {"type": "string"},
        "unknowns": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["leader_story", "strategies_seen", "techniques_for_us", "our_strategy_outlook", "unknowns"],
}


def _scrub(obj):
    """Company names are free text chosen by other teams; never pass on anything that looks like a credential."""
    return json.loads(re.sub(r"sr-[A-Za-z0-9_\-]{6,}", "<redacted>", json.dumps(obj, default=str)))


def snapshot(store):
    """Append the current public leaderboard to the history file (once per leaderboard refresh). Returns the row."""
    lb = (store.snap("leaderboard") or {}).get("leaderboard") or []
    tick = store.snap_tick("leaderboard")
    rows = [{"id": r["score"].get("company_id"), "name": str(r["score"].get("name"))[:28], "rank": r.get("rank"),
             **{k: (round(v) if isinstance(v, float) and abs(v) > 10 else v) for k, v in r["score"].items() if k in KEEP}}
            for r in lb if (r.get("score", {}).get("net_economic_value") or 0) != config.START_NEV or r.get("score", {}).get("company_id") == config.COMPANY_ID]
    row = _scrub({"tick": tick, "teams": rows})
    OUT.mkdir(parents=True, exist_ok=True)
    seen = {json.loads(l)["tick"] for l in HIST.read_text().splitlines()} if HIST.exists() else set()
    if tick not in seen and rows:
        with HIST.open("a") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")
    return row


def history():
    return [json.loads(l) for l in HIST.read_text().splitlines()] if HIST.exists() else []


def growth(hist, top=12):
    """Per-team NEV / asset growth per tick between the first, middle and last snapshots we hold."""
    if len(hist) < 2:
        return []
    last, out = hist[-1], []
    for t in sorted(last["teams"], key=lambda x: -(x.get("net_economic_value") or 0))[:top]:
        line = {"name": t["name"], "id": t["id"], "nev": t.get("net_economic_value"), "assets": t.get("physical_off_earth_assets_value"),
                "non_asset": (t.get("net_economic_value") or 0) - (t.get("physical_off_earth_assets_value") or 0), "per_tick": []}
        for prev in (hist[0], hist[len(hist) // 2], hist[-2]):
            p = next((x for x in prev["teams"] if x["id"] == t["id"]), None)
            dt = last["tick"] - prev["tick"]
            if p and dt > 0:
                line["per_tick"].append({"from_tick": prev["tick"], "ticks": dt,
                                         "nev": round(((t.get("net_economic_value") or 0) - (p.get("net_economic_value") or 0)) / dt),
                                         "assets": round(((t.get("physical_off_earth_assets_value") or 0) - (p.get("physical_off_earth_assets_value") or 0)) / dt)})
        out.append(line)
    return out


def pack(store, world):
    hist = history()
    rf = store.snap("rfps") or {}
    names = {t["id"]: t["name"] for t in (hist[-1]["teams"] if hist else [])}
    lst = [{"co": names.get(l.get("company_id"), l.get("company_id")), "kind": l.get("service_kind"), "node": l.get("node_id"),
            "price": l.get("unit_price"), "cap": l.get("capacity"), "desc": str(l.get("description"))[:110]}
           for l in (store.snap("listings") or {}).get("listings") or []]
    cat = world.catalog()
    return _scrub({
        "tick": world.tick, "ticks_left": config.MATCH_END_TICK - world.tick,
        "us": {"company_id": config.COMPANY_ID, "cash": round(world.cash()), "nev": round(world.nev()),
               "assets": [{"label": a.get("label"), "node": a.get("node_id"), "health": a.get("health")} for a in world.assemblies().values()],
               "what_we_do": "compute + beamed-power pods at leo_return (each ~$211k kit, ~$470k all-in launched), one repair tender with a Fabricator"},
        "leaderboard_latest": hist[-1] if hist else None,
        "growth_per_tick": growth(hist),
        "history_ticks": [h["tick"] for h in hist],
        "sectors": {k: {x: (round(v.get(x), 3) if isinstance(v.get(x), float) else v.get(x)) for x in
                        ("base_price_usd", "clearing_price_usd", "demand_capacity", "saturation_ratio", "tick_world_supply", "unit_label")}
                    for k, v in world.macro().items()},
        "public_utilities": [{"owner": u.get("company_name"), "label": u.get("label"), "node": u.get("node_id"), "reliability": u.get("reliability_score"),
                              "tariff": {k: v for k, v in (u.get("tariff") or {}).items() if v not in (None, {}, False)}} for u in rf.get("public_utilities", [])][:60],
        "rfps": [{k: r.get(k) for k in ("id", "title", "kind", "payout", "bid_deadline_tick", "requirements", "status")} for r in rf.get("rfps", [])][:20],
        "consortiums": rf.get("consortiums", [])[:10],
        "listings": lst[:60],
        "public_messages": [{"t": m.get("tick"), "from": names.get(m.get("sender_id"), m.get("sender_id")), "topic": m.get("topic"), "body": str(m.get("body"))[:300]}
                            for m in (store.snap("comms") or {}).get("messages") or []][:20],
        "orbital_nodes": [{"id": n["id"], "debris_t": round(n.get("orbital_debris_t") or 0, 1), "hub": n.get("is_market_hub")}
                          for n in cat.get("nodes", []) if n.get("kind") == "orbital"],
        "recipes": cat.get("recipes"), "economy_rules": cat.get("economy"),
    })


def analyse(effort="high", max_tokens=32000):
    ro = Store(readonly=True)
    world = World(ro)
    snapshot(ro)
    p = pack(ro, world)
    ledger = Store()                                        # LLM cost ledger only
    if ledger.llm_spend() >= config.LLM_BUDGET_USD:
        raise SystemExit(f"LLM budget ${config.LLM_BUDGET_USD} exhausted")
    import anthropic
    client = anthropic.Anthropic()

    def call(eff):
        with client.beta.messages.stream(
            model=config.LLM_MODEL, max_tokens=max_tokens, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            thinking={"type": "adaptive"},
            output_config={"effort": eff, "format": {"type": "json_schema", "schema": SCHEMA}},
            system=[{"type": "text", "text": SYSTEM}],
            messages=[{"role": "user", "content": "PUBLIC DATA PACK (JSON):\n" + json.dumps(p, separators=(",", ":"), default=str) + "\n\nAnalyse it."}],
        ) as stream:
            return stream.get_final_message()
    try:
        msg = call(effort)
    except anthropic.BadRequestError as e:
        log.warning("effort %s refused (%s); using high", effort, str(e)[:120])
        msg = call("high")
    u = msg.usage
    cr, cw = getattr(u, "cache_read_input_tokens", 0) or 0, getattr(u, "cache_creation_input_tokens", 0) or 0
    usd = (u.input_tokens * config.PRICE_IN + u.output_tokens * config.PRICE_OUT + cr * config.PRICE_CACHE_READ + cw * config.PRICE_CACHE_WRITE) / 1e6
    ledger.llm_add("intel", u.input_tokens, u.output_tokens, cr, cw, usd)
    (OUT / f"intel_pack_t{p['tick']}.json").write_text(json.dumps(p, indent=1, default=str))
    if msg.stop_reason != "end_turn":
        log.warning("analysis stopped: %s", msg.stop_reason)
        return None
    out = json.loads("".join(b.text for b in msg.content if b.type == "text"))
    out["tick"], out["cost_usd"] = p["tick"], round(usd, 3)
    (OUT / f"intel_t{p['tick']}.json").write_text(json.dumps(out, indent=1))
    (OUT / "intel_latest.json").write_text(json.dumps(out, indent=1))
    log.info("intel at tick %s: %d technique(s), $%.2f", p["tick"], len(out["techniques_for_us"]), usd)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--every", type=int, default=0)
    ap.add_argument("--effort", default="high")
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    last = -10**9
    while True:
        st = Store(readonly=True)
        tick = World(st).tick
        snapshot(st)                                        # cheap: keeps the growth history dense between analyses
        if not args.no_llm and tick - last >= args.every:
            last = tick
            try:
                out = analyse(args.effort)
                if out:
                    print(json.dumps(out, indent=1))
            except Exception:
                log.exception("intel analysis failed")
        if not args.every or STOP.exists() or tick >= config.MATCH_END_TICK:
            break
        time.sleep(30)


if __name__ == "__main__":
    main()
