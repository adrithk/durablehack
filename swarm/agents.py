"""Fable swarm: specialist workers propose, a commander merges and ranks by expected NEV gain per $ at risk.
All output is JSON-schema constrained; nothing here can POST - proposals go through the deterministic verifier."""
import json, logging
from . import config

log = logging.getLogger("swarm")

RULES = """You are part of the autonomous ground-segment swarm of Team UAV (company co-38275, pad earth_wenchang) in the Space Race sim.
Score = Net Economic Value (NEV) at tick 10080. Idle NEV is $4.16M and most teams that flew are BELOW idle, so every dollar spent must raise
final NEV after counting the risk it fails. Hard-won lessons from this match:
- Every LEO node is a debris field (collision_risk_pct 40-100%): an ACTIVE assembly there dies in ~100 ticks. Packed kits are immune. Only deploy at nodes with risk <= 6% (meo_ring, geo_ring, lunar_gateway, eml*).
- Polling telemetry/state costs money; we only use free feeds. Buy propellant/inputs just before use. Never retry a partially-failed batch with a new key.
- P2P listings (licences, intel) have earned ~$0 for everyone; RFP bidding is closed. Real money = macro export sectors (beamed_energy, orbital_compute) from long-lived pods.
- A deterministic mission playbook executes the launch pipeline. You do NOT need to re-propose its steps. Your job is to catch problems, tune parameters, and find extra NEV.
- A deterministic verifier rejects: unknown ids, placeholder ids, denied kinds (scrap/repack/delete/draw_credit/transfer_*/set_trusted_peers/build_earth_pad/propose_p2p_contract/post_market_order/submit_rfp_bid),
  spend over caps, deploys/launches into debris, un-linted uploads. Only reference ids that literally appear in the digest. If you have nothing worth doing, return an empty proposals list - that is a good answer.
Allowed action kinds: register_blueprint, design_parametric_vehicle, upload_flight_software, bind_flight_software, upload_site_autonomy, bind_site_autonomy, build_assembly,
deploy_kit, repair_assembly, refuel_assembly, launch_transit, set_policy, spot_trade, cancel_market_order, repay_credit, publish_service_listing, cancel_listing,
accept_p2p_contract, set_earth_pad_tariff, set_utility_tariff, cancel_queued_command, send_comms.
Be terse. Numbers over prose."""

ROLES = {
    "revenue": ("medium", "ROLE revenue & markets analyst: read macro prices/saturation and our revenue slope. Is each revenue pod earning what it should? "
                "Project $/tick and payback for one MORE pod of each type at the safest node given current saturation. Recommend build-more / hold / stop with numbers."),
    "ops": ("medium", "ROLE ops/FDIR: inspect assemblies (health, bus_temp_k, power_ratio, has_fault, link_tier), recent events, failed/unconfirmed receipts and the mission status. "
            "Flag anything dying or stuck and propose the minimal corrective action (e.g. set_policy duty_cycle down/up, enabled). Check debris risk trend at nodes we occupy or plan to use."),
    "services": ("low", "ROLE services & sales: zero-cost income only (set_earth_pad_tariff with public_access, publish_service_listing for things we truly have). "
                 "Check incoming contracts/DMs. Do not propose anything that costs money or commits us to deliver goods."),
    "intel": ("low", "ROLE competitive intel: from leaderboard_top and macro supply, infer what the leaders are doing and what threatens our plan (saturation, debris cascades). "
              "Usually propose nothing; give 3 bullet findings."),
}

ACTION_SCHEMA = {"type": "object", "additionalProperties": True, "properties": {"kind": {"type": "string"}}, "required": ["kind"]}
PROPOSAL_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "description": "short unique slug, e.g. ops-throttle-pod1"},
        "rationale": {"type": "string"},
        "expected_nev_gain_usd": {"type": "number"},
        "cost_usd": {"type": "number"},
        "p_success": {"type": "number"},
        "actions_json": {"type": "string", "description": "JSON array of action objects exactly as the API expects them"},
    },
    "required": ["id", "rationale", "expected_nev_gain_usd", "cost_usd", "p_success", "actions_json"],
}
WORKER_SCHEMA = {"type": "object", "additionalProperties": False,
                 "properties": {"findings": {"type": "array", "items": {"type": "string"}},
                                "proposals": {"type": "array", "items": PROPOSAL_SCHEMA}},
                 "required": ["findings", "proposals"]}
COMMANDER_SCHEMA = {"type": "object", "additionalProperties": False,
                    "properties": {"assessment": {"type": "string"},
                                   "mission_advice": {"type": "string", "enum": ["continue", "hold", "abort"]},
                                   "build_more_pods": {"type": "integer", "description": "how many additional pods the playbook should build now (0-3)"},
                                   "ranked": {"type": "array", "items": PROPOSAL_SCHEMA}},
                    "required": ["assessment", "mission_advice", "build_more_pods", "ranked"]}


class Budget(Exception):
    pass


class Swarm:
    def __init__(self, store, client=None):
        self.store = store
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def _call(self, role, effort, system_blocks, user_text, schema, max_tokens=6000):
        if self.store.llm_spend() >= config.LLM_BUDGET_USD:
            raise Budget(f"LLM budget ${config.LLM_BUDGET_USD} exhausted")
        with self.client.beta.messages.stream(
            model=config.LLM_MODEL, max_tokens=max_tokens,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            system=system_blocks,
            messages=[{"role": "user", "content": user_text}],
        ) as stream:
            msg = stream.get_final_message()
        u = msg.usage
        cr, cw = getattr(u, "cache_read_input_tokens", 0) or 0, getattr(u, "cache_creation_input_tokens", 0) or 0
        usd = (u.input_tokens * config.PRICE_IN + u.output_tokens * config.PRICE_OUT + cr * config.PRICE_CACHE_READ + cw * config.PRICE_CACHE_WRITE) / 1e6
        self.store.llm_add(role, u.input_tokens, u.output_tokens, cr, cw, usd)
        if msg.stop_reason == "refusal":
            log.warning("%s: refusal", role)
            return None
        if msg.stop_reason == "max_tokens":
            log.warning("%s: hit max_tokens", role)
            return None
        text = "".join(b.text for b in msg.content if b.type == "text")
        try:
            return json.loads(text)
        except Exception:
            log.warning("%s: unparseable output", role)
            return None

    def run_round(self, digest_text, roles=None):
        """One strategy round. Returns {"workers": {...}, "commander": {...}, "proposals": [normalized]}."""
        # shared prefix (rules + digest) is identical for all calls in the round -> cached after the first call
        system = [{"type": "text", "text": RULES},
                  {"type": "text", "text": "SITUATION DIGEST (JSON):\n" + digest_text, "cache_control": {"type": "ephemeral"}}]
        workers = {}
        for role in (roles or list(ROLES)):
            effort, brief = ROLES[role]
            try:
                workers[role] = self._call(role, effort, system, brief + "\nReturn findings (<=5 short bullets) and proposals (usually 0-1).", WORKER_SCHEMA, 4000)
            except Budget as e:
                log.warning(str(e)); break
            except Exception as e:
                log.warning("worker %s failed: %s", role, e)
        merged = {r: w for r, w in workers.items() if w}
        commander = None
        try:
            commander = self._call(
                "commander", "high", system,
                "ROLE commander. Worker reports:\n" + json.dumps(merged, separators=(",", ":")) +
                "\nMerge, drop anything dubious or duplicative of the playbook, and rank surviving proposals by expected NEV gain per dollar at risk "
                "(expected_nev_gain_usd * p_success - cost_usd * (1 - p_success)). Give mission_advice for the playbook and build_more_pods (0 unless a deployed pod has "
                "PROVEN revenue and payback at current prices is < 25% of ticks_left). Keep at most 3 proposals; zero is fine.", COMMANDER_SCHEMA, 6000)
        except Budget as e:
            log.warning(str(e))
        except Exception as e:
            log.warning("commander failed: %s", e)
        return {"workers": workers, "commander": commander, "proposals": normalize((commander or {}).get("ranked") or [])}


def normalize(ranked):
    out = []
    for p in ranked[:3]:
        try:
            actions = json.loads(p.get("actions_json") or "[]")
        except Exception:
            continue
        if not isinstance(actions, list) or not actions:
            continue
        out.append({"id": "llm-" + "".join(c for c in str(p.get("id", "x")) if c.isalnum() or c in "-_")[:40], "source": "swarm",
                    "rationale": str(p.get("rationale", ""))[:400], "actions": actions,
                    "ev": (p.get("expected_nev_gain_usd") or 0) * (p.get("p_success") or 0) - (p.get("cost_usd") or 0) * (1 - (p.get("p_success") or 0))})
    out.sort(key=lambda x: -x["ev"])
    return out
