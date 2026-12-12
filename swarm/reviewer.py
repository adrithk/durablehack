"""Side reviewer: an independent, read-only analyst that looks at what the daemon has actually done and suggests changes.

    python -m swarm.reviewer              # one review now
    python -m swarm.reviewer --every 300  # one review every 300 ticks until run/STOP_REVIEWER exists

It never touches the team token, never posts actions and never writes control files. It reads the local DB (read-only),
builds an evidence pack of measured numbers, asks the model (maximum reasoning effort) for changes, and writes them to
run/review/. Every suggestion must cite numbers from the pack and name a check that would refute it; a human or the
supervising engineer decides what to apply. LLM cost is charged to the same budget ledger as the daemon's advisory panel.
"""
import argparse, collections, json, logging, re, statistics, time

from . import config
from .store import Store
from .world import World

log = logging.getLogger("reviewer")
OUT = config.RUN / "review"
STOP = config.RUN / "STOP_REVIEWER"

SYSTEM = """You are the independent reviewer of an autonomous trading/operations daemon playing a space-economy match.
Score = net economic value (NEV = cash + appraised hardware) at the final tick. You did not write the daemon and you are
not here to defend it. You are given an EVIDENCE PACK of measured data from its local database plus the constants and
rules it runs on. Work out what is actually going on, then propose changes.

Rules for your output:
- Reason from the numbers in the pack. Every suggestion must quote the specific figures it rests on (with ticks).
- Separate what is MEASURED from what you INFER. If a suggestion depends on a game rule the pack does not prove, say so
  in `assumptions` and lower `confidence`.
- Quantify: expected NEV effect by the final tick in USD, with the arithmetic shown in one or two lines.
- Name the downside and what it costs if you are wrong.
- Give a `refutation_check`: a concrete query or observation on this same data that would show the suggestion is wrong.
- Prefer few strong suggestions over many weak ones. "Change nothing" is a valid finding if the data supports it.
- The daemon is unattended near the end of the match: prefer changes that fail safe.
- You may only suggest changes to the daemon's constants, gates and playbook logic, or operator control files. You have
  no ability to act; do not write actions to execute."""

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "situation": {"type": "string"},
        "what_is_driving_nev": {"type": "array", "items": {"type": "string"}},
        "suggestions": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "id": {"type": "string"}, "title": {"type": "string"},
                "change": {"type": "string"},
                "where": {"type": "string"},
                "evidence": {"type": "array", "items": {"type": "string"}},
                "assumptions": {"type": "array", "items": {"type": "string"}},
                "expected_nev_effect_usd": {"type": "number"},
                "arithmetic": {"type": "string"},
                "downside": {"type": "string"},
                "refutation_check": {"type": "string"},
                "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
            },
            "required": ["id", "title", "change", "where", "evidence", "assumptions", "expected_nev_effect_usd", "arithmetic",
                         "downside", "refutation_check", "confidence"]}},
        "things_that_look_fine": {"type": "array", "items": {"type": "string"}},
        "data_gaps": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["situation", "what_is_driving_nev", "suggestions", "things_that_look_fine", "data_gaps"],
}


def _sample(rows, n):
    if len(rows) <= n:
        return rows
    step = len(rows) / n
    return [rows[int(i * step)] for i in range(n)] + [rows[-1]]


def _norm(text):
    return re.sub(r"asm-\d+|\d+\.\d+|\d+", "#", str(text))[:150]


def evidence(store, world):
    tick = world.tick
    pulses = store.packets(kind="telemetry_pulse", since_tick=tick - 1500, limit=5000)
    fleet = []
    for p in pulses:
        asm = p["data"].get("assemblies") or []
        pods = [a["health"] for a in asm if "kit" in str(a.get("label")) and a.get("health") is not None and not str(a.get("node_id")).startswith("earth")]
        stg = [a["health"] for a in asm if "lifter" in str(a.get("label")) and a.get("health") is not None and not str(a.get("node_id")).startswith("earth")]
        d = p["data"]
        fleet.append({"t": p["tick"], "pods": len(pods), "pod_h_mean": round(statistics.mean(pods), 3) if pods else None,
                      "pod_h_min": min(pods) if pods else None, "stages": len(stg), "stage_h_mean": round(statistics.mean(stg), 3) if stg else None,
                      "cash": round(d.get("cash") or 0), "rev_compute": round(d.get("orbital_compute_revenue_usd") or 0),
                      "rev_beam": round(d.get("beamed_power_revenue_usd") or 0)})
    nev = {t: round(v) for t, v in store.series("nev", tick - 1500)}
    for f in fleet:
        f["nev"] = nev.get(f["t"])
    fleet = _sample(fleet, 70)
    for a, b in zip(fleet, fleet[1:]):                      # per-interval rates so the model does not have to difference by hand
        dt = max(1, b["t"] - a["t"])
        b["rev_per_tick"] = round((b["rev_compute"] + b["rev_beam"] - a["rev_compute"] - a["rev_beam"]) / dt)
        if a.get("nev") is not None and b.get("nev") is not None:
            b["nev_per_tick"] = round((b["nev"] - a["nev"]) / dt)

    rows = [Store._j(r) for r in store.db.execute("SELECT * FROM journal ORDER BY tick")]
    agg = collections.defaultdict(lambda: {"n": 0, "est_cost": 0.0})
    fails = collections.Counter()
    recent = []
    paid = collections.defaultdict(float)
    for r in rows:
        kinds = "+".join(sorted({a.get("kind", "?") for a in r["actions"]}))
        k = f"{kinds}|{r['status']}"
        agg[k]["n"] += 1
        agg[k]["est_cost"] += r["est_cost"] or 0
        for rc in r["receipts"]:
            s = str(rc.get("summary") or "")
            if not rc.get("ok"):
                fails[_norm(s)] += 1
            for amt in re.findall(r"for \$([\d,]+)", s):
                paid[kinds] += float(amt.replace(",", ""))
        if r["status"] == "rejected":
            fails["REJECTED: " + _norm(r.get("note"))] += 1
        if r["tick"] >= tick - 250:
            recent.append({"t": r["tick"], "kinds": kinds, "status": r["status"],
                           "summary": "; ".join(str(rc.get("summary"))[:170] for rc in r["receipts"])[:260] or (r.get("note") or "")[:160]})
    repairs = [{"t": p["tick"], "s": str(p["data"].get("summary"))[:120]} for p in store.packets(kind="action_receipt", since_tick=tick - 1500, limit=5000)
               if "robotic repair restored" in str(p["data"].get("summary")) or "scrapped" in str(p["data"].get("summary"))]
    ev = collections.Counter()
    notable = []
    for p in store.packets(kind="event", since_tick=tick - 1500, limit=5000):
        d = p["data"]
        ev[f"{d.get('category')}|{_norm(d.get('message'))[:70]}"] += 1
        if d.get("severity") in ("alert", "critical", "milestone") or "KESSLER" in str(d.get("message")):
            notable.append({"t": p["tick"], "msg": str(d.get("message"))[:200]})
    cat = world.catalog()
    nodes = [{"id": n["id"], "debris_t": round(n.get("orbital_debris_t") or 0, 2), "risk_pct": round(n.get("collision_risk_pct") or 0, 1)}
             for n in cat.get("nodes", []) if n.get("kind") == "orbital" and n.get("body_id") == "earth"]
    lb = (store.snap("leaderboard") or {}).get("leaderboard") or []
    top = [{"rank": r.get("rank"), "name": str(r.get("score", {}).get("name"))[:24], "nev": round(r.get("score", {}).get("net_economic_value", 0)),
            "us": r.get("score", {}).get("company_id") == config.COMPANY_ID} for r in lb[:10]]
    src = (config.ROOT / "swarm" / "mission.py").read_text().splitlines()
    consts = [l for l in src[:70] if re.match(r"^[A-Z_]+ = ", l)]
    cfg = [l for l in (config.ROOT / "swarm" / "config.py").read_text().splitlines() if re.match(r"^[A-Z_, ]+ = [\d\"]", l) and "TOKEN" not in l]
    ms = store.get("mission") or {}
    pods = {k: {x: v.get(x) for x in ("status", "kind", "dest", "launches")} for k, v in (ms.get("pods") or {}).items()}
    ctl = {f.name: f.read_text()[:40].strip() for d in (config.RUN, config.SIGNOFFS) if d.exists() for f in d.iterdir()
           if f.is_file() and f.suffix == "" and f.name.isupper()}
    return {
        "tick": tick, "ticks_left": config.MATCH_END_TICK - tick, "seconds_per_tick": 2.5,
        "now": {"cash": round(world.cash()), "debt": round(world.debt()), "nev": round(world.nev()), "nev_start": round(config.START_NEV),
                "weather": world.weather().get("clearance")},
        "fleet_series_last_1500_ticks": fleet,
        "assemblies_now": [{k: a.get(k) for k in ("label", "node_id", "health", "fuel_t", "has_fault", "bus_temp_k")} for a in world.assemblies().values()],
        "orbital_nodes_now": nodes,
        "macro_now": {k: {"price": round(v.get("clearing_price_usd", 0), 1), "saturation": round(v.get("saturation_ratio", 0), 3)} for k, v in world.macro().items()},
        "journal_totals_by_kind_and_status": {k: {"n": v["n"], "est_cost": round(v["est_cost"])} for k, v in sorted(agg.items())},
        "cash_actually_paid_by_kind_from_receipts": {k: round(v) for k, v in paid.items()},
        "failure_and_rejection_reasons_top": fails.most_common(18),
        "journal_last_250_ticks": recent[-60:],
        "repair_and_scrap_receipts": repairs[-50:],
        "event_counts_last_1500_ticks": ev.most_common(20), "notable_events": notable[-20:],
        "leaderboard_top": top, "leaderboard_tick": store.snap_tick("leaderboard"),
        "mission_state": {k: ms.get(k) for k in ("pod", "f", "step", "hold", "waiting", "auto_resumes", "supply_tick", "parts_short", "avio_short")},
        "pods": pods, "control_files": ctl,
        "daemon_constants_mission_py": consts, "daemon_constants_config_py": cfg,
        "known_measured_laws": [
            "health loss/tick ~= 5.5e-5 + 2.2e-4 * debris tonnes at the node (measured; not a function of risk %)",
            "debris e-folding when not fed: leo_return ~32-40 ticks, meo_ring ~1000, geo_ring ~2000; a shattered hulk adds ~10-14 t",
            "pod revenue/tick = duty * health * (4.5 * compute_price + 1.485 MWh * beam_price) at LEO",
            "NEV: active off-Earth pod ~0.88 * paid * health; stage in orbit ~$158k * health; wreck 0.05x",
            "repair_assembly needs a co-located fabricator plus structural_parts and avionics in node inventory; +25% max per repair",
            "scrap_assembly of a stage yields metals + structural_parts scaled by health (~13 t parts at full health)",
            "pod costs ~$211k to build, lifter ~$151k, propellant ~$106k per launch",
        ],
        "llm_spend_usd": round(store.llm_spend(), 2),
    }


def review(effort="high", max_tokens=32000):
    ro = Store(readonly=True)
    world = World(ro)
    pack = evidence(ro, world)
    ledger = Store()                                        # only for the LLM cost ledger (WAL: safe next to the daemon)
    if ledger.llm_spend() >= config.LLM_BUDGET_USD:
        raise SystemExit(f"LLM budget ${config.LLM_BUDGET_USD} exhausted")
    import anthropic
    client = anthropic.Anthropic()
    text = json.dumps(pack, separators=(",", ":"), default=str)

    def call(eff):
        with client.beta.messages.stream(
            model=config.LLM_MODEL, max_tokens=max_tokens, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            thinking={"type": "adaptive"},
            output_config={"effort": eff, "format": {"type": "json_schema", "schema": SCHEMA}},
            system=[{"type": "text", "text": SYSTEM}],
            messages=[{"role": "user", "content": "EVIDENCE PACK (JSON):\n" + text + "\n\nReview it."}],
        ) as stream:
            return stream.get_final_message()
    try:
        msg = call(effort)
    except anthropic.BadRequestError as e:                  # effort level not offered: fall back one notch, once
        log.warning("effort %s refused (%s); using high", effort, str(e)[:120])
        msg = call("high")
    u = msg.usage
    cr, cw = getattr(u, "cache_read_input_tokens", 0) or 0, getattr(u, "cache_creation_input_tokens", 0) or 0
    usd = (u.input_tokens * config.PRICE_IN + u.output_tokens * config.PRICE_OUT + cr * config.PRICE_CACHE_READ + cw * config.PRICE_CACHE_WRITE) / 1e6
    ledger.llm_add("reviewer", u.input_tokens, u.output_tokens, cr, cw, usd)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"pack_t{pack['tick']}.json").write_text(json.dumps(pack, indent=1, default=str))
    if msg.stop_reason != "end_turn":
        log.warning("review stopped: %s", msg.stop_reason)
        return None
    out = json.loads("".join(b.text for b in msg.content if b.type == "text"))
    out["tick"], out["cost_usd"] = pack["tick"], round(usd, 3)
    (OUT / f"review_t{pack['tick']}.json").write_text(json.dumps(out, indent=1))
    (OUT / "latest.json").write_text(json.dumps(out, indent=1))
    log.info("review at tick %s: %d suggestion(s), $%.2f", pack["tick"], len(out["suggestions"]), usd)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--every", type=int, default=0, help="repeat every N ticks (0 = once)")
    ap.add_argument("--effort", default="high")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    last = -10**9
    while True:
        tick = World(Store(readonly=True)).tick
        if tick - last >= args.every:
            last = tick
            try:
                out = review(args.effort)
                if out:
                    print(json.dumps(out, indent=1))
            except Exception:
                log.exception("review failed")
        if not args.every or STOP.exists() or tick >= config.MATCH_END_TICK:
            break
        time.sleep(30)


if __name__ == "__main__":
    main()
