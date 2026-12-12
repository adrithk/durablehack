"""Pinned trial followed by an optional, separately signed staged rollout."""
import hashlib

from . import config, rollout
from .executor import idem_key
from .mission import LEO, SITE_PROG

TRIAL = config.DUTY_TRIAL_PROGRAM
SOURCE = config.ROOT / "site_sw/pod_fdir_v3.py"


def _proposal(step, action):
    return {"id": "hk-duty-" + step, "source": "mission", "actions": [action],
            "rationale": "loop B duty trial " + step}


def _receipt(store, prop):
    return store.journal_get(idem_key(prop["id"], prop["actions"]))


def _manage(world, trial, requested):
    live = world.assemblies()
    for row in rollout.bindings(world.store):
        aid = row["actions"][0]["assembly_id"]
        a = live.get(aid, {})
        if (row["status"] == "confirmed" and a.get("link_tier") == "high_gain_pass"
                and a.get("node_id") == LEO and not a.get("in_transit")
                and (requested != trial["target"] or (a.get("bus_temp_k") or 0) > 325)):
            restore = _proposal("restore", {"kind": "bind_site_autonomy", "assembly_id": aid,
                                            "program_id": trial["prior"]})
            if not _receipt(world.store, restore):
                return restore
    aid = rollout.next_target(world)
    if aid:
        return _proposal("bind", {"kind": "bind_site_autonomy", "assembly_id": aid,
                                  "program_id": trial["program"]})
    return None


def proposal(world):
    """Called on idle live ticks only. Confirm upload before binding by created ID.

    Persist the first target and code hash. Removing the canary signoff requests v2 back.
    """
    store = world.store
    trial = store.get("duty_trial")
    requested = rollout.signed("DUTY_CANARY")
    if not trial and not requested:
        return None
    identity = world.whoami()
    if (identity.get("company_id") != config.COMPANY_ID or store.get("need_resync")
            or not 0 <= world.tick - identity.get("tick", -100) <= 8):
        return None
    target = trial["target"] if trial else requested
    if trial and trial.get("program"):
        bind = _proposal("bind", {"kind": "bind_site_autonomy", "assembly_id": target, "program_id": trial["program"]})
        if _receipt(store, bind):
            return _manage(world, trial, requested)
    a = world.assemblies().get(target) or {}
    if (a.get("node_id") != LEO or a.get("in_transit") or a.get("link_tier") != "high_gain_pass"
            or not str(a.get("label", "")).startswith("uav_kit_")):
        return None
    prior = (world.registry["programs"].get(SITE_PROG[0]) or {}).get("id")
    if not prior:
        return None
    if (requested != target or (a.get("health") or 0) < 0.90 or a.get("has_fault")
            or (a.get("power_ratio") or 0) < 0.98 or not 260 <= (a.get("bus_temp_k") or 0) < 300):
        return None
    # The high-gain sample must corroborate loop A isolation on this exact pod.
    sample = (store.snap("duty_check") or {}).get(target, {})
    hw = sample.get("hardware") or {}
    if (sample.get("site_autonomy_program_id") != prior or sample.get("label") != a["label"]
            or hw.get("coolant_loop_cmd") != 2 or (hw.get("loop_b_kpa") or 0) < 220
            or not any(p.get("asm") == target and p.get("status") == "earning" and p.get("kit") == a["label"]
                       for p in store.get("mission", {}).get("pods", {}).values())):
        return None
    src = SOURCE.read_text()
    digest = hashlib.sha256(src.encode()).hexdigest()
    if not trial:
        trial = {"target": target, "prior": prior, "sha256": digest}
        store.set("duty_trial", trial)
    if trial["sha256"] != digest or trial["prior"] != prior:
        return None
    if trial.get("program"):
        return bind
    upload = _proposal("upload", {"kind": "upload_site_autonomy", "name": TRIAL, "source": src})
    row = _receipt(store, upload)
    if not row:
        return upload
    if row["status"] == "confirmed" and len(row["receipts"]) == 1:
        receipt = row["receipts"][0]
        pid = receipt.get("created_id")
        if receipt.get("ok") and str(pid).startswith("edge-") and pid != prior:
            world.reg_put("programs", TRIAL, {"id": pid})
            store.set("duty_trial", dict(trial, program=pid))
    return None
