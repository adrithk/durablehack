"""One optional, sticky pod trial. Only the daemon's executor sends these proposals."""
import hashlib

from . import config
from .executor import idem_key
from .mission import LEO, SITE_PROG

TRIAL = config.DUTY_TRIAL_PROGRAM
SOURCE = config.ROOT / "site_sw/pod_fdir_v3.py"


def _proposal(step, action):
    return {"id": "hk-duty-" + step, "source": "mission", "actions": [action],
            "rationale": "single-pod coolant trial " + step}


def _receipt(store, prop):
    return store.journal_get(idem_key(prop["id"], prop["actions"]))


def proposal(world):
    """Called on idle live ticks only. Confirm upload before binding by created ID.

    Persist the first target and code hash. No implicit retarget, auto-promotion
    or new idempotency key on restart. Removing the signoff requests v2 back.
    """
    store = world.store
    trial = store.get("duty_trial")
    flag = config.SIGNOFFS / "DUTY_CANARY"
    requested = flag.read_text().strip() if flag.is_file() else ""
    if not trial and not requested:
        return None
    identity = world.whoami()
    if (identity.get("company_id") != config.COMPANY_ID or store.get("need_resync")
            or not 0 <= world.tick - identity.get("tick", -100) <= 8):
        return None
    target = trial["target"] if trial else requested
    a = world.assemblies().get(target) or {}
    if (a.get("node_id") != LEO or a.get("in_transit") or a.get("link_tier") != "high_gain_pass"
            or not str(a.get("label", "")).startswith("uav_kit_")):
        return None
    prior = (world.registry["programs"].get(SITE_PROG[0]) or {}).get("id")
    if not prior:
        return None
    if trial and trial.get("program"):
        bind = _proposal("bind", {"kind": "bind_site_autonomy", "assembly_id": target, "program_id": trial["program"]})
        row = _receipt(store, bind)
        if row:
            if row["status"] == "confirmed" and (requested != target or (a.get("bus_temp_k") or 0) > 325):
                restore = _proposal("restore", {"kind": "bind_site_autonomy", "assembly_id": target, "program_id": trial["prior"]})
                if not _receipt(store, restore):
                    return restore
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
