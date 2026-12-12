"""Read-only status: .venv/bin/python -m swarm.status [--plan] [--journal N]. Touches only the local DB (no network, no token)."""
import argparse, json, sys, time
from . import config, lock
from .store import Store
from .world import World


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--journal", type=int, default=12)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--swarm", action="store_true")
    a = ap.parse_args(argv)
    if not config.DB_PATH.exists():
        print("no DB yet (daemon never ran)"); return 0
    st = Store(readonly=True)
    w = World(st)
    tick = w.tick
    print(f"== UAV status ==  tick {tick} / {config.MATCH_END_TICK}  ({config.MATCH_END_TICK - tick} left)")
    print(f"daemon lock held: {lock.is_held()}   LIVE signoff: {config.LIVE_FILE.exists()}   LAUNCH_GO: {config.LAUNCH_FILE.exists()}   "
          f"STOP: {config.STOP_FILE.exists()}   PAUSED: {config.PAUSE_FILE.exists()}")
    print(f"cash ${w.cash():,.0f}   debt ${w.debt():,.0f}   NEV ${w.nev():,.0f}  ({w.nev() - config.START_NEV:+,.0f} vs start)   revenue total ${w.revenue_total():,.0f}")
    rev = st.series("rev", tick - 100)
    if len(rev) >= 2 and rev[-1][0] > rev[0][0]:
        print(f"revenue rate (last {rev[-1][0] - rev[0][0]} ticks): ${(rev[-1][1] - rev[0][1]) / (rev[-1][0] - rev[0][0]):,.0f}/tick")
    print(f"weather: {w.weather().get('clearance')}   stream epoch {st.get('stream_epoch')} seq {st.get('last_seq')}   "
          f"est spend ${st.spend_total():,.0f}   LLM spend ${st.llm_spend():.2f} / ${config.LLM_BUDGET_USD:.0f}")
    ms = st.get("mission", {})
    print(f"mission: step={ms.get('step')} state={ms.get('state')} note={str(ms.get('note'))[:300]}")
    print("macro:", {k: (round(v.get('clearing_price_usd', 0)), round(v.get('saturation_ratio', 0), 2)) for k, v in w.macro().items()})
    print("assemblies:")
    for aid, x in w.assemblies().items():
        print("  ", json.dumps({k: x.get(k) for k in ("assembly_id", "label", "node_id", "in_transit", "health", "health_bucket", "bus_temp_k", "power_ratio", "fuel_t", "has_fault", "link_tier") if k in x}))
    print("registry:", json.dumps({k: v for k, v in w.registry.items() if v}, default=str)[:1500])
    print(f"journal (last {a.journal}):")
    for j in st.journal_rows(limit=a.journal):
        print(f"  t{j['tick']} {j['status']:<11} {j['source']:<9} ${j['est_cost']:>9,.0f} {[x.get('kind') for x in j['actions']]} :: "
              f"{(' | '.join(str(r.get('summary'))[:110] for r in j['receipts']) or (j['note'] or ''))[:260]}")
    if a.swarm:
        print("last swarm round:", json.dumps(st.get("swarm_last"), indent=1)[:6000])
    if a.plan:
        from .mission import Mission
        for line in Mission(st, w).plan_lines():
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
