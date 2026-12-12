"""Compact situation digest for the LLM swarm (built only from the local DB; costs $0 in game fees)."""
import json
from . import config


def _top(rows, n=8):
    out = []
    for r in rows[:n]:
        s = r.get("score", {})
        out.append({"rank": r.get("rank"), "name": s.get("name"), "id": s.get("company_id"),
                    "nev": round(s.get("net_economic_value", 0)), "off_earth": round(s.get("physical_off_earth_assets_value", 0)),
                    "orbit": s.get("earth_orbit_achieved"), "contracts": s.get("contracts_completed")})
    return out


def build(world, store, mission_status=None):
    tick = world.tick
    cat = world.catalog()
    nodes = [{"id": n["id"], "risk_pct": round(n.get("collision_risk_pct") or 0, 2), "debris_t": round(n.get("orbital_debris_t") or 0, 2)}
             for n in cat.get("nodes", []) if n.get("kind") == "orbital" and (n.get("body_id") in ("earth", "moon"))]
    lb = (store.snap("leaderboard") or {}).get("leaderboard") or []
    me = next((r for r in lb if r.get("score", {}).get("company_id") == config.COMPANY_ID), {})
    nev_series = store.series("nev", tick - 400)
    rev_series = store.series("rev", tick - 400)
    def slope(s):
        return None if len(s) < 2 or s[-1][0] == s[0][0] else round((s[-1][1] - s[0][1]) / (s[-1][0] - s[0][0]), 1)
    listings = (store.snap("listings") or {}).get("listings") or []
    kinds = {}
    for l in listings:
        kinds[l.get("service_kind")] = kinds.get(l.get("service_kind"), 0) + 1
    receipts = [{"tick": p["tick"], "ok": p["data"].get("ok"), "summary": str(p["data"].get("summary"))[:200]}
                for p in store.packets(kind="action_receipt", limit=12, desc=True)]
    events = [{"tick": p["tick"], "sev": p["data"].get("severity"), "cat": p["data"].get("category"), "msg": str(p["data"].get("message"))[:200]}
              for p in store.packets(kind="event", limit=12, desc=True)]
    dms = [{"tick": p["tick"], "from": p["data"].get("sender_id"), "topic": p["data"].get("topic"), "body": str(p["data"].get("body"))[:300]}
           for p in store.packets(kind="dm_received", limit=6, desc=True)]
    rfps = [{"id": r["id"], "payout": r.get("payout"), "bid_deadline_tick": r.get("bid_deadline_tick")}
            for r in ((store.snap("rfps") or {}).get("rfps") or []) if (r.get("bid_deadline_tick") or 0) > tick]
    d = {
        "tick": tick, "ticks_left": config.MATCH_END_TICK - tick,
        "us": {"company_id": config.COMPANY_ID, "home_pad": config.HOME_PAD, "cash": round(world.cash()), "debt": round(world.debt()),
               "nev": round(world.nev()), "nev_start": round(config.START_NEV), "rank": me.get("rank"),
               "revenue_total": round(world.revenue_total()), "nev_slope_per_tick": slope(nev_series), "revenue_per_tick": slope(rev_series),
               "weather": world.weather().get("clearance")},
        "assemblies": list(world.assemblies().values()),
        "registry": world.registry,
        "mission": mission_status,
        "macro": {k: {"price": round(v.get("clearing_price_usd", 0), 1), "saturation": round(v.get("saturation_ratio", 0), 3),
                      "supply": round(v.get("tick_world_supply", 0), 1), "cap": round(v.get("demand_capacity", 0), 1)}
                  for k, v in world.macro().items()},
        "orbital_nodes": nodes,
        "leaderboard_top": _top(lb),
        "open_rfps": rfps,
        "listing_counts": kinds,
        "our_contracts": world.contracts()[:10],
        "recent_receipts": receipts, "recent_events": events, "recent_dms": dms,
        "journal_recent": [{"idem": j["idem"], "status": j["status"], "src": j["source"], "cost": j["est_cost"], "note": (j["note"] or "")[:160],
                            "kinds": [a.get("kind") for a in j["actions"]]} for j in store.journal_rows(limit=10)],
        "spend_total_est": round(store.spend_total()), "llm_spend_usd": round(store.llm_spend(), 2),
    }
    return d


def to_text(d):
    return json.dumps(d, sort_keys=True, separators=(",", ":"), default=str)
