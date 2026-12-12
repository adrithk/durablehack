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
