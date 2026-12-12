"""One-shot HITL test stand run (metered: $2,000 flight / $750 autonomy). Never auto-retries. Holds the token lock.
usage: teststand.py flight <azimuth> <payload_t> [fuel_fraction]   |   teststand.py autonomy <scenario> <site_program_path>"""
import json, sys, pathlib, time
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from swarm import config, lock
from swarm.api import Api, ApiError
from swarm.store import Store
from swarm.world import World
from swarm.vmlint import lint_source

lock.acquire_or_exit()
api, st = Api(), Store()
w = World(st)
which = sys.argv[1]
if which == "flight":
    az, payload = float(sys.argv[2]), float(sys.argv[3])
    asc, rtls = (ROOT / "flight_sw/ascent_v1.py").read_text(), (ROOT / "flight_sw/rtls_v1.py").read_text()
    assert not lint_source(asc, "step") and not lint_source(rtls, "step")
    body = {"blueprint_id": "bp_starter_lifter_mk1", "phase": "ascent", "spaceport_id": config.HOME_PAD,
            "launch_azimuth_deg": az, "payload_mass_t": payload, "script": asc, "booster_script": rtls}
    if len(sys.argv) > 4:
        body["fuel_fraction"] = float(sys.argv[4])
else:
    src = (ROOT / sys.argv[3]).read_text()
    assert not lint_source(src, "step_site"), lint_source(src, "step_site")
    body = {"code": src, "scenario": sys.argv[2], "ticks": 72, "seed": 42}
try:
    r = api.test_stand(which, body)
except ApiError as e:
    print("ERROR", e.status, json.dumps(e.body)[:800]); sys.exit(1)
out = ROOT / "run" / f"teststand_{which}_{int(time.time())}.json"
out.write_text(json.dumps(r))
slim = {k: v for k, v in r.items() if k not in ("telemetry", "booster_telemetry", "trace")}
print(json.dumps(slim, indent=1)[:3500])
if which == "flight":
    ok = r.get("outcome") == "success" and (r.get("achieved_periapsis_m") or 0) >= 150_000
    if ok:
        w.reg_put("teststand", "flight", {"passed": True, "spaceport_id": config.HOME_PAD, "azimuth_deg": az, "payload_t": payload,
                                          "booster_recovered": r.get("booster_recovered"), "prop_remaining_t": r.get("propellant_remaining_t"), "file": out.name})
    print("PASS" if ok else "FAIL")
else:
    notes = [t.get("note") for t in (r.get("trace") or []) if t.get("note")]
    hs = [t.get("health", 1) for t in (r.get("trace") or [])]
    print("notes:", sorted(set(map(str, notes)))[:12], "min_health:", min(hs) if hs else None)
