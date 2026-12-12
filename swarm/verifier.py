"""Deterministic (non-LLM) verifier between any proposer (mission playbook, sales desk, LLM swarm) and the Executor.
verify(proposal, world, store) -> Verdict(ok, reasons, est_cost). A proposal = {"id","source","actions":[...],"rationale"}."""
import re
from dataclasses import dataclass, field
from . import config, rollout, salvage
from .mission import supply_clear
from .vmlint import lint_source

REQUIRED = {
    "register_blueprint": ["name", "frame", "modules"],
    "design_parametric_vehicle": ["name"],
    "upload_flight_software": ["name", "phase", "source"],
    "bind_flight_software": ["assembly_id", "phase", "program_id"],
    "upload_site_autonomy": ["name", "source"],
    "bind_site_autonomy": ["assembly_id", "program_id"],
    "build_assembly": ["blueprint_id", "node_id"],
    "deploy_kit": ["kit_id"],
    "repair_assembly": ["assembly_id"],
    "refuel_assembly": ["assembly_id"],
    "dock_assemblies": ["primary_assembly_id", "secondary_assembly_id"],
    "undock_assembly": ["assembly_id"],
    "launch_transit": ["assembly_id"],
    "set_policy": ["assembly_id"],
    "spot_trade": ["node_id", "commodity", "delta_tonnes"],
    "cancel_market_order": ["order_id"],
    "repay_credit": ["amount"],
    "publish_service_listing": ["service_kind", "node_id", "unit_price", "capacity", "description"],
    "cancel_listing": ["listing_id"],
    "accept_p2p_contract": ["contract_id"],
    "set_earth_pad_tariff": ["spaceport_id", "public_access"],
    "set_utility_tariff": ["assembly_id", "tariff"],
    "cancel_queued_command": ["command_id"],
    "send_comms": ["topic", "body"],
}
ALLOWED = set(REQUIRED)
DENIED = {"scrap_assembly", "repack_assembly", "delete_blueprint", "delete_flight_software", "delete_site_autonomy",
          "draw_credit", "transfer_cargo", "transfer_power", "transfer_propellant", "set_trusted_peers", "build_earth_pad",
          "propose_p2p_contract", "propose_consortium", "claim_consortium_leg", "fire_mass_driver", "buy_depot_fuel",
          "subscribe_power_grid", "set_peering_policy", "commission_shipyard_build", "earth_surface_transfer",
          "post_market_order", "submit_rfp_bid", "cancel_p2p_proposal", "scan_surface_swathe"}
ID_FIELDS = ["assembly_id", "primary_assembly_id", "secondary_assembly_id", "from_assembly_id", "blueprint_id",
             "program_id", "kit_id", "node_id", "destination_node", "spaceport_id", "contract_id", "listing_id"]
PLACEHOLDER = re.compile(r"(<[^>]+>|\bTBD\b|\bTODO\b|placeholder|your[_-]|xxx+|\?\?\?|example)", re.I)
COMMODITIES = {"regolith", "water_ice", "lox", "lh2", "rp1", "lch4", "xenon", "metals", "silicon", "rare_earths", "refined_rare",
               "structural_parts", "avionics", "thorium_isotopes", "pgms", "zero_g_semiconductors", "zblan_fiber", "zero_g_biopharma"}


@dataclass
class Verdict:
    ok: bool
    reasons: list = field(default_factory=list)
    est_cost: float = 0.0


def blueprint_cost(world, modules, frame=None):
    mods = world.modules()
    kinds = list(modules) + ([frame] if frame else [])
    total = 0.0
    for k in kinds:
        m = mods.get(k)
        if m is None:
            return None
        total += float(m.get("import_cost") or 0)
    return total * float(world.spaceport().get("manufacturing_cost_mult") or 1.0)


def estimate_cost(a, world):
    """Conservative $ estimate for one action (None = cannot estimate -> reject)."""
    k = a.get("kind")
    if k == "spot_trade":
        d = float(a.get("delta_tonnes") or 0)
        if d <= 0:
            return 0.0
        p = world.spot_price(a.get("commodity"))
        return None if p is None else d * p * 1.25
    if k == "build_assembly":
        bp = a.get("blueprint_id")
        reg = world.registry["blueprints"]
        ent = reg.get(bp) or next((v for v in reg.values() if isinstance(v, dict) and v.get("id") == bp), None)
        if not ent or ent.get("est_cost") is None:
            return None
        return float(ent["est_cost"]) * (1.08 if a.get("insured") else 1.0) * 1.05
    if k == "repair_assembly":
        return 20_000.0
    return 0.0


def node_ok(world, node):
    """Debris gate. Safe = collision risk <= DEBRIS_MAX_RISK_PCT, or (human signoff signoffs/LEO_OK) leo_return while
    its debris field is nearly empty (wear follows debris tonnes; the field refills when a hulk shatters)."""
    risk = world.node_risk(node)
    if risk is None:
        return False, "unknown node risk"
    if world.tick - world.store.snap_tick("catalog") > 150:
        return False, "DEBRIS GATE: catalog snapshot is stale"
    if risk <= config.DEBRIS_MAX_RISK_PCT:
        return True, ""
    n = world.nodes().get(node) or {}
    deb = float(n.get("orbital_debris_t") if n.get("orbital_debris_t") is not None else 1e9)
    if node in ("meo_ring", "geo_ring") and deb <= config.DEEP_MAX_DEBRIS_T and risk <= config.DEEP_MAX_RISK_PCT:
        return True, ""
    if node == "leo_return" and (config.SIGNOFFS / "LEO_OK").exists() and deb <= config.LEO_MAX_DEBRIS_T and risk <= config.LEO_MAX_RISK_PCT:
        return True, ""
    return False, f"DEBRIS GATE: {node} collision_risk {risk:.1f}% debris {deb:.2f} t"


def big_spend_limit():
    try:
        return float(config.BIGSPEND_FILE.read_text().strip() or 0)
    except Exception:
        return 0.0


SWARM_OK = {"send_comms", "publish_service_listing", "cancel_listing", "repay_credit", "accept_p2p_contract", "cancel_queued_command"}
LAUNCH_DESTS = {"leo_return", "meo_ring", "geo_ring"}


def verify(proposal, world, store) -> Verdict:
    reasons, total = [], 0.0
    trusted = proposal.get("source") in ("mission", "salesdesk", "test")
    actions = proposal.get("actions")
    if not isinstance(actions, list) or not (1 <= len(actions) <= 16):
        return Verdict(False, ["proposal must carry 1..16 actions"])
    ids = world.known_ids()
    tick = world.tick
    for i, a in enumerate(actions):
        tag = f"a[{i}]"
        if not isinstance(a, dict) or "kind" not in a:
            reasons.append(f"{tag}: not an action object"); continue
        k = a["kind"]
        if k == "bind_site_autonomy" and a.get("program_id") in (
                config.DUTY_TRIAL_PROGRAM, (store.get("duty_trial") or {}).get("program")):
            if len(actions) != 1 or proposal.get("id") != "hk-duty-bind":
                reasons.append(f"{tag}: duty rollout requires one dedicated bind")
        if k == "scrap_assembly":
            aid = a.get("assembly_id")
            if (aid and proposal.get("id") == "hk-wreck-" + aid and proposal.get("source") == "mission"
                    and len(actions) == 1 and set(a) == {"kind", "assembly_id"} and aid == salvage.next_wreck(world)):
                continue
            # Only the mission may scrap its own registered spent stage.
            ent = world.registry["assemblies"].get(a.get("assembly_id")) or {}
            live = world.assemblies().get(a.get("assembly_id")) or {}
            if not (proposal.get("source") == "mission" and ent.get("spent_stage") and live and not str(live.get("node_id", "")).startswith("earth")
                    and set(a) == {"kind", "assembly_id"}):
                reasons.append(f"{tag}: kind 'scrap_assembly' is denied (only registered spent stages, by the mission)")
            continue
        if k in DENIED:
            reasons.append(f"{tag}: kind '{k}' is denied"); continue
        if k not in ALLOWED:
            reasons.append(f"{tag}: kind '{k}' not on allowlist"); continue
        if not trusted and k not in SWARM_OK:
            reasons.append(f"{tag}: kind '{k}' may only be proposed by the deterministic mission playbook"); continue
        for f in REQUIRED[k]:
            if a.get(f) in (None, ""):
                reasons.append(f"{tag} {k}: missing required field '{f}'")
        for f, v in a.items():
            if isinstance(v, str) and f != "source" and f != "body" and f != "description" and PLACEHOLDER.search(v):
                reasons.append(f"{tag} {k}: field '{f}' looks like a placeholder: {v[:40]!r}")
        for f in ID_FIELDS:
            v = a.get(f)
            if v is None:
                continue
            if k in ("register_blueprint", "design_parametric_vehicle"):
                continue
            if v not in ids:
                reasons.append(f"{tag} {k}: {f}={v!r} is not a known id")
        c = estimate_cost(a, world)
        if c is None:
            reasons.append(f"{tag} {k}: cannot estimate cost (unknown blueprint/commodity)"); c = 0.0
        total += c
        reasons += _gates(tag, a, world, store, proposal.get("source"))
    # ---- spend caps ----
    if total > 0:
        limit = max(config.CAP_PER_PROPOSAL, big_spend_limit()) if trusted else config.CAP_PER_PROPOSAL
        if total > limit:
            reasons.append(f"spend ${total:,.0f} > per-proposal cap ${limit:,.0f} (human must raise signoffs/BIG_SPEND)")
        tick_spend = store.spend_since_tick(tick)
        if tick_spend + total > max(config.CAP_PER_TICK, limit):
            reasons.append(f"per-tick cap: already ${tick_spend:,.0f} this tick")
        if world.revenue_total() <= 0 and store.spend_total() + total > config.CAP_PRE_REVENUE:
            reasons.append(f"pre-revenue cap ${config.CAP_PRE_REVENUE:,.0f} reached (spent ${store.spend_total():,.0f})")
        if world.nev() < config.NEV_FLOOR_FRAC * config.START_NEV:
            reasons.append(f"NEV floor: {world.nev():,.0f} < {config.NEV_FLOOR_FRAC:.0%} of start - spending paused")
        if total > world.cash():
            reasons.append(f"insufficient cash ${world.cash():,.0f} for ${total:,.0f}")
    return Verdict(not reasons, reasons, total)


def _gates(tag, a, world, store, source=None):
    r, k = [], a["kind"]
    reg = world.registry
    if k == "bind_site_autonomy":
        name = config.DUTY_TRIAL_PROGRAM
        pid = (reg["programs"].get(name) or {}).get("id")
        trial = store.get("duty_trial") or {}
        if a.get("program_id") in (name, pid, trial.get("program")):
            aid = a.get("assembly_id")
            if not (source == "mission" and pid and a.get("program_id") == pid == trial.get("program")
                    and aid and rollout.signed("DUTY_CANARY") == trial.get("target")
                    and (aid == trial.get("target") or aid == rollout.next_target(world))):
                r.append(f"{tag}: duty trial restricted to the canary or next qualified pod")
    if k in ("upload_flight_software", "upload_site_autonomy"):
        entry = "step" if k == "upload_flight_software" else "step_site"
        for v in lint_source(a.get("source") or "", entry):
            r.append(f"{tag} {k}: lint: {v}")
    if k == "spot_trade":
        if a.get("commodity") not in COMMODITIES:
            r.append(f"{tag}: unknown commodity")
        if float(a.get("delta_tonnes") or 0) <= 0:
            r.append(f"{tag}: only purchases are allowed")
        if abs(float(a.get("delta_tonnes") or 0)) > 500:
            r.append(f"{tag}: |delta_tonnes| > 500")
        if not str(a.get("node_id", "")).startswith("earth"):
            r.append(f"{tag}: spot_trade only at Earth pads")
    if k == "build_assembly":
        if not str(a.get("node_id", "")).startswith("earth_"):
            r.append(f"{tag}: cash builds only at Earth spaceports")
        if a.get("use_local_fabrication"):
            r.append(f"{tag}: local fabrication not supported by this daemon")
    if k == "deploy_kit":
        kit = reg["kits"].get(a.get("kit_id")) or {}
        node = kit.get("node_id")
        if node is None or world.node_risk(node) is None:
            r.append(f"{tag}: kit location unknown - cannot clear debris gate")
        elif str(node).startswith("earth"):
            r.append(f"{tag}: refusing to deploy a kit on Earth")
        elif not node_ok(world, node)[0]:
            r.append(f"{tag}: {node_ok(world, node)[1]}")
    if k == "launch_transit":
        asm = world.assemblies().get(a.get("assembly_id")) or reg["assemblies"].get(a.get("assembly_id")) or {}
        src = asm.get("node_id") or ""
        dst = a.get("destination_node")
        if not dst:
            r.append(f"{tag}: destination_node required (land-anywhere not supported)")
        elif dst not in LAUNCH_DESTS:
            r.append(f"{tag}: destination {dst} is not one of {sorted(LAUNCH_DESTS)}")
        if a.get("weather_override"):
            r.append(f"{tag}: weather_override is forbidden")
        if str(src).startswith("earth") or src == "":
            # ---- Earth surface launch ----
            if not config.LAUNCH_FILE.exists():
                r.append(f"{tag}: launch needs human signoff file signoffs/LAUNCH_GO")
            az = a.get("launch_azimuth_deg")
            sp = world.spaceport()
            if az is None or not (float(sp.get("min_azimuth_deg", 0)) <= float(az) <= float(sp.get("max_azimuth_deg", 360))):
                r.append(f"{tag}: launch_azimuth_deg {az} missing or outside corridor")
            ts = reg["teststand"].get("flight") or {}
            if not ts.get("passed") or ts.get("spaceport_id") != config.HOME_PAD:
                r.append(f"{tag}: no passing flight test-stand run from {config.HOME_PAD} on record")
            elif az is not None and abs(float(ts.get("azimuth_deg", -999)) - float(az)) > 0.6:
                r.append(f"{tag}: azimuth {az} differs from qualified azimuth {ts.get('azimuth_deg')}")
            if (world.weather().get("clearance") or "unknown") != "clear":
                r.append(f"{tag}: weather is '{world.weather().get('clearance')}' (need clear)")
            if not asm.get("flight_sw_bound") and not reg["notes"].get("flight_sw_bound"):
                r.append(f"{tag}: no flight software bound on record")
        else:
            if a.get("tof_hours") is None:
                r.append(f"{tag}: orbital transfer requires explicit tof_hours")
        if dst:
            risk = world.node_risk(dst)
            final = reg["notes"].get("final_node")
            if risk is None:
                r.append(f"{tag}: unknown destination risk")
            elif ({"avionics", "structural_parts"}.intersection(a.get("cargo") or {})
                  and not a.get("kits") and source == "mission" and dst == "leo_return"):
                if not supply_clear(world):
                    r.append(f"{tag}: DEBRIS GATE: spares require fresh leo_return debris <= 10 t")
            elif not node_ok(world, dst)[0] and not (str(src).startswith("earth") and final and node_ok(world, final)[0]):
                r.append(f"{tag}: DEBRIS GATE: destination {dst} risk {risk:.1f}% and no safe final_node planned")
    if k == "set_policy":
        for f in ("power_beam_target_company", "power_beam_target_node", "recipe", "extract_target"):
            if a.get(f) is not None:
                r.append(f"{tag}: set_policy field '{f}' is not allowed")
        if a.get("enabled") is False:
            r.append(f"{tag}: disabling an assembly is not allowed")
        dc = a.get("duty_cycle")
        if dc is not None and not (0 <= float(dc) <= 1.0):
            r.append(f"{tag}: duty_cycle outside 0..1 (overdrive forbidden)")
    if k == "accept_p2p_contract":
        c = next((c for c in world.contracts() if (c.get("id") or c.get("contract_id")) == a.get("contract_id")), None)
        if c is None:
            r.append(f"{tag}: contract not found in /v1/p2p/contracts")
        else:
            from .salesdesk import contract_acceptable
            ok, why = contract_acceptable(c, world)
            if not ok:
                r.append(f"{tag}: sales desk rejects contract: {why}")
    if k == "send_comms":
        if len(str(a.get("body", ""))) > 600:
            r.append(f"{tag}: comms body too long")
    if k == "publish_service_listing":
        if float(a.get("unit_price") or 0) <= 0:
            r.append(f"{tag}: listing price must be > 0")
    if k == "repay_credit":
        if float(a.get("amount") or 0) > world.debt() + 1:
            r.append(f"{tag}: repay exceeds debt")
    return r
