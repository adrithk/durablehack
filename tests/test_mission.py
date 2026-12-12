"""Full-campaign simulation of the mission playbook through the real verifier + executor against a fake server."""
import json, math, pathlib, sys
import pytest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from swarm import config, executor, mission as M
from swarm.store import Store
from swarm.world import World

ROOT = pathlib.Path(__file__).resolve().parent.parent
CAT = json.loads((ROOT / "research" / "v1_catalog.json").read_text())


class FakeServer:
    """Minimal model of the game: enough to walk the playbook. need_dv = m/s required for an orbital transfer."""
    def __init__(self, store, need_dv=None, refuel_ok=True):
        self.st, self.tick, self.seq, self.n = store, 2300, 10, 100
        self.need = need_dv or {"meo_ring": 5200.0, "geo_ring": 4850.0}
        self.refuel_ok = refuel_ok
        self.asm = {"asm_starter_lifter_1": {"node_id": "earth_wenchang", "fuel_t": 0.0, "in_transit": False}}
        self.kits, self.rev, self.cash, self.queue, self.posts, self.earning = {}, 0.0, 4_000_000.0, [], [], []
        self.pulse()

    def nid(self, pre):
        self.n += 1
        return f"{pre}-{self.n}"

    def pulse(self):
        self.seq += 1
        self.st.set("current_tick", self.tick)
        self.st.add_packets(0, [{"seq": self.seq, "tick": self.tick, "kind": "telemetry_pulse", "data": {
            "cash": self.cash, "credit_debt": 0.0, "home_weather": {"clearance": "clear"},
            "beamed_power_revenue_usd": self.rev, "orbital_compute_revenue_usd": 0.0,
            "assemblies": [dict(v, assembly_id=k) for k, v in self.asm.items()]}}])

    def post_actions(self, actions, key):
        self.posts.append((key, actions))
        self.queue.append(actions)
        return {"ok": True, "queued": len(actions)}

    def step(self):
        self.tick += 1
        for a in self.asm.values():
            if a.get("arrive"):
                a["node_id"], a["in_transit"] = a.pop("arrive"), False
        self.rev += 3000.0 * len(self.earning)
        for aid in self.earning:
            t = self.find(aid)
            t["health"] = round(max(0.0, t.get("health", 1.0) - getattr(self, "WEAR", 0.0)), 4)
        recs = []
        for actions in self.queue:
            for a in actions:
                ok, summ, cid = self.apply(a)
                recs.append({"ok": ok, "summary": summ, "created_id": cid, "tick": self.tick})
        self.queue = []
        self.pulse()
        for r in recs:
            self.seq += 1
            self.st.add_packets(0, [{"seq": self.seq, "tick": self.tick, "kind": "action_receipt", "data": r}])

    def find(self, ref):
        if ref in self.asm:
            return self.asm[ref]
        return next((v for v in self.asm.values() if v.get("label") == ref), None)

    def apply(self, a):
        k = a["kind"]
        if k in ("upload_flight_software", "upload_site_autonomy", "register_blueprint"):
            return True, f"ok {a['name']}", self.nid("x")
        if k == "build_assembly":
            if a.get("packed"):
                kid = self.nid("kit"); self.kits[kid] = {"label": a["label"], "node": "earth_wenchang", "carrier": None}
                self.cash -= 211000
                return True, f"packed payload kit '{a['label']}' ({kid})", kid
            aid = self.nid("asm"); self.asm[aid] = {"node_id": "earth_wenchang", "fuel_t": 0.0, "in_transit": False, "label": a.get("label")}
            self.cash -= 120000
            return True, f"built '{a.get('label')}' ({aid})", aid
        if k == "spot_trade":
            self.cash -= a["delta_tonnes"] * 200
            return True, "bought", None
        if k == "refuel_assembly":
            t = self.find(a["assembly_id"])
            if a.get("from_assembly_id"):
                d = self.find(a["from_assembly_id"])
                amt = a.get("lox_tonnes", 0) + a.get("lh2_tonnes", 0)
                if not self.refuel_ok or amt > d["fuel_t"] + 1e-6:
                    return False, "insufficient propellant aboard donor", None
                d["fuel_t"] -= amt; t["fuel_t"] += amt
                return True, f"refueled {a['assembly_id']} from {a['from_assembly_id']}: onboard now {t['fuel_t']:.1f}t", None
            t["fuel_t"] = 519.7
            return True, "refueled: onboard now 519.70t", None
        if k in ("bind_flight_software", "bind_site_autonomy"):
            return (self.find(a["assembly_id"]) is not None), "bound", None
        if k == "launch_transit":
            t = self.find(a["assembly_id"])
            if t["in_transit"]:
                return False, "assembly is in transit", None
            if t["node_id"].startswith("earth"):
                kits = a.get("kits") or []
                t.update(in_transit=True, arrive="leo_return", fuel_t=6.4 if kits else 17.7, kits=kits)
                for kid in kits:
                    self.kits[kid]["carrier"] = a["assembly_id"]
                return True, "ORBIT ACHIEVED ... | STAGE-1 BOOSTER CORE RECOVERED", self.nid("trn")
            dry = 10.0 + 12.9
            dv = 4548.0 * math.log((dry + t["fuel_t"]) / dry)
            need = self.need[a["destination_node"]]
            if dv < need:
                return False, f"insufficient delta-v: need {need:.0f} m/s have {dv:.0f} m/s", None
            t.update(in_transit=True, arrive=a["destination_node"], fuel_t=0.5)
            return True, f"departed for {a['destination_node']}", self.nid("trn")
        if k == "deploy_kit":
            kit = self.kits.get(a["kit_id"])
            if not kit:
                return False, "unknown stowed payload kit", None
            car = self.asm[kit["carrier"]]
            if car["in_transit"]:
                return False, "unknown stowed payload kit (in transit)", None
            aid = self.nid("asm"); self.asm[aid] = {"node_id": car["node_id"], "fuel_t": 0.0, "in_transit": False, "label": kit["label"], "health": 1.0, "power_ratio": 1.0}
            return True, f"deployed kit as '{kit['label']}' ({aid}) at {car['node_id']}", aid
        if k == "set_policy":
            self.earning.append(a["assembly_id"])
            return True, "policy set", None
        return False, "unknown kind " + k, None


def run_campaign(tmp_path, monkeypatch, max_pods=1, max_ticks=260, verbose=False, **srv_kw):
    if config.RUN != tmp_path:                              # default for these tests: tug mode
        monkeypatch.setattr(config, "RUN", tmp_path)
        (tmp_path / "MODE").write_text("tug")
    for name, fn in (("LIVE_FILE", "LIVE"), ("LAUNCH_FILE", "LAUNCH_GO"), ("BIGSPEND_FILE", "BIG_SPEND"), ("STOP_FILE", "STOP"), ("PAUSE_FILE", "PAUSED")):
        monkeypatch.setattr(config, name, tmp_path / fn)
    monkeypatch.setattr(config, "SIGNOFFS", tmp_path)
    monkeypatch.setattr(config, "CAP_PRE_REVENUE", 5_000_000.0)
    monkeypatch.setattr(M, "MAX_AUTO_RESUME", srv_kw.pop("auto_resume", 0))
    monkeypatch.setattr(M, "RESUME_FILE", tmp_path / "RESUME")
    monkeypatch.setattr(M, "REPAIR_ENABLED_FILE", tmp_path / "REPAIR_OK")
    (tmp_path / "LIVE").write_text("x"); (tmp_path / "LAUNCH_GO").write_text("x"); (tmp_path / "BIG_SPEND").write_text("260000")
    (tmp_path / "MAX_PODS").write_text(str(max_pods))
    st = Store(tmp_path / "m.db")
    st.snap_put("catalog", 2300, CAT)
    st.snap_put("whoami", 2300, {"net_economic_value": 4159271.0, "cash_usd": 4000000.0})
    st.set("registry", {"blueprints": {}, "kits": {}, "programs": {}, "assemblies": {}, "listings": {}, "notes": {},
                        "teststand": {"flight": {"passed": True, "spaceport_id": "earth_wenchang", "azimuth_deg": 138.79}}})
    srv = FakeServer(st, **srv_kw)
    w = World(st)
    ex = executor.Executor(srv, st, w, live_flag=True)
    ms = M.Mission(st, w)
    trace = []
    for _ in range(max_ticks):
        done = ex.reconcile()
        if done:
            ms.on_result(done)
        if not ex.busy():
            prop = ms.next_proposal()
            if prop:
                s, info = ex.submit(prop)
                ms.on_submit(prop, s, info)
                trace.append((srv.tick, prop["id"], s, info if s == "rejected" else "", prop["actions"]))
                if verbose:
                    acts = [{k: (v if k != "source" else f"<{len(v)} B>") for k, v in a.items()} for a in prop["actions"]]
                    row = st.journal_get(executor.idem_key(prop["id"], prop["actions"]))
                    print(f"t{srv.tick} {prop['id']:<22} -> {s:<8} est ${row['est_cost'] if row else 0:>9,.0f}  {info if s == 'rejected' else ''}")
                    for a in acts[:3]:
                        print("      ", json.dumps(a)[:200])
                    if len(acts) > 3:
                        print(f"       ... +{len(acts) - 3} more actions")
        srv.step()
    return ms, srv, trace, st


def test_campaign_reaches_meo_and_earns(tmp_path, monkeypatch):
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch)
    assert not [t for t in trace if t[2] == "rejected"], [t for t in trace if t[2] == "rejected"][:2]
    p = ms.s["pods"]["1"]
    assert p["status"] == "earning" and p["dest"] == "meo_ring", (ms.status())
    assert len(p["tankers"]) == 3 and ms.s["needed"] == 3
    assert ms.s["step"] == "next" and ms.s["hold"] is None
    buys = [t for t in trace if "-buy-" in t[1]]
    assert any(a.get("cargo") for t in trace if "f1-launch" in t[1] for a in t[4])
    assert len(buys) == 4                                   # one propellant purchase per flight, never re-bought
    keys = [k for k, _ in srv.posts]
    assert len(keys) == len(set(keys))                      # every POST had a distinct idempotency key


def test_geo_fallback_when_meo_unreachable(tmp_path, monkeypatch):
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, need_dv={"meo_ring": 9000.0, "geo_ring": 4850.0}, max_ticks=400)
    p = ms.s["pods"]["1"]
    assert p["dest"] == "geo_ring" and p["status"] == "earning" and len(p["tankers"]) == M.GEO_MIN_TANKERS


def test_holds_when_nothing_reachable(tmp_path, monkeypatch):
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, need_dv={"meo_ring": 9000.0, "geo_ring": 9000.0}, max_ticks=400)
    assert ms.s["hold"] and "transit still refused" in ms.s["hold"]
    assert len(ms.s["pods"]["1"]["tankers"]) == M.MAX_TANKERS
    n = len(srv.posts)
    for _ in range(10):
        assert ms.next_proposal() is None                   # a hold proposes nothing
    assert len(srv.posts) == n


def test_holds_when_orbit_refuel_fails(tmp_path, monkeypatch):
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, refuel_ok=False, max_ticks=400)
    assert ms.s["hold"] and "transit still refused" in ms.s["hold"]


def test_replication_uses_learned_tanker_count(tmp_path, monkeypatch):
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, max_pods=2, max_ticks=420)
    assert ms.s["pods"]["2"]["status"] == "earning" and ms.s["pod"] == 2
    assert not [t for t in trace if t[1].startswith("m2") and "-transit-" in t[1] and t[1].split("f")[1][0] in "012"]
    assert ms.can_replicate()[0] is False                   # MAX_PODS=2 reached


def test_restart_mid_campaign_is_idempotent(tmp_path, monkeypatch):
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, max_ticks=9)
    ms2 = M.Mission(st, World(st))
    assert ms2.s == ms.s and ms2._pid() == ms._pid()


if __name__ == "__main__":
    import tempfile
    mp = pytest.MonkeyPatch()
    run_campaign(pathlib.Path(tempfile.mkdtemp()), mp, verbose=True)
    mp.undo()


def test_leo_mode_one_launch_per_pod_and_wear_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN", tmp_path)
    (tmp_path / "MODE").write_text("leo")
    # without the LEO_OK signoff the debris gate refuses the launch (leo_return risk > 6%)
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, max_ticks=12)
    assert any(t[2] == "rejected" and "DEBRIS GATE" in str(t[3]) for t in trace) and not any("-launch-" in k for k, _ in srv.posts)


def test_leo_mode_with_signoff(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN", tmp_path)
    (tmp_path / "MODE").write_text("leo"); (tmp_path / "LEO_OK").write_text("x")
    cat = json.loads(json.dumps(CAT))
    for n in cat["nodes"]:
        if n["id"] == "leo_return":
            n["collision_risk_pct"], n["orbital_debris_t"] = 20.9, 0.003
    monkeypatch.setattr(sys.modules[__name__], "CAT", cat)
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, max_pods=3, max_ticks=120)
    assert not [t for t in trace if t[2] == "rejected"], [t for t in trace if t[2] == "rejected"][:1]
    pods = ms.s["pods"]
    assert pods["1"]["dest"] == "leo_return" and pods["1"]["status"] == "earning" and pods["1"]["launches"] == 1
    assert any("-keeper-" in t[1] for t in trace)
    assert len(pods) == 3 and pods["3"]["status"] == "earning"       # replicated after the wear observation window
    first2 = min(t[0] for t in trace if t[1].startswith("m2"))
    assert first2 - 2300 >= M.WEAR_OBS_TICKS
    # a debris spike closes the gate again
    for n in cat["nodes"]:
        if n["id"] == "leo_return":
            n["orbital_debris_t"] = 12.0
    st.snap_put("catalog", 2400, cat)
    from swarm import verifier
    assert not verifier.node_ok(World(st), "leo_return")[0]


def test_leo_wear_blocks_replication(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN", tmp_path)
    (tmp_path / "LEO_OK").write_text("x")
    cat = json.loads(json.dumps(CAT))
    for n in cat["nodes"]:
        if n["id"] == "leo_return":
            n["collision_risk_pct"], n["orbital_debris_t"] = 20.9, 0.003
    monkeypatch.setattr(sys.modules[__name__], "CAT", cat)
    monkeypatch.setattr(FakeServer, "WEAR", 0.007, raising=False)
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, max_pods=3, max_ticks=120)
    assert len(ms.s["pods"]) == 1 and "wear" in (ms.s["waiting"] or "")


def test_scrap_only_for_registered_spent_stage(tmp_path, monkeypatch):
    from swarm import verifier
    monkeypatch.setattr(config, "RUN", tmp_path)
    (tmp_path / "LEO_OK").write_text("x")
    cat = json.loads(json.dumps(CAT))
    for n in cat["nodes"]:
        if n["id"] == "leo_return":
            n["collision_risk_pct"], n["orbital_debris_t"] = 20.9, 0.003
    monkeypatch.setattr(sys.modules[__name__], "CAT", cat)
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, max_pods=1, max_ticks=30)
    w = World(st)
    pod_asm, stage = ms.s["pods"]["1"]["asm"], ms.s["pods"]["1"]["tug"]
    bad = {"id": "x", "source": "mission", "actions": [{"kind": "scrap_assembly", "assembly_id": pod_asm}]}
    assert not verifier.verify(bad, w, st).ok                      # never a pod
    llm = {"id": "x", "source": "swarm", "actions": [{"kind": "scrap_assembly", "assembly_id": stage}]}
    assert not verifier.verify(llm, w, st).ok                      # never from the LLM
    assert ms._housekeeping() is None                               # healthy stage is kept (it carries NEV value)
    srv.asm[stage]["health"] = 0.30
    srv.step()
    prop = ms._housekeeping()
    assert prop and prop["actions"] == [{"kind": "scrap_assembly", "assembly_id": stage}]
    assert verifier.verify(prop, w, st).ok
    srv.asm[pod_asm]["health"] = 0.30
    srv.step()
    del srv.asm[stage]
    srv.step()
    assert ms._housekeeping() is None                               # no repair without a tender on station
    M.REPAIR_ENABLED_FILE.write_text("x")
    hk = ms._housekeeping()                                         # a sick POD is never scrapped; it gets a repair attempt
    assert hk and hk["actions"] == [{"kind": "repair_assembly", "assembly_id": pod_asm}]


def test_resync_after_rollback_abandons_phantom_pod(tmp_path, monkeypatch):
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, max_ticks=14)      # tug mode: pod flight + first tanker under way
    assert ms.s["pods"]["1"]["tug"]
    srv.asm.clear()                                                             # server rolled back: nothing of pod 1 exists
    srv.asm["asm-old"] = {"node_id": "leo_return", "fuel_t": 3.0, "in_transit": False, "label": "old stage"}
    srv.kits.clear(); srv.queue = []
    srv.step()
    ms.resync()
    assert ms.s["pod"] == 2 and ms.s["step"] == "lifter" and ms.s["pad_lifter"] is None and ms.s["hold"] is None
    assert ms.s["pods"]["1"]["status"] == "abandoned_after_reset"
    prop = ms.next_proposal() or (srv.step(), srv.step(), ms.next_proposal())[2]
    assert prop["id"].startswith("m2f0-lifter-")


def test_hold_auto_resumes_without_spending_loop(tmp_path, monkeypatch):
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, need_dv={"meo_ring": 9000.0, "geo_ring": 9000.0}, max_ticks=900, auto_resume=6)
    assert len(ms.s["pods"]["1"]["tankers"]) == M.MAX_TANKERS              # auto-resume never buys more tankers
    assert sum(1 for t in trace if "-buy-" in t[1]) == M.MAX_TANKERS + 1
    assert ms.s.get("auto_resumes", 0) >= 2


def test_repair_tender_flow(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN", tmp_path)
    (tmp_path / "MODE").write_text("tug"); (tmp_path / "LEO_OK").write_text("x"); (tmp_path / "TENDER").write_text("x")
    cat = json.loads(json.dumps(CAT))
    for n in cat["nodes"]:
        if n["id"] == "leo_return":
            n["collision_risk_pct"], n["orbital_debris_t"] = 20.9, 0.003
    monkeypatch.setattr(sys.modules[__name__], "CAT", cat)
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, max_pods=1, max_ticks=160)
    assert ms.s["pods"]["1"]["status"] == "earning"                 # normal tug pod first
    t = ms.s["pods"][str(ms.s["tender_pod"])]
    assert t["status"] == "tender" and t["dest"] == "leo_return" and t["launches"] == 1 and not t["tankers"]
    assert (tmp_path / "REPAIR_OK").exists()
    assert any(a.get("blueprint_id") == "uav_tender" for x in trace for a in x[4])
    assert not [x for x in trace if x[2] == "rejected"]


def test_parts_starved_repair_salvages_a_stage_and_requests_spares(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUN", tmp_path)
    (tmp_path / "MODE").write_text("leo"); (tmp_path / "LEO_OK").write_text("x")
    ms, srv, trace, st = run_campaign(tmp_path, monkeypatch, max_pods=2, max_ticks=200)
    M.REPAIR_ENABLED_FILE.write_text("x")
    monkeypatch.setattr(M, "SUPPLY_MIN_SICK", 2)
    pods = [p["asm"] for p in ms.s["pods"].values() if p.get("asm")]
    stages = [p["tug"] for p in ms.s["pods"].values() if p.get("tug")]
    assert len(pods) == 2 and len(stages) == 2
    for a in pods:
        srv.asm[a]["health"] = 0.6
    srv.asm[stages[0]]["health"], srv.asm[stages[1]]["health"] = 0.7, 0.5
    srv.step()
    hk = ms._housekeeping()
    assert hk["actions"][0]["kind"] == "repair_assembly"            # healthy-enough stages are kept while parts last
    ms.on_result({"source": "mission", "idem": "uav-" + hk["id"] + "-abc", "status": "failed", "actions": hk["actions"],
                  "receipts": [{"ok": False, "summary": "off-Earth robotic repair at 'leo_return' requires 1.24t structural_parts (have 0.36t) + 0.27t avionics (have 0.02t)"}]})
    assert ms.s["parts_short"] and ms.s["avio_short"]
    hk = ms._housekeeping()
    assert hk["actions"] == [{"kind": "scrap_assembly", "assembly_id": stages[1]}]     # weakest stage first
    from swarm import verifier
    assert verifier.verify(hk, ms.world, st).ok
    del srv.asm[stages[1]]
    srv.step()
    st.snap_put("catalog", srv.tick, CAT)   # the fake campaign has no periodic refresh
    hk = ms._housekeeping()
    assert hk["actions"][0]["kind"] == "repair_assembly"            # one stage per observed shortage, then repairs resume
    assert (tmp_path / "SUPPLY").exists() and ms.s["supply_tick"]   # avionics only comes from Earth
    (tmp_path / "SUPPLY").unlink()
    ms.s["avio_short"] = ms.world.tick
    ms._housekeeping()
    assert not (tmp_path / "SUPPLY").exists()                       # rate limited
    ms.s["supply_tick"] = -9999
    for a in pods:
        srv.asm[a]["health"] = 0.95
    srv.step()
    ms.s["avio_short"] = ms.world.tick
    ms._housekeeping()
    assert not (tmp_path / "SUPPLY").exists()                       # no flight for a healthy fleet


def test_resync_after_completed_resupply_still_honors_pod_limit(tmp_path, monkeypatch):
    ms, srv, _, st = run_campaign(tmp_path, monkeypatch, max_pods=1)
    ms.s.update(pod=2, step="next", f=0)
    ms.pod().update(kind="supply", status="supply", launches=1)
    ms.resync()
    srv.step()
    srv.step()
    assert ms.next_proposal() is None
    assert ms.s["pod"] == 2 and ms.s["step"] == "next" and ms.pod()["status"] == "supply"
    assert "MAX_PODS" in ms.s["waiting"] and ms.revenue_pod_count() == 1


def test_revenue_slots_ignore_support_and_lost_without_reusing_ids(tmp_path, monkeypatch):
    ms, srv, _, st = run_campaign(tmp_path, monkeypatch)
    p = ms.pod()
    assert ms.revenue_pod_count() == 1
    for i, kind in ((2, "tender"), (3, "supply")):
        ms.s["pods"][str(i)] = {"kind": kind, "status": kind, "kit": f"uav_kit_{i}"}
    ms.s["pods"]["4"] = {"status": "abandoned_after_reset"}
    ms.s["pods"]["5"] = {"status": "lost"}
    ms.s.update(pod=3, step="next")
    assert ms.revenue_pod_count() == 1 and not ms.can_replicate()[0]
    del srv.asm[p["asm"]]
    srv.earning.clear()
    srv.step()
    assert ms.revenue_pod_count() == 1
    srv.step()
    srv.step()
    assert ms.revenue_pod_count() == 0
    ms.s["pod"] = 6
    ms.pod()
    assert ms.revenue_pod_count() == 1


def test_supply_two_batches_restart_and_partial_receipt(tmp_path, monkeypatch):
    from swarm import verifier
    ms, srv, _, st = run_campaign(tmp_path, monkeypatch, max_ticks=1)
    ms.s.update(step="buy", f=0, bought=[], wait_until=0)
    ms.pod()["kind"] = "supply"
    (tmp_path / "BIG_SPEND").write_text("400000")
    cat = ms.world.catalog()
    cat["spot_prices_by_hub"][config.HOME_PAD].update(
        lox=240, lch4=350, lh2=605, avionics=28575, structural_parts=3410)
    st.snap_put("catalog", srv.tick, cat)
    def receipt(prop, oks):
        ms.on_result({"source": "mission", "idem": executor.idem_key(prop["id"], prop["actions"]),
                      "status": "confirmed" if all(oks) else "failed", "actions": prop["actions"],
                      "receipts": [{"ok": ok} for ok in oks]})
    fuel = ms.next_proposal()
    assert {a["commodity"] for a in fuel["actions"]} == set(M.BUY)
    assert verifier.verify(fuel, ms.world, st).ok
    receipt(fuel, [True]*3)
    assert ms.s["step"] == "buy" and not ms.s["att"].get(ms._key())
    ms = M.Mission(st, World(st))
    spares = ms.next_proposal()
    assert {a["commodity"] for a in spares["actions"]} == set(M.SUPPLY_CARGO)
    assert verifier.verify(spares, ms.world, st).ok
    assert not verifier.verify(dict(fuel, actions=fuel["actions"] + spares["actions"]), ms.world, st).ok
    receipt(spares, [True, False])
    retry = ms.next_proposal()
    assert retry["actions"] == spares["actions"][1:]
    receipt(retry, [True])
    assert ms.s["step"] == "fuel"


def test_supply_debris_gate_waits_without_rebuying(tmp_path, monkeypatch):
    from swarm import verifier
    ms, srv, _, st = run_campaign(tmp_path, monkeypatch, max_ticks=1)
    cat = ms.world.catalog()
    leo = next(n for n in cat["nodes"] if n["id"] == M.LEO)
    def debris(value, age=0):
        leo["orbital_debris_t"] = value
        st.snap_put("catalog", srv.tick-age, cat)
    ms.s.update(step="next", f=0, wait_until=0)
    ms.pod()["status"] = "earning"
    flag = tmp_path / "SUPPLY"
    flag.write_text("request")
    debris(10.1)
    assert ms.next_proposal() is None and flag.exists() and ms.s["pod"] == 1
    debris(10)
    assert ms.next_proposal() and not flag.exists() and ms.pod()["kind"] == "supply"
    ms.s.update(step="buy", bought=list(M.BUY))
    for value, age in [(12, 0), (None, 0), (1, 41)]:
        debris(value, age)
        assert ms.next_proposal() is None and ms.s["bought"] == list(M.BUY)
    debris(9)
    assert {a["commodity"] for a in ms.next_proposal()["actions"]} == set(M.SUPPLY_CARGO)
    ms.s.update(step="launch", bought=list(M.BUY) + list(M.SUPPLY_CARGO))
    ms.world.reg_put("notes", "flight_sw_bound", True)
    proposal = ms.next_proposal()
    assert verifier.verify(proposal, ms.world, st).ok
    debris(10.01)
    assert not verifier.verify(proposal, ms.world, st).ok
    assert ms.next_proposal() is None and ms.s["step"] == "launch"
    debris(10)
    assert ms.next_proposal()["actions"] == proposal["actions"]


def test_capped_parts_recovery_and_repair_priority(tmp_path, monkeypatch):
    ms, srv, _, st = run_campaign(tmp_path, monkeypatch, max_ticks=1)
    M.REPAIR_ENABLED_FILE.write_text("repair")
    (tmp_path / "RECOVERY").write_text("6 2700")
    ms.s.update(step="next", pod=7, parts_short=srv.tick, wait_until=0)
    for i, health in enumerate([.42, .25, .1, 0, .05], 1):
        aid = f"asm-{i}"
        srv.asm[aid] = dict(health=health, node_id=M.LEO, in_transit=False)
        ms.s["pods"][str(i)] = dict(asm=aid, status="earning")
    for i in [6, 7]:
        ms.s["pods"][str(i)] = dict(kind="supply", status="supply")
    srv.step()
    assert ms._recovery_due()
    srv.cash = 1199999
    srv.step()
    assert not ms._recovery_due()
    srv.cash = 1500000
    srv.step()
    assert ms._recovery_due()
    ms._st_next()
    assert ms.s["pod"] == 8 and ms.pod()["kind"] == "supply"
    ms.pod()["status"] = "supply"
    assert not ms._recovery_due()
    ms.s["parts_short"] = None
    prop = ms._housekeeping()
    assert [a["assembly_id"] for a in prop["actions"]] == ["asm-3", "asm-2", "asm-1"]
