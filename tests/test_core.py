import json, os, pathlib, sys, tempfile
import pytest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from swarm import config
from swarm.store import Store
from swarm.world import World
from swarm.vmlint import lint_source
from swarm import verifier, executor, salesdesk
from swarm.ingest import Ingestor

ROOT = pathlib.Path(__file__).resolve().parent.parent
CAT = json.loads((ROOT / "research" / "v1_catalog.json").read_text())


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LIVE_FILE", tmp_path / "LIVE")
    monkeypatch.setattr(config, "SIGNOFFS", tmp_path)
    monkeypatch.setattr(config, "RUN", tmp_path)
    monkeypatch.setattr(config, "LAUNCH_FILE", tmp_path / "LAUNCH_GO")
    monkeypatch.setattr(config, "BIGSPEND_FILE", tmp_path / "BIG_SPEND")
    monkeypatch.setattr(config, "STOP_FILE", tmp_path / "STOP")
    monkeypatch.setattr(config, "PAUSE_FILE", tmp_path / "PAUSED")
    st = Store(tmp_path / "t.db")
    st.set("current_tick", 2300)
    st.snap_put("catalog", 2300, CAT)
    st.snap_put("whoami", 2300, {"net_economic_value": 4159271.0, "cash_usd": 4000000.0})
    st.add_packets(0, [{"seq": 1, "tick": 2300, "kind": "telemetry_pulse", "data": {
        "cash": 4000000.0, "credit_debt": 0.0, "home_weather": {"clearance": "clear"},
        "assemblies": [{"assembly_id": "asm_starter_lifter_1", "node_id": "earth_wenchang"}]}}])
    return st, World(st), tmp_path


class FakeApi:
    def __init__(self): self.posts = []; self.pages = []
    def post_actions(self, actions, key): self.posts.append((key, actions)); return {"ok": True, "queued": len(actions)}
    def stream(self, after_seq, limit=1000): return self.pages.pop(0)


def P(*actions, pid="t1"):
    return {"id": pid, "source": "test", "actions": list(actions), "rationale": "t"}


def test_lint_rejects_vm_violations():
    bad = "import os\ndef step(telem, mem):\n    a, b = 1, 2\n    try:\n        x = lambda: 1\n    except Exception:\n        pass\n    return {}\n"
    v = lint_source(bad, "step")
    assert any("tuple" in x for x in v) and any("try" in x for x in v) and any("lambda" in x for x in v) and any("import" in x for x in v)
    assert lint_source("def step(telem, mem):\n    if telem is None:\n        return {}\n    return {}\n", "step")
    assert lint_source("def step(t, m):\n    return {}\n", "step")
    assert lint_source("x" * 30000, "step")


def test_duty_sample_is_bounded_and_restart_safe(env, monkeypatch):
    from swarm.api import Api
    st, _, _ = env
    api = Api.__new__(Api)
    calls = []
    def read(method, path, retry_safe, params):
        calls.append((method, path, retry_safe, params))
        return {"assemblies": [{"id": "a"}]}
    monkeypatch.setattr(api, "_req", read)
    for tick, label in [(100, "before"), (110, "after"), (134, "before"), (135, "other"), (136, "after")]:
        api.sample_duty(st, tick, label)
    assert calls == [("GET", "/v1/company/telemetry", False, {"compact": 0})]*2
    assert st.snap_tick("duty_before") == 100 and st.snap_tick("duty_after") == 136
    assert st.snap("duty_after") == {"a": {"id": "a"}}


def test_duty_ramp_and_fallback(monkeypatch):
    from site_sw import pod_fdir_v3 as controller
    from swarm.duty import SOURCE
    assert not lint_source(SOURCE.read_text(), "step_site")
    monkeypatch.setattr(controller, "clamp", lambda v, lo, hi: min(hi, max(lo, v)), raising=False)
    t = dict(loop_a_kpa=200, loop_b_kpa=240, health=0.98, solar_flux=1, bus_temp_k=292,
             battery_cap_kwh=150, battery_kwh=150, last_power_ratio=1, last_thermal_ratio=1,
             has_active_fault=False, collision_risk_pct=100)
    mem = {}
    run = [controller.step_site(t, mem) for _ in range(25)]
    assert [c["duty_cycle"] for c in run] == [0.55]*4 + [0.65]*20 + [0.75]
    assert all(c["coolant_loop"] == "loop_b" and c["evade_conjunction"] and not c["cryocooler_kw"] for c in run)
    for case, limit in [
            ({"loop_b_kpa": 237}, .55), ({"loop_a_kpa": None}, .55),
            ({"health": .89}, .55), ({"health": None}, .55), ({"battery_kwh": 100}, .55),
            ({"last_power_ratio": .94}, .55), ({"last_thermal_ratio": None}, .55),
            ({"bus_temp_k": 310}, .55), ({"bus_temp_k": 325.1}, 0),
            ({"has_active_fault": True}, .55), ({"sel_latched": True}, 0),
            ({"flare_active": True}, .1), ({"solar_flux": 0}, 0),
            ({"loop_a_kpa": 240, "loop_b_kpa": 200}, .55), ({"loop_a_kpa": 240}, 1),
            ({"loop_a_kpa": 240, "bus_temp_k": 326}, 0), ({"loop_a_kpa": 0, "loop_b_kpa": 0}, 0)]:
        saved = mem.copy()
        cmd = controller.step_site(dict(t, **case), saved)
        assert cmd["duty_cycle"] == limit and saved["stable_b"] == 0, case
        assert controller.step_site(t, saved)["duty_cycle"] == .55


@pytest.mark.parametrize("rollback", ["hot", "removed", "changed"])
def test_duty_bound_only_on_one_signed_pod_after_receipt(env, rollback):
    from swarm import duty
    st, w, tmp = env
    flag = tmp / "DUTY_CANARY"
    (tmp / "LIVE").write_text("go")
    w.reg_put("programs", duty.SITE_PROG[0], {"id": "edge-old"})
    st.set("mission", {"step": "launch", "pods": {"1": {"asm": "asm-1", "kit": "uav_kit_1", "status": "earning"}}})
    original = st.get("mission")
    pod = dict(assembly_id="asm-1", node_id=duty.LEO, link_tier="high_gain_pass", label="uav_kit_1",
               bus_temp_k=293, health=.97, power_ratio=1, has_fault=False)
    def pulse():
        st.add_packets(0, [{"seq": st.get("last_seq") + 1, "tick": 2300, "kind": "telemetry_pulse",
                            "data": {"assemblies": [pod, dict(pod, assembly_id="asm-2", label="uav_kit_2")]}}])
    def confirm(ex, **data):
        st.add_packets(0, [{"seq": st.get("last_seq") + 1, "tick": 2300, "kind": "action_receipt",
                            "data": dict(data, ok=True, summary="ok")}])
        assert ex.reconcile()["status"] == "confirmed"
    pulse()
    st.snap_put("duty_check", 2299, {"asm-1": dict(label=pod["label"], site_autonomy_program_id="edge-old",
                                                   hardware=dict(coolant_loop_cmd=2, loop_b_kpa=240))})
    assert duty.proposal(w) is None
    flag.write_text("asm-1")
    st.snap_put("whoami", 2300, dict(tick=2300, company_id="other"))
    assert duty.proposal(w) is None
    st.snap_put("whoami", 2300, dict(tick=2300, company_id=config.COMPANY_ID))
    api = FakeApi()
    ex = executor.Executor(api, st, w, live_flag=True)
    upload = duty.proposal(w)
    assert upload["actions"][0]["kind"] == "upload_site_autonomy"
    assert ex.submit(upload)[0] == "queued" and duty.proposal(w) is None
    confirm(ex, created_id="edge-new")
    assert duty.proposal(w) is None
    assert st.get("duty_trial")["program"] == "edge-new"
    w = World(st)
    pod["has_fault"] = True
    pulse()
    assert duty.proposal(w) is None
    pod["has_fault"] = False
    pulse()
    bind = duty.proposal(w)
    assert bind["actions"] == [dict(kind="bind_site_autonomy", assembly_id="asm-1", program_id="edge-new")]
    for pid in ["edge-new", duty.TRIAL]:
        wrong = dict(bind, actions=[dict(bind["actions"][0], assembly_id="asm-2", program_id=pid)])
        assert not verifier.verify(wrong, w, st).ok
    assert ex.submit(bind)[0] == "queued"
    confirm(ex)
    assert duty.proposal(w) is None
    if rollback == "removed":
        flag.unlink()
    elif rollback == "changed":
        flag.write_text("asm-2")
    else:
        pod["bus_temp_k"] = 325.1
        pulse()
    restore = duty.proposal(w)
    assert restore["actions"] == [dict(kind="bind_site_autonomy", assembly_id="asm-1", program_id="edge-old")]
    assert ex.submit(restore)[0] == "queued"
    confirm(ex)
    flag.write_text("asm-1")
    assert duty.proposal(w) is None and len(api.posts) == 3 and st.get("mission") == original


@pytest.mark.parametrize("f,e", [("flight_sw/ascent_v1.py", "step"), ("flight_sw/rtls_v1.py", "step"), ("site_sw/tc_pod_v1.py", "step_site")])
def test_lint_accepts_known_good(f, e):
    assert lint_source((ROOT / f).read_text(), e) == []


def test_denied_and_unknown_kinds(env):
    st, w, _ = env
    for k in ["scrap_assembly", "repack_assembly", "draw_credit", "transfer_cargo", "set_trusted_peers", "build_earth_pad", "delete_blueprint", "made_up"]:
        v = verifier.verify(P({"kind": k, "assembly_id": "asm_starter_lifter_1", "amount": 1}), w, st)
        assert not v.ok, k


def test_placeholder_and_unknown_ids(env):
    st, w, _ = env
    assert not verifier.verify(P({"kind": "deploy_kit", "kit_id": "<kit id>"}), w, st).ok
    assert not verifier.verify(P({"kind": "bind_site_autonomy", "assembly_id": "asm-99999", "program_id": "edge-1"}), w, st).ok
    assert not verifier.verify(P({"kind": "set_policy"}), w, st).ok          # missing required field


def test_spend_caps_and_bigspend(env):
    st, w, tmp = env
    buy = {"kind": "spot_trade", "node_id": "earth_wenchang", "commodity": "lox", "delta_tonnes": 400.0}
    v = verifier.verify(P(buy), w, st)
    assert not v.ok and any("per-proposal cap" in r for r in v.reasons) and v.est_cost > 50000
    (tmp / "BIG_SPEND").write_text("200000")
    assert verifier.verify(P(buy), w, st).ok
    small = {"kind": "spot_trade", "node_id": "earth_wenchang", "commodity": "lox", "delta_tonnes": 10.0}
    assert verifier.verify(P(small), w, st).ok
    st.snap_put("whoami", 2300, {"net_economic_value": 1_200_000.0})          # NEV floor
    assert any("NEV floor" in r for r in verifier.verify(P(small), w, st).reasons)
    assert not verifier.verify(P({"kind": "spot_trade", "node_id": "earth_wenchang", "commodity": "refined_rarex", "delta_tonnes": 1}), w, st).ok


def test_debris_gate_on_deploy(env):
    st, w, _ = env
    w.reg_put("kits", "kit-1", {"node_id": "leo_equatorial"})
    v = verifier.verify(P({"kind": "deploy_kit", "kit_id": "kit-1"}), w, st)
    assert not v.ok and any("DEBRIS GATE" in r for r in v.reasons)
    w.reg_put("kits", "kit-1", {"node_id": "meo_ring"})
    assert verifier.verify(P({"kind": "deploy_kit", "kit_id": "kit-1"}), w, st).ok
    w.reg_put("kits", "kit-2", {})
    assert not verifier.verify(P({"kind": "deploy_kit", "kit_id": "kit-2"}), w, st).ok


def test_launch_gates(env):
    st, w, tmp = env
    L = {"kind": "launch_transit", "assembly_id": "asm_starter_lifter_1", "destination_node": "leo_return", "launch_azimuth_deg": 138.8}
    r = verifier.verify(P(L), w, st).reasons
    assert any("LAUNCH_GO" in x for x in r) and any("test-stand" in x for x in r) and any("DEBRIS" in x for x in r)
    (tmp / "LAUNCH_GO").write_text("go")
    w.reg_put("teststand", "flight", {"passed": True, "spaceport_id": "earth_wenchang", "azimuth_deg": 138.8})
    w.reg_put("notes", "flight_sw_bound", True)
    w.reg_put("notes", "final_node", "meo_ring")
    assert verifier.verify(P(L), w, st).ok
    assert not verifier.verify(P(dict(L, launch_azimuth_deg=30.0)), w, st).ok          # outside corridor
    assert not verifier.verify(P(dict(L, weather_override=True)), w, st).ok
    w.reg_put("notes", "final_node", "leo_equatorial")
    assert not verifier.verify(P(L), w, st).ok


def test_upload_lint_gate(env):
    st, w, _ = env
    assert not verifier.verify(P({"kind": "upload_site_autonomy", "name": "x", "source": "def step_site(telem, mem):\n    return (1, 2)\n"}), w, st).ok
    assert verifier.verify(P({"kind": "upload_site_autonomy", "name": "x", "source": (ROOT / "site_sw/tc_pod_v1.py").read_text()}), w, st).ok


def test_executor_dry_then_live_and_receipts(env):
    st, w, tmp = env
    api = FakeApi()
    ex = executor.Executor(api, st, w, live_flag=False)
    prop = P({"kind": "spot_trade", "node_id": "earth_wenchang", "commodity": "lox", "delta_tonnes": 5.0})
    assert ex.submit(prop)[0] == "dry" and api.posts == []
    ex = executor.Executor(api, st, w, live_flag=True)
    assert ex.submit(prop)[0] == "dry"                      # --live without signoffs/LIVE is still dry
    (tmp / "LIVE").write_text("go")
    assert ex.submit(prop)[0] == "queued" and len(api.posts) == 1
    assert ex.submit(P({"kind": "send_comms", "topic": "a", "body": "b"}, pid="t2"))[0] == "busy"
    assert ex.submit(prop)[0] == "duplicate" and len(api.posts) == 1      # same idempotency key never re-sent
    assert ex.reconcile() is None
    st.add_packets(0, [{"seq": 2, "tick": 2301, "kind": "action_receipt", "data": {"ok": True, "summary": "bought 5t lox", "tick": 2301}}])
    row = ex.reconcile()
    assert row["status"] == "confirmed" and not ex.busy()
    (tmp / "STOP").write_text("x")
    assert ex.submit(P({"kind": "send_comms", "topic": "a", "body": "b"}, pid="t3"))[0] == "dry"   # kill switch


def test_executor_failed_and_timeout(env):
    st, w, tmp = env
    (tmp / "LIVE").write_text("go")
    ex = executor.Executor(FakeApi(), st, w, live_flag=True)
    ex.submit(P({"kind": "send_comms", "topic": "a", "body": "b"}))
    st.add_packets(0, [{"seq": 5, "tick": 2301, "kind": "action_receipt", "data": {"ok": False, "summary": "nope"}}])
    assert ex.reconcile()["status"] == "failed"
    ex.submit(P({"kind": "send_comms", "topic": "a", "body": "c"}, pid="t9"))
    st.set("current_tick", 2400)
    assert ex.reconcile()["status"] == "unconfirmed"


def test_ingestor_dedup_epoch_reset_and_backfill(env):
    st, w, _ = env
    api = FakeApi()
    ing = Ingestor(api, st)
    pk = lambda s, t=2301: {"seq": s, "tick": t, "kind": "event", "data": {"s": s}}
    api.pages = [{"stream_epoch": 0, "latest_seq": 4, "current_tick": 2301, "has_more": True, "packets": [pk(2), pk(3)]},
                 {"stream_epoch": 0, "latest_seq": 4, "current_tick": 2301, "has_more": False, "packets": [pk(3), pk(4)]}]
    new = ing.poll()
    assert [p["seq"] for p in new] == [2, 3, 4] and st.get("last_seq") == 4
    api.pages = [{"stream_epoch": 1, "latest_seq": 2, "current_tick": 5, "has_more": False, "packets": []},
                 {"stream_epoch": 1, "latest_seq": 2, "current_tick": 5, "has_more": False, "packets": [pk(1, 5), pk(2, 5)]}]
    new = ing.poll()
    assert st.get("stream_epoch") == 1 and st.get("last_seq") == 2 and len(new) == 2 and st.get("need_resync")
    api.pages = [{"stream_epoch": 1, "latest_seq": 90, "current_tick": 40, "has_more": False, "buffer_evicted_before_seq": 80, "packets": [pk(80, 40)]}]
    ing.poll()
    assert ing.gaps == 1


def test_salesdesk(env):
    st, w, _ = env
    w.reg_put("listings", "ascent", {"terms_kind": "software_license", "ident_field": "program_id", "ident_value": "gnc-1", "floor_price": 9000})
    good = {"id": "p2p-1", "status": "proposed", "proposer_id": "co-1", "counterparty_id": config.COMPANY_ID,
            "terms": {"kind": "software_license", "program_id": "gnc-1"}, "payment": 9000}
    assert salesdesk.contract_acceptable(good, w)[0]
    assert not salesdesk.contract_acceptable(dict(good, payment=100), w)[0]
    assert not salesdesk.contract_acceptable(dict(good, terms={"kind": "commodity_delivery", "node_id": "earth", "commodity": "lox", "quantity": 5}), w)[0]
    assert not salesdesk.contract_acceptable(dict(good, proposer_id=config.COMPANY_ID, counterparty_id="co-1"), w)[0]
    st.snap_put("contracts", 2300, {"contracts": [good]})
    props = salesdesk.proposals(w)
    assert len(props) == 1 and verifier.verify(props[0], w, st).ok


def test_duty_rollout_qualifies_each_pod_and_survives_restart(env):
    import hashlib
    from swarm import duty, rollout
    st, w, tmp = env
    (tmp / "MAX_PODS").write_text("3")
    (tmp / "DUTY_CANARY").write_text("asm-1")
    (tmp / "LIVE").write_text("go")
    w.reg_put("programs", duty.SITE_PROG[0], {"id": "edge-old"})
    w.reg_put("programs", duty.TRIAL, {"id": "edge-new"})
    st.set("duty_trial", dict(target="asm-1", prior="edge-old", program="edge-new",
                              sha256=hashlib.sha256(duty.SOURCE.read_bytes()).hexdigest()))
    pods, pulse, sample = {}, [], {}
    for i in range(1, 4):
        aid, label = f"asm-{i}", f"uav_kit_{i}"
        pods[str(i)] = dict(asm=aid, kit=label, status="earning")
        pulse.append(dict(assembly_id=aid, label=label, bus_temp_k=293, battery_kwh=150, power_ratio=1,
                          has_fault=False, health=.98, link_tier="high_gain_pass", node_id=duty.LEO))
        sample[aid] = dict(label=label, battery_kwh=150, last_power_ratio=1, last_thermal_ratio=1, health=.98,
                           hardware=dict(bus_temp_k=293, coolant_loop_cmd=2, loop_b_kpa=240),
                           policy=dict(duty_cycle=.55), site_autonomy_program_id="edge-old")
    st.set("mission", dict(step="next", pods=pods))

    def qualify(aid):
        sample[aid].update(site_autonomy_program_id="edge-new", policy=dict(duty_cycle=.75),
                           site_autonomy_mem=dict(ticks=80, stable_b=24, peak_k=305))

    def observe(tick):
        st.set("current_tick", tick)
        st.snap_put("whoami", tick, dict(tick=tick, company_id=config.COMPANY_ID))
        seq = st.get("last_seq")
        start = max(tick - 40, st.latest("telemetry_pulse")["tick"] + 1)
        st.add_packets(0, [dict(seq=seq+i+1, kind="telemetry_pulse", tick=n, data=dict(assemblies=pulse))
                           for i, n in enumerate(range(start, tick + 1))])
        st.snap_put("duty_previous", tick-40, sample)
        st.snap_put("duty_rollout", tick, sample)

    def bind(aid, tick, status="confirmed"):
        prop = duty._proposal("bind", dict(kind="bind_site_autonomy", assembly_id=aid, program_id="edge-new"))
        key = executor.idem_key(prop["id"], prop["actions"])
        st.journal_add(key, tick, "mission", prop["actions"], 0, status, 0)
        st.journal_update(key, status, receipts=[dict(ok=status == "confirmed", tick=tick+1)])
        return key

    bind("asm-1", 2240)
    qualify("asm-1")
    observe(2400)
    assert not rollout.should_sample(w) and duty.proposal(w) is None
    flag = tmp / "DUTY_ROLLOUT"
    flag.write_text("edge-wrong")
    assert duty.proposal(w) is None
    flag.write_text("edge-new")
    assert rollout.should_sample(w)
    st.set("telemetry_last_tick", 2400)
    assert not rollout.should_sample(w)
    prop = duty.proposal(w)
    assert prop["actions"][0]["assembly_id"] == "asm-2" and verifier.verify(prop, w, st).ok
    wrong = dict(prop, actions=[dict(prop["actions"][0], assembly_id="asm-3")])
    assert not verifier.verify(wrong, w, st).ok
    assert not verifier.verify(dict(prop, actions=prop["actions"] * 2), w, st).ok
    flag.unlink()
    assert not verifier.verify(prop, w, st).ok
    flag.write_text("edge-new")
    for state in ("queued", "unconfirmed", "failed", "deferred", "error"):
        bind("asm-2", 2400, state)
        assert duty.proposal(World(st)) is None
    bind("asm-2", 2400)
    qualify("asm-2")
    observe(2559)
    assert duty.proposal(World(st)) is None
    observe(2560)
    w = World(st)
    assert duty.proposal(w)["actions"][0]["assembly_id"] == "asm-3"
    prior = st.snap("duty_previous")
    prior["asm-2"]["policy"]["duty_cycle"] = .55
    st.snap_put("duty_previous", 2520, prior)
    assert duty.proposal(w) is None
    st.snap_put("duty_previous", 2520, sample)
    assert duty.proposal(w) is not None
    st.set("current_tick", 2567)
    assert duty.proposal(w) is None
    for i, (obj, field, value) in enumerate([(pulse[0], "has_fault", True), (pulse[0], "bus_temp_k", 311),
                              (pulse[1], "power_ratio", .8), (sample["asm-1"], "last_thermal_ratio", .8),
                              (sample["asm-2"]["site_autonomy_mem"], "stable_b", 12),
                              (sample["asm-2"]["site_autonomy_mem"], "peak_k", 320),
                              (sample["asm-3"], "health", .92), (sample["asm-3"]["policy"], "duty_cycle", 1),
                              (sample["asm-3"]["hardware"], "loop_b_kpa", 190)]):
        previous, obj[field] = obj[field], value
        observe(2620 + i*50)
        assert duty.proposal(w) is None, field
        obj[field] = previous
    observe(3100)
    assert duty.proposal(w) is not None
    st.db.execute("DELETE FROM packets WHERE tick=3080")
    assert duty.proposal(w) is None
    pulse[1]["bus_temp_k"] = 326
    observe(3150)
    assert duty.proposal(w)["actions"] == [dict(kind="bind_site_autonomy", assembly_id="asm-2", program_id="edge-old")]


def test_rolling_observation_quota(env, monkeypatch):
    from swarm.api import Api
    st, _, _ = env
    api = Api.__new__(Api)
    calls = []
    def read(*args, **kwargs):
        calls.append(args)
        return {"assemblies": {"a": {"id": "a"}}}
    monkeypatch.setattr(api, "_req", read)
    for tick in (1, 2, 40, 41, 42):
        api.sample_duty(st, tick, "rollout")
    assert len(calls) == 2 and st.snap_tick("duty_rollout") == 41
    assert st.snap_tick("duty_previous") == 1


def test_only_signed_zero_health_pods_after_three_pulses(env):
    from swarm import salvage
    st, w, tmp = env
    st.snap_put("whoami", 2300, dict(company_id=config.COMPANY_ID, tick=2300))
    st.set("mission", dict(pods={"1": dict(asm="asm-1", kit="uav_kit_1", status="earning")}))
    prop = dict(P(dict(kind="scrap_assembly", assembly_id="asm-1"), pid="hk-wreck-asm-1"), source="mission")
    for tick in range(2301, 2305):
        st.set("current_tick", tick)
        pod = dict(assembly_id="asm-1", label="uav_kit_1", node_id="leo_return", in_transit=False,
                   link_tier="high_gain_pass", health=.01 if tick == 2301 else 0, power_ratio=0)
        st.add_packets(0, [dict(seq=tick, tick=tick, kind="telemetry_pulse", data=dict(assemblies=[pod]))])
        assert verifier.verify(prop, w, st).ok == (tick == 2304)
        if tick == 2301:
            (tmp / "WRECKS").write_text("asm-1")
    assert salvage.next_wreck(w) == "asm-1" and verifier.verify(prop, w, st).ok
    assert not verifier.verify(dict(prop, actions=prop["actions"]*2), w, st).ok
    st.journal_add("uav-hk-wreck-asm-1-x", tick, "mission", prop["actions"], 0, "failed", 0)
    assert salvage.next_wreck(w) is None
