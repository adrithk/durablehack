"""UAV ground-segment daemon. Usage:
  .venv/bin/python -m swarm.daemon            # dry-run (default): ingests, plans, verifies, never POSTs
  .venv/bin/python -m swarm.daemon --live     # live: also needs the file signoffs/LIVE
Kill switch: touch run/STOP.   Pause proposing (keep ingesting): touch run/PAUSED."""
import argparse, json, logging, logging.handlers, queue, sys, threading, time
from . import config, lock, salesdesk, digest, duty, rollout
from .api import Api
from .store import Store
from .ingest import Ingestor
from .world import World
from .executor import Executor
from .mission import Mission
from .agents import Swarm

log = logging.getLogger("daemon")


def setup_logging():
    config.RUN.mkdir(exist_ok=True)
    h = logging.handlers.RotatingFileHandler(config.LOG_PATH, maxBytes=5_000_000, backupCount=3)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S")
    h.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout); sh.setFormatter(fmt)
    logging.basicConfig(level=logging.INFO, handlers=[h, sh])
    for noisy in ("httpx", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def swarm_worker(digest_text, out_q):
    try:
        st = Store()                                  # own sqlite connection for this thread
        res = Swarm(st).run_round(digest_text)
        out_q.put(res)
    except Exception as e:
        logging.getLogger("swarm").warning("round failed: %s", e)
        out_q.put(None)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--once", action="store_true", help="single loop iteration (tests)")
    ap.add_argument("--llm-now", action="store_true", help="run a swarm round immediately at start")
    args = ap.parse_args(argv)
    setup_logging()
    lock.acquire_or_exit()
    if config.STOP_FILE.exists():
        log.error("run/STOP exists - remove it to start"); return 2
    store = Store()
    api = Api()
    world = World(store, api)
    ing = Ingestor(api, store)
    ex = Executor(api, store, world, live_flag=args.live)
    mission = Mission(store, world)
    q = queue.Queue()
    swarm_thread = None
    last_round_tick = store.get("last_round_tick", 0) if not args.llm_now else -10**9
    last_hb = -10**9
    log.info("daemon start: mode=%s live_file=%s llm=%s", "LIVE-armed" if args.live else "DRY-RUN", config.LIVE_FILE.exists(), not args.no_llm)
    while True:
        t0 = time.time()
        if config.STOP_FILE.exists():
            log.warning("run/STOP found - exiting"); break
        try:
            new = ing.poll()
            tick = world.tick
            world.refresh(tick)
            for p in new:
                if p["kind"] in ("event", "dm_received"):
                    log.info("%s t%s: %s", p["kind"], p["tick"], json.dumps(p["data"])[:400])
                elif p["kind"] == "flight_playback":
                    d = p["data"]; log.info("FLIGHT t%s %s %s: %s", p["tick"], d.get("phase"), d.get("outcome"), d.get("diagnostic"))
                    store.snap_put("last_flight_" + str(d.get("phase")), p["tick"], {k: v for k, v in d.items() if k not in ("telemetry", "booster_telemetry")})
            if store.get("need_resync", False) and any(p["kind"] == "telemetry_pulse" for p in new):
                ex.reset()
                mission.resync()
                store.set("need_resync", False)
            done = ex.reconcile()
            if done:
                mission.on_result(done)
            paused = config.PAUSE_FILE.exists()
            if not paused:
                sample = config.RUN / "DUTY_SAMPLE"
                if ex.is_live() and not ex.busy() and world.whoami().get("company_id") == config.COMPANY_ID:
                    try:
                        if sample.is_file():
                            phase = sample.read_text().strip()
                            if phase != "rollout":
                                api.sample_duty(store, tick, phase)
                        if not mission.s.get("hold") and rollout.should_sample(world):
                            api.sample_duty(store, tick, "rollout")
                    except Exception as e:
                        log.warning("duty sample failed: %s", type(e).__name__)
                for prop in salesdesk.proposals(world):
                    st, info = ex.submit(prop)
                    if st not in ("duplicate", "busy"):
                        log.info("salesdesk %s -> %s %s", prop["id"], st, str(info)[:200])
                if not ex.busy():
                    prop = mission.next_proposal()
                    # Housekeeping only. Never change a deployment step or preempt a proposal.
                    if not prop and ex.is_live() and not mission.s.get("hold"):
                        prop = duty.proposal(world)
                    if prop:
                        st, info = ex.submit(prop)
                        mission.on_submit(prop, st, info)
                        if st not in ("duplicate", "busy"):
                            log.info("mission %s -> %s %s", prop["id"], st, str(info)[:300])
                # swarm results
                try:
                    res = q.get_nowait()
                    swarm_thread = None
                    if res:
                        store.set("swarm_last", {"tick": tick, "result": res})
                        c = res.get("commander") or {}
                        log.info("SWARM commander: advice=%s build_more=%s :: %s", c.get("mission_advice"), c.get("build_more_pods"), str(c.get("assessment"))[:500])
                        mission.on_advice(c)
                        for prop in res.get("proposals") or []:
                            if ex.busy():
                                break
                            st, info = ex.submit(prop)
                            log.info("swarm proposal %s -> %s %s", prop["id"], st, str(info)[:300])
                except queue.Empty:
                    pass
                if (not args.no_llm and swarm_thread is None and tick - last_round_tick >= config.LLM_ROUND_EVERY_TICKS
                        and store.llm_spend() < config.LLM_BUDGET_USD):
                    last_round_tick = tick; store.set("last_round_tick", tick)
                    dtext = digest.to_text(digest.build(world, store, mission.status()))
                    swarm_thread = threading.Thread(target=swarm_worker, args=(dtext, q), daemon=True)
                    swarm_thread.start()
                    log.info("swarm round started at tick %s (llm spend so far $%.2f)", tick, store.llm_spend())
            if tick - last_hb >= 20:
                last_hb = tick
                log.info("HB tick=%s cash=%.0f nev=%.0f rev=%.0f mission=%s live=%s paused=%s inflight=%s",
                         tick, world.cash(), world.nev(), world.revenue_total(), mission.status().get("step"), ex.is_live(), paused, bool(ex.inflight))
        except Exception as e:
            log.exception("loop error: %s", e)
            time.sleep(2.0)
        if args.once:
            break
        time.sleep(max(0.3, 2.5 - (time.time() - t0)))
    api.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
