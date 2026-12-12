"""One confirmed pod per observation window. Derive progress from the durable journal."""
import hashlib

from . import config
from .mission import LEO, SITE_PROG, max_pods

INTERVAL = 160
SAMPLE_GAP = 40
MAX_AGE = 6


def signed(name):
    try:
        return (config.SIGNOFFS / name).read_text().strip()
    except OSError:
        return ""


def enabled(world, trial):
    return (trial.get("program") and signed("DUTY_ROLLOUT") == trial["program"]
            and signed("DUTY_CANARY") == trial["target"]
            and world.whoami().get("company_id") == config.COMPANY_ID
            and 0 <= world.tick - world.whoami().get("tick", -100) <= 8
            and not world.store.get("need_resync") and world.tick < config.MATCH_END_TICK)


def bindings(store):
    rows = store.db.execute(
        "SELECT * FROM journal WHERE idem LIKE 'uav-hk-duty-bind-%' ORDER BY tick, rowid")
    return [store._j(r) for r in rows]


def should_sample(world):
    store = world.store
    if world.tick - store.get("telemetry_last_tick", -100) < SAMPLE_GAP:
        return False
    if not enabled(world, store.get("duty_trial", {})):
        return False
    rows = bindings(store)
    return (0 < len(rows) < max_pods() and all(r["status"] == "confirmed" for r in rows)
            and not store.db.execute("SELECT 1 FROM journal WHERE idem LIKE 'uav-hk-duty-restore-%'").fetchone())


def _safe(pulse, sample):
    hw = sample.get("hardware") or {}
    return (pulse.get("node_id") == LEO and not pulse.get("in_transit")
            and pulse.get("link_tier") == "high_gain_pass"
            and pulse.get("label") == sample.get("label")
            and not pulse.get("has_fault", True) and not sample.get("active_fault")
            and (pulse.get("power_ratio") or 0) >= .98
            and (sample.get("last_power_ratio") or 0) >= .98
            and (sample.get("last_thermal_ratio") or 0) >= .98
            and (pulse.get("battery_kwh") or 0) >= 120
            and (sample.get("battery_kwh") or 0) >= 120
            and 260 <= (pulse.get("bus_temp_k") or 0) < 310
            and 260 <= (hw.get("bus_temp_k") or 0) < 310)


def _steady(store, active, previous, tick):
    """Require continuous good power and thermal readings between the two full samples."""
    frames = store.packets(kind="telemetry_pulse", since_tick=previous, limit=80)
    if {p["tick"] for p in frames} != set(range(previous, tick + 1)):
        return False
    for frame in frames:
        observed = {a["assembly_id"]: a for a in frame["data"].get("assemblies") or []
                    if a.get("assembly_id") in active}
        if set(observed) != active:
            return False
        for pod in observed.values():
            if (pod.get("has_fault", True) or (pod.get("power_ratio") or 0) < .98
                    or (pod.get("battery_kwh") or 0) < 120
                    or not 260 <= (pod.get("bus_temp_k") or 0) < 310):
                return False
    return True


def next_target(world):
    """Pure selection, checked again by the verifier. Stale/missing data pauses expansion."""
    store = world.store
    trial = store.get("duty_trial", {})
    if (not enabled(world, trial) or not 0 <= world.tick - store.snap_tick("duty_rollout") <= MAX_AGE
            or not 0 <= world.tick - (store.latest("telemetry_pulse") or {}).get("tick", -100) <= 2):
        return None
    previous = store.snap_tick("duty_previous")
    # The stream and the full read can straddle a tick boundary.
    if not SAMPLE_GAP - 2 <= store.snap_tick("duty_rollout") - previous <= SAMPLE_GAP + 10:
        return None
    rows = bindings(store)
    if (not rows or len(rows) >= max_pods() or store.get("inflight")
            or store.snap_tick("duty_rollout") - rows[-1]["tick"] < INTERVAL
            or store.db.execute("SELECT 1 FROM journal WHERE idem LIKE 'uav-hk-duty-restore-%'").fetchone()
            or (world.registry["programs"].get(SITE_PROG[0]) or {}).get("id") != trial["prior"]
            or hashlib.sha256((config.ROOT / "site_sw/pod_fdir_v3.py").read_bytes()).hexdigest() != trial["sha256"]):
        return None
    sample = store.snap("duty_rollout") or {}
    earlier = store.snap("duty_previous") or {}
    live = world.assemblies()
    mission = store.get("mission", {})
    earning = {p["asm"]: p.get("kit") for p in mission.get("pods", {}).values()
               if p.get("asm") and p.get("status") == "earning" and not p.get("kind")}
    if mission.get("hold") or rows[0]["actions"][0].get("assembly_id") != trial["target"]:
        return None
    active = set()
    proven = set()
    for row in rows:
        action = row["actions"][0]
        aid = action.get("assembly_id")
        if (row["status"] != "confirmed" or len(row["receipts"]) != 1 or not row["receipts"][0].get("ok")
                or action.get("program_id") != trial["program"] or aid in active or aid not in earning):
            return None
        active.add(aid)
        for index, snapshot in enumerate((earlier, sample)):
            pod = snapshot.get(aid, {})
            mem = pod.get("site_autonomy_mem") or {}
            if (earning[aid] != pod.get("label") or pod.get("site_autonomy_program_id") != trial["program"]
                    or not _safe(live.get(aid, {}), pod) or not 0 < (mem.get("peak_k") or 0) < 315
                    or (mem.get("ticks") or 0) < 60):
                return None
            hw = pod["hardware"]
            duty = (pod.get("policy") or {}).get("duty_cycle")
            stable = (duty == .75 and (mem.get("stable_b") or 0) >= 24 and hw.get("coolant_loop_cmd") == 2
                      and (hw.get("loop_b_kpa") or 0) >= 220 and (pod.get("health") or 0) >= .90)
            if stable:
                proven.add(index)
            # A repaired newest pod can return to normal dual-loop service.
            dual = duty == 1 and hw.get("coolant_loop_cmd") == 3
            if row is rows[-1] and not (stable or dual):
                return None
    if len(proven) != 2 or not _steady(store, active, previous, world.tick):
        return None
    if {k for k, v in sample.items() if v.get("site_autonomy_program_id") == trial["program"]} != active:
        return None
    candidates = []
    for aid, kit in earning.items():
        pod, pulse = sample.get(aid, {}), live.get(aid, {})
        hw = pod.get("hardware") or {}
        if (aid not in active and str(kit).startswith("uav_kit_") and kit == pod.get("label")
                and pod.get("site_autonomy_program_id") == trial["prior"] and _safe(pulse, pod)
                and (pod.get("policy") or {}).get("duty_cycle") == .55 and hw.get("coolant_loop_cmd") == 2
                and (hw.get("loop_b_kpa") or 0) >= 220 and (pulse.get("bus_temp_k") or 0) < 300
                and (pulse.get("health") or 0) >= .95 and (pod.get("health") or 0) >= .95):
            candidates.append((-pod["health"], pulse["bus_temp_k"], aid))
    return min(candidates)[2] if candidates else None
