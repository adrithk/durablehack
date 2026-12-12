"""Salvage only individually signed wrecks, one receipt at a time."""
from . import config
from .mission import LEO


def next_wreck(world):
    try:
        approved = (config.SIGNOFFS / "WRECKS").read_text().split()
    except OSError:
        return None
    store = world.store
    identity = world.whoami()
    if (not approved or identity.get("company_id") != config.COMPANY_ID
            or not 0 <= world.tick - identity.get("tick", -100) <= 8
            or store.get("need_resync") or store.get("inflight")):
        return None
    history = [store._j(r) for r in store.db.execute("SELECT * FROM journal WHERE idem LIKE 'uav-hk-wreck-%'")]
    if any(r["status"] != "confirmed" or len(r["receipts"]) != 1
           or not r["receipts"][0].get("ok") for r in history):
        return None
    done = {r["actions"][0]["assembly_id"] for r in history}
    frames = store.packets(kind="telemetry_pulse", limit=3, desc=True)
    if [p["tick"] for p in frames] != [world.tick, world.tick-1, world.tick-2]:
        return None
    kits = {p.get("asm"): p.get("kit") for p in store.get("mission", {}).get("pods", {}).values()
            if p.get("status") == "earning" and not p.get("kind")}
    for aid in approved:
        if aid in done or not str(kits.get(aid)).startswith("uav_kit_"):
            continue
        if all(any(a.get("assembly_id") == aid and a.get("label") == kits[aid] and a.get("node_id") == LEO
                   and a.get("link_tier") == "high_gain_pass" and a.get("in_transit") is False
                   and a.get("health") == 0 and a.get("power_ratio") == 0
                   for a in f["data"].get("assemblies") or []) for f in frames):
            return aid
    return None
