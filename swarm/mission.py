"""Deterministic mission playbook: "LEO-refuelled upper-stage tug".

Per pod:  flight 0 carries the packed pod kit to leo_return on a Starter Lifter (its upper stage becomes the tug);
flights 1..N are zero-payload tankers whose residual hydrolox is pumped into the tug (refuel_assembly from_assembly_id);
after every tanker the tug tries launch_transit -> meo_ring (then geo_ring) with explicit tof_hours and the kit aboard
(failed receipts cost nothing); on arrival: deploy_kit, bind_site_autonomy, set_policy, verify revenue; then replicate.

The mission only PROPOSES. Every proposal goes through verifier + executor (dry-run unless --live and signoffs/LIVE).
Proposal ids are m<pod>f<flight>-<step>-<attempt>; attempt only increments after a failed/unconfirmed result, so the
idempotency key of a step is stable across restarts."""
import logging
from . import config

log = logging.getLogger("mission")

POD_BP = "uav_pod_a"
POD_FRAME = "frame_orbital"
POD_MODULES = ["compute_cluster", "solar_power_transmitter", "solar_array", "solar_array", "radiator", "radiator"]
POD_EST_COST = 211_000.0
TENDER_BP = "uav_tender"                                   # repair tender: a fabricator co-located with the LEO pods
TENDER_MODULES = ["fabricator", "solar_array", "radiator"]  # 8.35 t; in-orbit repair needs a Fabricator at the node
TENDER_EST_COST = 90_000.0
SUPPLY_CARGO = {"avionics": 6.0, "structural_parts": 7.5}  # repair spares: avionics only comes from Earth; parts are cheaper here than a scrapped stage
SUPPLY_EVERY_TICKS = 80                                    # at most one automatic spares flight per this many ticks
SUPPLY_MIN_TICKS_LEFT = 600
SUPPLY_MIN_SICK = 3                                        # pods below 0.8 health before a spares flight is worth it
LIFTER_BP = "bp_starter_lifter_mk1"
LIFTER_EST_COST = 150_000.0
FLIGHT_PROGS = {"ascent": ("uav_ascent", "flight_sw/ascent_v1.py"), "booster_landing": ("uav_booster", "flight_sw/rtls_v1.py")}
SITE_PROG = ("uav_pod_fdir", "site_sw/pod_fdir_v2.py")
LEO = "leo_return"
AZIMUTH = 138.79
FUEL = {"lox": 414.0, "lch4": 90.0, "lh2": 15.7}          # exact proven tank load (lh2 15.8 is rejected)
BUY = {"lox": 414.5, "lch4": 90.5, "lh2": 16.0}
TOF = {"meo_ring": [10.0, 12.0, 16.0, 8.0, 7.0, 6.0, 5.0, 3.0], "geo_ring": [5.3, 8.0, 12.0, 6.5, 16.0]}
MODES = [None, "lambert", "hohmann"]
MAX_TANKERS = 6
TRY_FROM_TANKER = 3                                        # with the lh2-rich mix three tankers can be enough
TANKER_CARGO = {"lox": 11.1, "lh2": 2.4}                  # lh2 boils off ~0.9%/tick in the depot: carry extra
HOLD_RETRY_TICKS = 60                                      # unattended: a hold re-syncs itself after 60,120,240.. ticks
MAX_AUTO_RESUME = 6
POD_NEV_DIP = {"leo": 350_000.0, "tug": 1_000_000.0}       # NEV trough while a pod is being built
REPAIR_BELOW = 0.90
REPAIR_ENABLED_FILE = config.RUN / "REPAIR_OK"            # created once a repair-capable assembly is co-located
                # 13.5 t hydrolox per tanker, unloaded into leo_return node inventory
GEO_MIN_TANKERS = 5                                       # prefer MEO (0.9% risk) - GEO (4.6%) only as last resort
REPL_MIN_CASH = {"leo": 620_000.0, "tug": 1_600_000.0}
STAGE_SCRAP_HEALTH = 0.45                                  # scrap a spent stage below this health (wreck at 0.05)
WEAR_OBS_TICKS = 20                                        # watch the first LEO pod this long before copying it
WEAR_MAX_PER_TICK = 0.0012                                 # health/tick; above this a LEO pod does not pay back
REPL_MIN_TICKS_LEFT = 900
ATTEMPT_LIMIT = {"upload": 2, "bp": 2, "lifter": 2, "kit": 2, "buy": 3, "fuel": 3, "launch": 6, "deploy": 6, "bind": 3}
RESUME_FILE = config.RUN / "RESUME"


def mode():
    """'leo' (default): deploy at leo_return straight after the pod flight (one launch per pod, proven pipeline).
    'tug': refuel the upper stage with tanker flights and carry the kit to meo_ring/geo_ring."""
    try:
        m = (config.RUN / "MODE").read_text().strip().lower()
        return m if m in ("leo", "tug") else "leo"
    except Exception:
        return "leo"


def max_pods():
    try:
        return int((config.SIGNOFFS / "MAX_PODS").read_text().strip())
    except Exception:
        return 1


def supply_clear(world):
    """Only start or advance an Earth-side spares flight with a recent LEO reading."""
    debris = (world.nodes().get(LEO) or {}).get("orbital_debris_t")
    return (0 <= world.tick - world.store.snap_tick("catalog") <= 40
            and isinstance(debris, (int, float)) and 0 <= debris <= config.SUPPLY_MAX_DEBRIS_T)


class Mission:
    def __init__(self, store, world):
        self.store, self.world = store, world
        self.s = store.get("mission", None) or {
            "pod": 1, "f": 0, "step": "upload", "att": {}, "wait_until": 0, "hold": None, "pods": {},
            "pad_lifter": "asm_starter_lifter_1", "advice": None, "needed": None, "waiting": None, "bought": [], "seen": []}
        self._seed_registry()

    # ------------------------------------------------------------------ helpers
    def _save(self):
        self.store.set("mission", self.s)

    def _seed_registry(self):
        reg = self.world.registry
        if POD_BP not in reg["blueprints"]:
            self.world.reg_put("blueprints", POD_BP, {"est_cost": POD_EST_COST})
        if TENDER_BP not in reg["blueprints"]:
            self.world.reg_put("blueprints", TENDER_BP, {"est_cost": TENDER_EST_COST})
        if LIFTER_BP not in reg["blueprints"]:
            self.world.reg_put("blueprints", LIFTER_BP, {"est_cost": LIFTER_EST_COST})
        for name, _ in list(FLIGHT_PROGS.values()) + [SITE_PROG]:
            if name not in reg["programs"]:
                self.world.reg_put("programs", name, {})

    def pod(self):
        p = self.s["pods"].setdefault(str(self.s["pod"]), {
            "kit": f"uav_kit_{self.s['pod']}", "kit_id": None, "tug": None, "tankers": [], "cur": None, "tries": 0,
            "dest": None, "asm": None, "rev0": None, "t0": None, "status": "building", "last_fail": [], "launches": 0})
        return p

    def _pmode(self):
        return "leo" if self.pod().get("kind") == "tender" else mode()

    def _key(self):
        return f"m{self.s['pod']}f{self.s['f']}-{self.s['step']}"

    def _pid(self):
        return f"{self._key()}-{self.s['att'].get(self._key(), 0)}"

    def _bump(self):
        """Count a failed attempt; returns True while under the step's limit."""
        k = self._key()
        self.s["att"][k] = self.s["att"].get(k, 0) + 1
        return self.s["att"][k] - self.s.get("att0", {}).get(k, 0) < ATTEMPT_LIMIT.get(self.s["step"], 3)

    def _hold(self, why):
        self.s["hold"] = str(why)[:400]
        self.s["hold_tick"] = self.world.tick
        log.error("MISSION HOLD: %s  (fix, then `touch run/RESUME`)", self.s["hold"])

    def _go(self, step, wait=0):
        self.s["step"] = step
        self.s["waiting"] = None
        if wait:                                           # never shorten a wait set for a deferred (queued-for-pass) command
            self.s["wait_until"] = max(self.s.get("wait_until", 0), self.world.tick + wait)

    def _asm(self, aid):
        return self.world.assemblies().get(aid) if aid else None

    def _kit_ref(self):
        p = self.pod()
        return p.get("kit_id") or p["kit"]

    def _src(self, rel):
        return (config.ROOT / rel).read_text()

    # ------------------------------------------------------------------ daemon interface
    def status(self):
        s = self.s
        return {"step": f"p{s['pod']}f{s['f']}:{s['step']}", "hold": s.get("hold"), "waiting": s.get("waiting"),
                "mode": mode(), "wear_obs_ticks_and_rate": self.wear(), "tankers_needed": s.get("needed"), "advice": s.get("advice"), "pods": s["pods"], "max_pods": max_pods()}

    def next_proposal(self):
        s, tick = self.s, self.world.tick
        if s.get("hold"):
            if RESUME_FILE.exists():
                RESUME_FILE.unlink()
                log.warning("RESUME: clearing hold '%s'", s["hold"])
                s["hold"] = None
                k = self._key()                             # new attempt id => new idempotency key (old one is consumed)
                s["att"][k] = s["att"].get(k, 0) + 1
                s.setdefault("att0", {})[k] = s["att"][k]
                self._save()
            elif s.get("auto_resumes", 0) < MAX_AUTO_RESUME and \
                    tick - s.setdefault("hold_tick", tick) >= HOLD_RETRY_TICKS * 2 ** s.get("auto_resumes", 0):
                s["auto_resumes"] = s.get("auto_resumes", 0) + 1
                log.warning("AUTO-RESUME %d/%d from hold '%s'", s["auto_resumes"], MAX_AUTO_RESUME, s["hold"])
                self.resync()                               # rebuild from telemetry under fresh idempotency keys
                return None
            else:
                self._monitor()
                self._save()
                return self._housekeeping()                 # a held mission must still look after its hardware
        self._monitor()
        if tick < s.get("wait_until", 0):
            self._save()
            return self._housekeeping()
        for _ in range(6):                                 # a step may hand over to the next one without an action
            step = s["step"]
            if (step in ("lifter", "buy", "fuel", "launch") and self.pod().get("kind") == "supply"
                    and not supply_clear(self.world)):
                s["waiting"] = "spares paused until fresh leo_return debris <= 10 t"
                self._save()
                return self._housekeeping()
            acts = getattr(self, "_st_" + step)()
            if acts or s["step"] == step or s.get("hold") or tick < s.get("wait_until", 0):
                break
        self._save()
        if not acts or s.get("hold"):
            return self._housekeeping()
        return {"id": self._pid(), "source": "mission", "actions": acts,
                "rationale": f"pod {s['pod']} flight {s['f']} step {s['step']}"}

    def _housekeeping(self):
        """Spent upper stages keep NEV value while healthy but turn into debris bombs when they die (an uncontrolled
        wreck shatters into ~13 t of debris beside our pods). Scrap each one once its health drops below the line."""
        asm, tick = self.world.assemblies(), self.world.tick
        tried = self.s.setdefault("hk_try", {})
        for p in self.s["pods"].values():
            if p.get("status") == "building":               # its tug still carries the packed kit
                continue
            for sid in [p.get("tug")] + list(p.get("tankers") or []):
                a = asm.get(sid)
                if not sid or not a or tick - tried.get(sid, -999) < 60:
                    continue
                node = str(a.get("node_id") or "earth")
                if not node.startswith("earth") and not a.get("in_transit") and a.get("health") is not None \
                        and float(a["health"]) < (0.25 if REPAIR_ENABLED_FILE.exists() else STAGE_SCRAP_HEALTH) and a.get("label") != p.get("kit") and sid != p.get("asm"):
                    tried[sid] = tick                        # retried every 60 ticks until the stage leaves the pulse
                    self.world.reg_put("assemblies", sid, {"node_id": node, "spent_stage": True})
                    self._save()
                    return {"id": f"hk-scrap-{sid}-{tick}", "source": "mission", "actions": [{"kind": "scrap_assembly", "assembly_id": sid}],
                            "rationale": f"spent stage {sid} health {a['health']} < {STAGE_SCRAP_HEALTH}: scrap before it shatters"}
        # Scrapped stages leave structural_parts in the node; the schema says repair is $0 when those are present.
        if REPAIR_ENABLED_FILE.exists():
            pods = [p.get("asm") for p in self.s["pods"].values() if p.get("asm")]
            if self.s.get("parts_short") and tick - self.s.get("parts_scrap_tick", -999) >= 6:
                # a pod repair was refused for lack of structural_parts: salvage the weakest parked stage (+6.3 t parts)
                cand = [(float(asm[x]["health"]), x) for p in self.s["pods"].values() if p.get("status") != "building"
                        for x in [p.get("tug")] + list(p.get("tankers") or [])
                        if x and x in asm and x not in pods and asm[x].get("node_id") == LEO and not asm[x].get("in_transit")
                        and asm[x].get("health") is not None and asm[x].get("label") != p.get("kit")]
                if cand:
                    h, sid = min(cand)
                    self.s["parts_scrap_tick"], self.s["parts_short"] = tick, None
                    for k in [k for k in tried if k.startswith("r")]:
                        del tried[k]                         # retry the pod repairs as soon as the parts land
                    tried[sid] = tick
                    self.world.reg_put("assemblies", sid, {"node_id": LEO, "spent_stage": True})
                    self._save()
                    return {"id": f"hk-scrap-{sid}-{tick}", "source": "mission", "actions": [{"kind": "scrap_assembly", "assembly_id": sid}],
                            "rationale": f"pod repairs starved of structural_parts: salvage spent stage {sid} (health {h})"}
            pods = [x for x in pods if x in asm and (asm[x].get("health") or 0) > .05]
            sick = [x for x in pods if float(asm[x]["health"]) < 0.8]
            if (not self._recovery_window() and self.s.get("avio_short") and supply_clear(self.world)
                    and tick - self.s.get("supply_tick", -9999) >= SUPPLY_EVERY_TICKS
                    and len(sick) >= SUPPLY_MIN_SICK and config.MATCH_END_TICK - tick >= SUPPLY_MIN_TICKS_LEFT):
                self.s["supply_tick"], self.s["avio_short"] = tick, None
                (config.RUN / "SUPPLY").write_text(str(tick))    # picked up by _st_next when the pipeline is idle
                self._save()
                log.info("repairs starved of avionics: spares flight requested")
            eligible = sorted((aid for aid in pods if asm[aid].get("node_id") == LEO
                               and not asm[aid].get("in_transit") and asm[aid]["health"] < REPAIR_BELOW
                               and tick - tried.get("r" + aid, -9999) >= 40), key=lambda aid: asm[aid]["health"])
            critical = [aid for aid in eligible if asm[aid]["health"] < .55][:5]
            if len(critical) > 1 and not self.s.get("parts_short"):
                for aid in critical:
                    tried["r" + aid] = tick
                self._save()
                return {"id": f"hk-repair-critical-{tick}", "source": "mission",
                        "actions": [{"kind": "repair_assembly", "assembly_id": aid} for aid in critical],
                        "rationale": "repair critically damaged hardware first"}
            if self.s["step"] == "next" and not self.s.get("hold"):
                from .salvage import next_wreck
                wreck = next_wreck(self.world)
                if wreck:
                    return {"id": "hk-wreck-" + wreck, "source": "mission",
                            "actions": [{"kind": "scrap_assembly", "assembly_id": wreck}],
                            "rationale": "confirmed zero-health wreck on signed list"}
            if eligible:
                aid = eligible[0]
                tried["r" + aid] = tick
                self._save()
                return {"id": f"hk-repair-{aid}-{tick}", "source": "mission", "actions": [{"kind": "repair_assembly", "assembly_id": aid}],
                        "rationale": f"{aid} health {asm[aid]['health']}: in-orbit repair with salvaged parts"}
        return None

    def on_submit(self, prop, status, info):
        s, tick = self.s, self.world.tick
        if prop["id"].startswith("hk-"):
            self._save()
            return
        if status == "dry":
            s["wait_until"] = tick + 20                    # re-propose quietly while in dry-run
        elif status == "rejected":
            s["waiting"] = "verifier: " + "; ".join(info)[:300]
            s["wait_until"] = tick + 6
        elif status == "error":
            s["wait_until"] = tick + 2
        elif status == "duplicate" and isinstance(info, dict):
            if info.get("status") in ("confirmed", "failed", "deferred", "unconfirmed") and info["idem"] not in s["seen"]:
                self.on_result(info)
        self._save()

    def on_result(self, row):
        """row = finished journal row (confirmed | deferred | failed | unconfirmed) with receipts."""
        s = self.s
        if not row or row.get("source") != "mission" or row["idem"] in s["seen"]:
            return
        if row["idem"].startswith("uav-hk-repair-"):
            import re
            for r in row.get("receipts") or []:
                for need, what, have in re.findall(r"([\d.]+)t (\w+) \(have ([\d.]+)t\)", str(r.get("summary") or "")):
                    if float(have) < float(need) and what in ("structural_parts", "avionics"):
                        s["parts_short" if what == "structural_parts" else "avio_short"] = self.world.tick
            self._save()
            return
        if not row["idem"].startswith(f"uav-{self._pid()}-"):
            return                                         # stale result for a step we already left
        s["seen"] = (s["seen"] + [row["idem"]])[-40:]
        rec = row.get("receipts") or []
        acts = row.get("actions") or []
        oks = [bool(r.get("ok")) for r in rec] + [False] * (len(acts) - len(rec))
        if (row.get("status") == "unconfirmed" or len(rec) < len(acts)) and s["step"] not in ("deploy", "bind", "keeper"):
            # outcome unknown: the action may have executed. Never re-buy / re-launch blind.
            self._hold(f"{s['step']} unconfirmed - outcome unknown; check `status`, then touch run/RESUME")
            self._save()
            return
        defer = [r.get("execute_tick") or r.get("queued_for_pass_tick") or 0 for r in rec if r.get("command_id")]
        if defer:
            s["wait_until"] = max(defer) + 2
        try:
            getattr(self, "_res_" + s["step"])(acts, rec, oks)
        except Exception as e:                             # never let a parsing bug loop spending
            log.exception("result handler failed")
            self._hold(f"result handler error in {s['step']}: {e}")
        self._save()

    def resync(self):
        """The stream was reset (server restart / rollback) or packets were lost: our belief may be ahead of reality.
        Rebuild the in-progress pod from what the pulse actually shows; never trust unconfirmed work."""
        s, asm, tick = self.s, self.world.assemblies(), self.world.tick
        p = self.pod()
        pad = [k for k, a in asm.items() if a.get("node_id") == config.HOME_PAD and not a.get("in_transit")]
        s["pad_lifter"], s["pad_fresh"], s["bought"], s["hold"], s["waiting"] = (pad[0] if pad else None), False, [], None, None
        s["wait_until"] = tick + 2
        for q in s["pods"].values():
            if q.get("status") == "earning" and q.get("asm") and q["asm"] not in asm:
                q["status"] = "lost"
        was = f"p{s['pod']}f{s['f']}:{s['step']}"
        # A finished supply or tender mission has no pending kit to rebuild.
        # Stay between missions so every new pod still passes can_replicate().
        if s["step"] == "next" or p.get("status") == "earning":
            s["step"] = "next"
        elif p.get("asm") and p["asm"] in asm:
            s["step"] = "bind"
            s["att"][self._key()] = s["att"].get(self._key(), 0) + 1
        elif p.get("tug") and p["tug"] in asm and mode() == "tug":
            p["tankers"] = [t for t in p["tankers"] if t in asm]
            s["f"] += 1                                      # fresh flight index => fresh idempotency keys
            t = asm[p["tug"]]
            if t.get("in_transit") or t.get("node_id") in TOF:   # already under way / already there: do not re-fly
                p["deadline"] = tick + 60
                s["step"] = "tarrive"
            else:
                s["step"] = "transit"
        else:
            if p.get("launches") or p.get("kit_built"):
                p["status"] = "abandoned_after_reset"
            else:
                s["pods"].pop(str(s["pod"]), None)
            s["pod"] += 1
            while str(s["pod"]) in s["pods"]:
                s["pod"] += 1
            s["f"] = 0
            self.pod()
            s["step"] = "lifter"
        log.warning("RESYNC after stream reset: %s -> p%sf%s:%s pad_lifter=%s", was, s["pod"], s["f"], s["step"], s["pad_lifter"])
        self._save()

    def on_advice(self, c):
        self.s["advice"] = (c or {}).get("mission_advice")
        self._save()

    # ------------------------------------------------------------------ steps (return actions or None)
    def _st_upload(self):
        acts = [{"kind": "upload_flight_software", "name": n, "phase": ph, "source": self._src(path)}
                for ph, (n, path) in FLIGHT_PROGS.items()]
        acts.append({"kind": "upload_site_autonomy", "name": SITE_PROG[0], "source": self._src(SITE_PROG[1])})
        return acts

    def _res_upload(self, acts, rec, oks):
        good = [ok or "exist" in str(r.get("summary", "")).lower() for ok, r in zip(oks, rec)]
        if len(good) == len(acts) and all(good):
            for a, r in zip(acts, rec):
                self.world.reg_put("programs", a["name"], {"id": r.get("created_id")})
            self._go("bp")
        elif not self._bump():
            self._hold("upload failed: " + " | ".join(str(r.get("summary"))[:120] for r in rec))

    def _st_bp(self):
        return [{"kind": "register_blueprint", "name": POD_BP, "frame": POD_FRAME, "modules": POD_MODULES}]

    def _res_bp(self, acts, rec, oks):
        if oks and (oks[0] or "exist" in str(rec[0].get("summary", "")).lower()):
            self.world.reg_put("blueprints", POD_BP, {"est_cost": POD_EST_COST, "id": rec[0].get("created_id")})
            self._go("lifter")
        elif not self._bump():
            self._hold("register_blueprint failed: " + str(rec[:1]))

    def _after_lifter(self):
        return "kit" if self.s["f"] == 0 and self.pod().get("kind") != "supply" else "buy"

    def _st_lifter(self):
        s = self.s
        a = self._asm(s.get("pad_lifter"))
        if s.get("pad_lifter") and (a is None and s.get("pad_fresh") or (a and a.get("node_id") == config.HOME_PAD and not a.get("in_transit"))):
            self._go(self._after_lifter())
            return None
        label = f"uav_lifter_p{s['pod']}f{s['f']}"
        self.world.reg_put("assemblies", label, {"node_id": config.HOME_PAD})
        return [{"kind": "build_assembly", "blueprint_id": LIFTER_BP, "node_id": config.HOME_PAD, "label": label}]

    def _res_lifter(self, acts, rec, oks):
        if oks and oks[0]:
            aid = rec[0].get("created_id") or acts[0]["label"]
            self.s["pad_lifter"], self.s["pad_fresh"] = aid, True
            self.world.reg_put("assemblies", aid, {"node_id": config.HOME_PAD})
            self._go(self._after_lifter())
        elif not self._bump():
            self._hold("lifter build failed: " + str(rec[:1])[:300])

    def _st_kit(self):
        p = self.pod()
        if p.get("kit_built"):
            self._go("buy")
            return None
        self.world.reg_put("kits", p["kit"], {"node_id": config.HOME_PAD})
        bp = TENDER_BP if p.get("kind") == "tender" else POD_BP
        return [{"kind": "build_assembly", "blueprint_id": bp, "node_id": config.HOME_PAD, "packed": True, "label": p["kit"]}]

    def _res_kit(self, acts, rec, oks):
        p = self.pod()
        if oks and oks[0]:
            p["kit_built"] = True
            p["kit_id"] = rec[0].get("created_id")
            if p["kit_id"]:
                self.world.reg_put("kits", p["kit_id"], {"node_id": config.HOME_PAD})
            self._go("buy")
        elif not self._bump():
            self._hold("kit build failed: " + str(rec[:1])[:300])

    def _st_buy(self):
        todo = [c for c in BUY if c not in self.s["bought"]]
        if float((self._asm(self.s["pad_lifter"]) or {}).get("fuel_t") or 0) > 515:
            todo = []                                       # lifter on the pad is already fuelled (after a resync)
        extra = self._cargo()
        # Fuel and spares can exceed the signed cap together. Confirm fuel first.
        # Tanker payload is also propellant, so keep it in the fuel quantities.
        if not todo:
            todo = [c for c in extra if c not in BUY and c not in self.s["bought"]]
        if not todo:
            self._go("fuel")
            return None
        return [{"kind": "spot_trade", "node_id": config.HOME_PAD, "commodity": c, "delta_tonnes": round(BUY.get(c, 0.0) + extra.get(c, 0.0), 2)} for c in todo]

    def _cargo(self):
        if self.pod().get("kind") == "supply":
            return dict(SUPPLY_CARGO)
        return dict(TANKER_CARGO) if self.s["f"] > 0 else {}

    def _res_buy(self, acts, rec, oks):
        for a, ok in zip(acts, oks):
            if ok:
                self.s["bought"].append(a["commodity"])
        if all(oks):
            # A successful first batch isn't a retry. The action hash distinguishes
            # the batches and bought[] survives a daemon restart between them.
            if all(c in self.s["bought"] for c in self._cargo()):
                self._go("fuel")
        elif not self._bump():
            self._hold("propellant purchase failed: " + " | ".join(str(r.get("summary"))[:120] for r in rec))

    def _st_fuel(self):
        lid = self.s["pad_lifter"]
        acts = [{"kind": "refuel_assembly", "assembly_id": lid, "lox_tonnes": FUEL["lox"], "lch4_tonnes": FUEL["lch4"], "lh2_tonnes": FUEL["lh2"]}]
        if float((self._asm(lid) or {}).get("fuel_t") or 0) > 515:
            acts = []
        for ph, (name, _) in FLIGHT_PROGS.items():
            acts.append({"kind": "bind_flight_software", "assembly_id": lid, "phase": ph, "program_id": name})
        return acts

    def _res_fuel(self, acts, rec, oks):
        if len(oks) == len(acts) and all(oks):
            self.world.reg_put("notes", "flight_sw_bound", True)
            self.world.reg_put("notes", "final_node", LEO if self._pmode() == "leo" else "meo_ring")
            self._go("launch")
        elif not self._bump():
            self._hold("fuel/bind failed (NOT re-buying): " + " | ".join(str(r.get("summary"))[:140] for r in rec))

    def _st_launch(self):
        s, p = self.s, self.pod()
        wx = self.world.weather().get("clearance")
        if wx != "clear":
            s["waiting"] = f"weather {wx}"
            return None
        a = {"kind": "launch_transit", "assembly_id": s["pad_lifter"], "destination_node": LEO, "launch_azimuth_deg": AZIMUTH}
        if p.get("kind") == "supply":
            a["cargo"] = dict(SUPPLY_CARGO)
        elif s["f"] == 0:
            a["kits"] = [self._kit_ref()]
        else:
            a["cargo"] = dict(TANKER_CARGO)
        return [a]

    def _res_launch(self, acts, rec, oks):
        s, p = self.s, self.pod()
        summ = str(rec[0].get("summary")) if rec else "no receipt"
        if oks and oks[0]:
            p["cur"], p["launches"] = s["pad_lifter"], p["launches"] + 1
            p["booster_recovered"] = "RECOVERED" in summ
            s["pad_lifter"], s["pad_fresh"], s["bought"] = None, False, []
            self.world.reg_put("notes", "flight_sw_bound", False)
            p["deadline"] = self.world.tick + 15
            log.info("LAUNCH OK: %s", summ[:300])
            self._go("arrive", wait=1)
        elif any(w in summ.lower() for w in ("scrub", "weather", "wind", "lightning", "rate")) and self._bump():
            s["wait_until"] = self.world.tick + 3
        else:
            self._hold("LAUNCH FAILED: " + summ[:300])

    def _res_arrive(self, acts, rec, oks):
        pass

    def _st_arrive(self):
        s, p = self.s, self.pod()
        a = self._asm(p["cur"])
        if a and a.get("node_id") == LEO and not a.get("in_transit"):
            p["cur_fuel"] = a.get("fuel_t")
            if p.get("kind") == "supply":
                p["tug"], p["status"], p["dest"], p["probe"] = p["cur"], "supply", LEO, ["skip"]
                s["parts_short"] = s["avio_short"] = None
                s["last_delivery"] = self.world.tick
                log.info("SUPPLY flight delivered %s to %s", SUPPLY_CARGO, LEO)
                s["hk_try"] = {k: v for k, v in s.get("hk_try", {}).items() if not k.startswith("r")}   # retry repairs now
                self._go("keeper")
                return None
            if s["f"] == 0:
                p["tug"] = p["cur"]
                for k in (p["kit"], p.get("kit_id")):
                    if k:
                        self.world.reg_put("kits", k, {"node_id": LEO})
                if self._pmode() == "leo":                  # one launch per pod: deploy right here (keeper runs later)
                    p["dest"] = LEO
                    self._go("deploy", wait=1)
                    return None
            else:
                p["tankers"].append(p["cur"])
            self._go("guard")
        elif self.world.tick > p.get("deadline", 0):
            self._hold(f"lifter {p['cur']} did not show up in {LEO}: {a}")
        return None

    def _st_guard(self):
        """Parked stages without site autonomy get hit by debris ('unautonomous/unpowered'): bind the evading FDIR."""
        s, p = self.s, self.pod()
        acts = [{"kind": "bind_site_autonomy", "assembly_id": p["cur"], "program_id": SITE_PROG[0]}]
        if s["f"] == 0:
            # free propellant: pump what is left in older spent stages parked here into the new tug
            mine = {q.get("tug") for q in s["pods"].values()} | {t for q in s["pods"].values() for t in (q.get("tankers") or [])}
            for sid, a in self.world.assemblies().items():
                f = float(a.get("fuel_t") or 0)
                if sid in mine and sid != p["cur"] and a.get("node_id") == LEO and not a.get("in_transit") and f > 0.8 and len(acts) < 12:
                    acts.append({"kind": "refuel_assembly", "assembly_id": p["cur"], "from_assembly_id": sid,
                                 "lox_tonnes": round(f * 0.857 * 0.9, 2), "lh2_tonnes": round(f * 0.143 * 0.9, 2)})
        return acts

    def _res_guard(self, acts, rec, oks):
        s, p = self.s, self.pod()
        if not (oks and oks[0]):
            log.warning("guard bind refused (continuing): %s", str(rec[:1])[:200])
        if s["f"] > 0:
            self._go("consolidate")
        elif s.get("needed"):                               # replication: we already know how many tankers it takes
            s["f"] += 1
            self._go("lifter")
        else:
            self._go("transit", wait=1)                     # free probe: what does the server say it needs?

    def _st_consolidate(self):
        p = self.pod()
        t = self._asm(p["cur"]) or {}
        f = float(t.get("fuel_t") or 0.0)
        if f < 0.5:
            self._go("transit")
            return None
        acts = []
        for frac in (0.98, 0.90, 0.60, 0.30):
            acts.append({"kind": "refuel_assembly", "assembly_id": p["tug"], "from_assembly_id": p["cur"],
                         "lox_tonnes": round(f * 0.857 * frac, 2), "lh2_tonnes": round(f * 0.143 * frac, 2)})
        return acts

    def _res_consolidate(self, acts, rec, oks):
        s, p = self.s, self.pod()
        if any(oks):
            log.info("TANKING OK: %s", " | ".join(str(r.get("summary"))[:160] for r, ok in zip(rec, oks) if ok))
            if s.get("needed") and len(p["tankers"]) < min(s["needed"], TRY_FROM_TANKER):
                s["f"] += 1
                self._go("lifter")
            else:
                self._go("transit", wait=1)
        else:                                              # tank-to-tank is a bonus; the cargo in node inventory is the main path
            log.warning("tank-to-tank refuel refused: %s", " | ".join(str(r.get("summary"))[:160] for r in rec[:2]))
            p["no_t2t"] = True
            if s.get("needed") and len(p["tankers"]) < min(s["needed"], TRY_FROM_TANKER):
                s["f"] += 1
                self._go("lifter")
            else:
                self._go("transit", wait=1)

    def _st_transit(self):
        s, p = self.s, self.pod()
        if not self._asm(p["tug"]):                          # tug destroyed / gone: the verifier would reject forever
            if self.world.tick - s.setdefault("tug_gone", self.world.tick) > 10:
                s.pop("tug_gone", None)
                p["status"] = "abandoned_after_reset"
                self._go("next")
            return None
        s.pop("tug_gone", None)
        nt = len(p["tankers"])
        mode = MODES[s["att"].get(self._key(), 0) % len(MODES)]
        cands = [("meo_ring", t) for t in (TOF["meo_ring"] if nt else TOF["meo_ring"][:1])]
        if nt >= 1:                                         # GEO probes are free and tell us its fuel need; real GEO go only late
            pass
        if nt >= GEO_MIN_TANKERS or nt == 0:
            cands += [("geo_ring", t) for t in (TOF["geo_ring"] if nt else TOF["geo_ring"][:1])]
        acts = []
        for dst, tof in cands:
            a = {"kind": "launch_transit", "assembly_id": p["tug"], "destination_node": dst, "tof_hours": tof, "kits": [self._kit_ref()]}
            if mode:
                a["transfer_mode"] = mode
            acts.append(a)
        return acts

    def _res_transit(self, acts, rec, oks):
        s, p = self.s, self.pod()
        nt = len(p["tankers"])
        if any(oks):
            i = oks.index(True)
            p["dest_planned"] = acts[i]["destination_node"]
            p["deadline"] = max(self.world.tick, s.get("wait_until", 0)) + 60
            s["needed"] = nt
            log.info("TRANSIT OK (%d tankers): %s", nt, str(rec[i].get("summary"))[:300])
            self._go("tarrive")
            if s["wait_until"] <= self.world.tick:
                s["wait_until"] = self.world.tick + 1
            return
        fails = []
        for r in rec:
            m = str(r.get("summary"))[:260]
            if m not in fails:
                fails.append(m)
        p["last_fail"] = fails[:6]
        log.warning("TRANSIT refused (%d tankers): %s", nt, " || ".join(fails[:4]))
        p["tries"] += 1
        self._bump()
        p["tries"] = 0
        if not any("insufficient" in m for m in fails):   # not a propellant shortfall: another tanker would not help
            if self.s["att"].get(self._key(), 0) >= 6:
                self._hold(f"transit refused for a non-propellant reason: {fails[:2]}")
            else:
                s["wait_until"] = self.world.tick + 5
            return
        if nt >= 1 and fails and all("have 0.00t" in m for m in fails):
            self._hold(f"tanker cargo did not reach {LEO} node inventory: {fails[:1]}")
            return
        if nt < MAX_TANKERS:
            s["f"] += 1
            self._go("lifter")
        else:
            self._hold(f"transit still refused after {nt} tankers: {fails[:2]}")

    def _res_tarrive(self, acts, rec, oks):
        pass

    def _st_tarrive(self):
        s, p = self.s, self.pod()
        a = self._asm(p["tug"]) or {}
        node = a.get("node_id")
        if node in TOF and not a.get("in_transit"):
            p["dest"] = node
            for k in (p["kit"], p.get("kit_id")):
                if k:
                    self.world.reg_put("kits", k, {"node_id": node})
            self._go("deploy", wait=1)
        elif node == LEO and not a.get("in_transit") and self.world.tick > p.get("deadline", 0) - 54:
            self._bump()
            self._go("transit")                              # a queued transit never executed: try again
        elif self.world.tick > p.get("deadline", 0):
            self._hold(f"tug {p['tug']} never arrived: {a}")
        return None

    def _st_deploy(self):
        p = self.pod()
        self.world.reg_put("assemblies", p["kit"], {"node_id": p["dest"]})
        return [{"kind": "deploy_kit", "kit_id": self._kit_ref()}]

    def _res_deploy(self, acts, rec, oks):
        p = self.pod()
        if oks and oks[0]:
            p["asm"] = rec[0].get("created_id") or p["kit"]
            self.world.reg_put("assemblies", p["asm"], {"node_id": p["dest"]})
            self._go("bind", wait=1)
        elif self._bump():
            self.s["wait_until"] = self.world.tick + 1
        else:
            self._hold("deploy_kit failed: " + str(rec[:1])[:300])

    def _st_bind(self):
        aid = self.pod()["asm"]
        return [{"kind": "bind_site_autonomy", "assembly_id": aid, "program_id": SITE_PROG[0]},
                {"kind": "set_policy", "assembly_id": aid, "enabled": True, "duty_cycle": 1.0, "priority": 1}]

    def _res_bind(self, acts, rec, oks):
        p = self.pod()
        if len(oks) == len(acts) and all(oks):
            p["rev0"], p["t0"] = self.world.revenue_total(), max(self.world.tick, self.s.get("wait_until", 0))
            if p.get("kind") == "tender":
                p["status"] = "tender"
                REPAIR_ENABLED_FILE.write_text("tender deployed")
                log.info("REPAIR TENDER on station at %s: in-orbit repairs enabled", p["dest"])
                self._go("keeper")
            else:
                self._go("verify")
        elif not self._bump():
            self._hold("bind/set_policy failed: " + " | ".join(str(r.get("summary"))[:140] for r in rec))

    def _res_verify(self, acts, rec, oks):
        pass

    def _st_verify(self):
        p = self.pod()
        rev = self.world.revenue_total()
        a = self._asm(p["asm"]) or next((x for x in self.world.assemblies().values()
                                         if x.get("label") == p["kit"] and x.get("node_id") == p["dest"]), None)
        alive = bool(a) and a.get("node_id") == p["dest"] and (float(a.get("power_ratio") or 0) > 0.3 or a.get("power_ok")) \
            and (a.get("health") is None or float(a["health"]) > 0.5)
        if alive and rev > (p["rev0"] or 0) + 100 and self.world.tick - (p["t0"] or 0) >= 2:
            p["status"] = "earning"
            log.info("POD %s EARNING at %s: revenue total $%.0f", self.s["pod"], p["dest"], rev)
            self._go("keeper" if p["dest"] == LEO else "next")
        elif self.world.tick - (p["t0"] or 0) > 40:
            p["status"] = "no_revenue"
            self._hold(f"pod {self.s['pod']} deployed at {p['dest']} but no revenue after 40 ticks")
        return None

    def _st_keeper(self):
        """Give the spent upper stage the same FDIR (conjunction evasion, loop isolation) so it does not become
        an uncontrolled hulk that shatters into debris next to our own pods."""
        p = self.pod()
        if not self._asm(p["tug"]) or self.s["att"].get(self._key(), 0) >= 2:
            self._go("next")
            return None
        acts = [{"kind": "bind_site_autonomy", "assembly_id": p["tug"], "program_id": SITE_PROG[0]}]
        if False and not p.get("probe"):                   # probe retired: the transfer law is known and MEO is closed
            # Free experiment with the EMPTY spent stage (the pod is already deployed): ask for a transfer to MEO/GEO.
            # A refusal tells us the server's delta-v law for the tug fallback; a success just removes the stage from LEO.
            acts += [{"kind": "launch_transit", "assembly_id": p["tug"], "destination_node": "meo_ring", "tof_hours": TOF["meo_ring"][0]},
                     {"kind": "launch_transit", "assembly_id": p["tug"], "destination_node": "geo_ring", "tof_hours": TOF["geo_ring"][0]}]
        return acts

    def _res_keeper(self, acts, rec, oks):
        p = self.pod()
        if not (oks and oks[0]):
            log.warning("stage keeper bind refused: %s", str(rec[:1])[:200])
        if len(acts) > 1:
            p["probe"] = [f"{a.get('destination_node')}: ok={r.get('ok')} {str(r.get('summary'))[:240]}" for a, r in zip(acts[1:], rec[1:])] or ["no receipt"]
            log.info("TRANSFER PROBE (empty stage): %s", " || ".join(p["probe"]))
        self._go("next")

    def _monitor(self):
        """Sample health of deployed pods from the free pulse (for the wear gate and the digest)."""
        tick, asm = self.world.tick, self.world.assemblies()
        for p in self.s["pods"].values():
            a = asm.get(p.get("asm")) or next((x for x in asm.values() if x.get("label") == p.get("kit") and x.get("node_id") == p.get("dest")), None)
            if p.get("asm") and a and a.get("health") is not None:
                h = p.setdefault("h", [])
                if not h or tick - h[-1][0] >= 5:
                    h.append([tick, float(a["health"])])
                    del h[1:-30]                              # keep first sample + recent ones

    def wear(self):
        """(observed ticks of oldest pod, worst health loss per tick) over deployed pods."""
        obs, worst = 0, 0.0
        for p in self.s["pods"].values():
            h = p.get("h") or []
            if len(h) >= 2:
                dt = h[-1][0] - h[0][0]
                obs = max(obs, dt)
                worst = max(worst, (h[0][1] - h[-1][1]) / max(dt, 1))
        return obs, worst

    def _st_tbp(self):
        return [{"kind": "register_blueprint", "name": TENDER_BP, "frame": POD_FRAME, "modules": TENDER_MODULES}]

    def _res_tbp(self, acts, rec, oks):
        if oks and (oks[0] or "exist" in str(rec[0].get("summary", "")).lower()):
            self._go("lifter")
        elif not self._bump():
            self._hold("tender blueprint refused: " + str(rec[:1])[:300])

    def _res_next(self, acts, rec, oks):
        pass

    def _recovery_window(self):
        try:
            first, deadline = map(int, (config.SIGNOFFS / "RECOVERY").read_text().split())
        except (OSError, ValueError):
            return False
        return first if first > 0 and self.world.tick < deadline else None

    def _recovery_due(self):
        """One signed recovery window, capped at three supply missions including manual requests."""
        s, w = self.s, self.world
        first = self._recovery_window()
        if not first or first > s["pod"] + 1 or w.cash() < 1_200_000:
            return False
        flights = [p for n, p in s["pods"].items() if int(n) >= first and p.get("kind") == "supply"]
        if len(flights) >= 3 or any(p.get("status") != "supply" for p in flights):
            return False
        shortage = max(s.get("parts_short") or 0, s.get("avio_short") or 0)
        if not shortage or w.tick - shortage > 16 or shortage <= s.get("last_delivery", 0):
            return False
        live = w.assemblies()
        if any(live.get(x, {}).get("node_id") == LEO for p in s["pods"].values()
               for x in [p.get("tug")] + list(p.get("tankers") or []) if x and x != p.get("asm")):
            return False
        sick = [live[p["asm"]] for p in s["pods"].values()
                if p.get("status") == "earning" and p.get("asm") in live
                and live[p["asm"]].get("node_id") == LEO and .05 < (live[p["asm"]].get("health") or 0) < .80]
        return len(sick) >= SUPPLY_MIN_SICK and w.tick - s.get("last_delivery", -100) >= 6

    def _st_next(self):
        s = self.s
        if (config.RUN / "TENDER").exists() and not s.get("tender_pod") and self.world.cash() > 450_000:
            s["pod"] += 1
            s["f"] = 0
            p = self.pod()
            p["kind"], p["kit"] = "tender", f"uav_tender_{s['pod']}"
            s["tender_pod"] = s["pod"]
            self._go("tbp")
            return None
        sup = config.RUN / "SUPPLY"
        recovery = self._recovery_window()
        requested = self._recovery_due() if recovery else sup.exists() and self.world.cash() > 450_000
        if requested and supply_clear(self.world):
            sup.unlink(missing_ok=True)
            s["supply_tick"] = self.world.tick
            s["pod"] += 1
            s["f"] = 0
            self.pod()["kind"] = "supply"
            self._go("lifter")
            return None
        ok, why = self.can_replicate()
        s["waiting"] = None if ok else "replication: " + why
        if ok:
            s["pod"] += 1
            s["f"] = 0
            self.pod()
            self._go("lifter")
        return None

    def revenue_pod_count(self):
        """Count occupied revenue slots, independently of the mission ID sequence."""
        pulses = self.store.packets(kind="telemetry_pulse", limit=3, desc=True)
        # Keep a slot through a missing pulse. Never infer losses from empty feeds.
        frames = [p["data"].get("assemblies") or [] for p in pulses]
        complete = len(frames) == 3 and all(frames)
        seen = {a.get("assembly_id") for frame in frames for a in frame}
        labels = {a.get("label") for frame in frames for a in frame}
        slots = set()
        for key, p in self.s["pods"].items():
            if p.get("kind") in ("supply", "tender") or p.get("status") in ("lost", "abandoned_after_reset"):
                continue
            if (complete and p.get("status") == "earning" and p.get("asm")
                    and p["asm"] not in seen and p.get("kit") not in labels):
                continue
            slots.add(p.get("kit") or key)                   # also reserve a slot for a pending kit
        return len(slots)

    def can_replicate(self):
        s, w = self.s, self.world
        if self.revenue_pod_count() >= max_pods():
            return False, f"signoffs/MAX_PODS allows {max_pods()} pod(s)"
        if self.pod().get("status") not in ("earning", "abandoned_after_reset", "lost", "tender", "supply"):
            return False, "previous pod not earning"
        if w.nev() - POD_NEV_DIP[mode()] < config.NEV_FLOOR_FRAC * config.START_NEV:
            return False, f"NEV ${w.nev():,.0f} would cross the spending floor mid-pod"
        need = REPL_MIN_CASH[mode()]
        if w.cash() < need:
            return False, f"cash ${w.cash():,.0f} < ${need:,.0f}"
        if mode() == "tug":
            from .verifier import node_ok
            ok, why = node_ok(w, "meo_ring")
            if not ok:
                return False, "meo_ring gate closed: " + why   # never launch a pod toward a closed gate
        if mode() == "leo" and REPAIR_ENABLED_FILE.exists():
            # a repair tender is on station: LEO debris decays in ~35 ticks and damage is repaired, so gate on the
            # debris that is there right now instead of on historic wear
            deb = float((w.nodes().get(LEO) or {}).get("orbital_debris_t") or 0.0)
            if deb > 2.0:
                return False, f"leo_return debris {deb:.1f} t: waiting for it to decay"
        elif mode() == "leo":
            obs, worst = self.wear()
            if obs < WEAR_OBS_TICKS:
                return False, f"watching LEO pod wear ({obs}/{WEAR_OBS_TICKS} ticks)"
            if worst > WEAR_MAX_PER_TICK:
                return False, f"LEO wear {worst * 100:.2f}%/tick too high - set run/MODE to 'tug' or stop"
        if config.MATCH_END_TICK - w.tick < (1100 if mode() == "tug" else REPL_MIN_TICKS_LEFT):
            return False, "too late in the match"
        if s.get("advice") == "abort":
            return False, f"commander advice: {s['advice']}"
        return True, ""

    # ------------------------------------------------------------------ human-readable plan
    def plan_lines(self):
        s = self.s
        out = [f"mission state: mode={mode()} pod {s['pod']} flight {s['f']} step '{s['step']}'  hold={s.get('hold')}  waiting={s.get('waiting')}",
               "mode 'leo' (run/MODE, default): after step 1 go straight to step 4 at leo_return, then bind FDIR to the spent stage;",
               f"   copy the pod only after {WEAR_OBS_TICKS} ticks of observed wear <= {WEAR_MAX_PER_TICK * 100:.2f}%/tick. mode 'tug': steps 2-3 below.",
               f"revenue pods (including pending): {self.revenue_pod_count()} / {max_pods()} authorised   tankers needed (learned): {s.get('needed')}",
               "playbook per pod:",
               "  0. upload flight/site programs, register blueprint uav_pod_a (free)",
               f"  1. flight 0: build kit (~${POD_EST_COST:,.0f}) + lifter if none on pad (~$115-190k), buy propellant (~$106k), "
               f"fuel+bind, launch az {AZIMUTH} -> {LEO} with the kit",
               "  2. probe launch_transit tug->meo_ring/geo_ring (expected refusal; tells us the server's fuel law)",
               f"  3. tanker flights 1..{MAX_TANKERS} (zero payload, ~17 t residual each, ~$225k each): pump into tug, retry transit",
               "     (MEO every time; GEO only from tanker %d on)" % GEO_MIN_TANKERS,
               "  4. on arrival: deploy_kit, bind_site_autonomy, set_policy enabled duty 1.0, verify revenue",
               f"  5. replicate while cash >= ${REPL_MIN_CASH[mode()]:,.0f}, ticks left >= {REPL_MIN_TICKS_LEFT} and pods < MAX_PODS"]
        for k, p in s["pods"].items():
            out.append(f"  pod {k}: status={p.get('status')} launches={p.get('launches')} tug={p.get('tug')} tankers={p.get('tankers')} "
                       f"dest={p.get('dest')} asm={p.get('asm')} last_fail={p.get('last_fail')}")
        return out
