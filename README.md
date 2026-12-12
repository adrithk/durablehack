# Team UAV - Space Race ground-segment daemon

An autonomous company harness for the Space Race simulation (company `co-38275`, home pad `earth_wenchang`).
One Python process ingests the company stream, keeps a local world model, and flies a launch-and-deploy campaign
without a human in the loop. A deterministic playbook does the flying; an LLM swarm watches and advises; a
deterministic verifier sits between every proposer and the one component allowed to POST.

Score is Net Economic Value (NEV) at tick 10080. This README includes an honest account of how the match went,
including the part where we ended up below the do-nothing baseline.

## Architecture

```
 server stream / free GET feeds
        |
   ingest.py  --->  store.py (SQLite WAL: packets, snapshots, series, journal, kv, llm spend)
        |
   world.py   (assemblies, cash, NEV, debris risk, prices, registry of ids we created)
        |
   +----+--------------------+--------------------+
   | mission.py              | agents.py          | salesdesk.py
   | deterministic playbook  | LLM swarm:         | auto-accept inbound
   | (state machine)         | 4 workers +        | contracts above our
   |                         | commander          | floor price
   +----+--------------------+--------------------+
        |   proposals: {id, source, actions[], rationale}
   verifier.py  (deterministic: allowlist, ids, spend caps, debris gate, launch gates, VM lint)
        |
   executor.py  (the ONLY caller of POST /v1/company/actions; dry-run unless armed)
        |
   action_receipt packets come back on the stream -> reconcile -> mission.on_result()
```

| File | Role |
|---|---|
| `swarm/daemon.py` | Main loop, one iteration per tick (2.5 s). Heartbeat line every 20 ticks. |
| `swarm/ingest.py` | HTTP cursor over the server ring buffer, keyed `(stream_epoch, seq)`; handles epoch resets, eviction gaps and `has_more` backfill. |
| `swarm/store.py` | SQLite store. The action journal is written before each POST. |
| `swarm/world.py` | World model built only from free data: stream pulses plus nine free GET feeds on fixed cadences (4 to 60 ticks). |
| `swarm/mission.py` | Playbook: upload -> blueprint -> lifter -> kit -> buy -> fuel -> launch -> arrive -> deploy -> bind -> verify -> replicate. Two modes (below). |
| `swarm/agents.py` | LLM swarm: `revenue`, `ops`, `services`, `intel` workers and a `commander` that merges and ranks by expected NEV gain per dollar at risk. JSON-schema constrained output, shared prompt prefix cached, hard budget of $25. |
| `swarm/digest.py` | Compact situation digest for the swarm, built from the local DB (no game fees). |
| `swarm/verifier.py` | Deterministic gatekeeper (details under Safety rails). |
| `swarm/executor.py` | Idempotent POST, one batch in flight, receipt reconciliation, 20-tick confirmation timeout. |
| `swarm/vmlint.py` | AST linter for the server's Python-subset VM; uploads that fail lint never leave the machine. |
| `swarm/salesdesk.py` | Accepts a P2P contract only if we are the paid counterparty and the terms match a product we list. |
| `swarm/status.py` | Read-only status report from the local DB (no network, no token). |
| `swarm/lock.py` | Exclusive file lock so only one process acts on the team token. |
| `flight_sw/ascent_v1.py`, `flight_sw/rtls_v1.py` | Ascent guidance and stage-1 return-to-launch-site programs (`def step(telem, mem)`). |
| `site_sw/pod_fdir_v2.py` | Site autonomy (`def step_site(telem, mem)`) bound to every pod and spent stage: thermal, battery, SEU and conjunction handling. |
| `tools/teststand.py` | One-shot paid qualification run (flight $2,000, autonomy $750). Never retries. Records a pass in the registry. |
| `tools/fetch_free.py` | Pulls free endpoints into `research/`. |
| `research/R1..R6_*.md` | Pre-flight research and an adversarial verdict memo. |

### Mission modes (`run/MODE`)

- `leo` (default): one launch per pod. The Starter Lifter carries a packed 12.9 t kit (compute cluster, solar power
  transmitter, 2 solar arrays, 2 radiators) to `leo_return`, deploys it there, binds site autonomy, checks revenue,
  then replicates. Replication waits for 20 ticks of observed wear at or below 0.12 % health per tick.
- `tug`: the lifter's upper stage becomes a tug. Tanker launches deliver 13.5 t of hydrolox each to the `leo_return`
  node inventory; after each tanker the tug asks for `launch_transit` to `meo_ring` (GEO only from tanker 5). A refused
  transit costs nothing and the refusal text tells us the server's propellant requirement.

### What the LLM swarm can and cannot do

The swarm may only originate six low-risk action kinds (`send_comms`, `publish_service_listing`, `cancel_listing`,
`repay_credit`, `accept_p2p_contract`, `cancel_queued_command`). Everything that spends money or moves hardware must
come from the playbook. The commander's `mission_advice` is stored, and `abort` blocks further replication.

## Safety rails

- Dry-run by default. Live needs both the `--live` flag and the file `signoffs/LIVE`.
- Allowlist of 24 action kinds, explicit denylist (scrap, repack, delete, draw credit, transfers, market orders, RFP
  bids and others). One exception: the mission may scrap its own registered spent stage off Earth.
- Every id in an action must already be known (stream, catalog or our registry); placeholder-looking strings are rejected.
- Spend caps: $50k per proposal unless `signoffs/BIG_SPEND` holds a higher number; $150k per tick; $1.6M before first
  revenue; all spending stops if NEV falls under 45 % of the start value; never more than cash on hand.
- Debris gate: deploy or transit only to nodes with collision risk at or below 6 %. `leo_return` is allowed only with
  the human signoff `signoffs/LEO_OK` and only while its debris field is at or below 4 t and risk at or below 40 %.
  A catalog snapshot older than 150 ticks fails the gate.
- Launch gates: `signoffs/LAUNCH_GO`, azimuth inside the pad corridor and within 0.6 degrees of the qualified azimuth,
  a passing flight test-stand run on record for this pad, weather `clear`, flight software bound, no weather override.
- Idempotency: key is `uav-<proposal id>-<sha256 of actions, 12 hex>`; the journal row is written before the POST, so a
  crash cannot resend under a different key. An unconfirmed buy or launch puts the mission on hold instead of retrying.
- Only free endpoints are polled; the one metered endpoint is rate-limited in code.
- The API token is loaded from `.env` and is never logged.

## Running

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
# .env in the repo root: SPACERACE_API_URL, SPACERACE_API_TOKEN (optional SSL_CERT_FILE)
# the anthropic SDK reads its key from the process environment; config.load_env() does not export it

.venv/bin/python -m swarm.daemon              # dry-run: ingest, plan, verify, journal - never POSTs
.venv/bin/python -m swarm.daemon --no-llm     # dry-run without the swarm
.venv/bin/python -m swarm.status --plan       # read-only status and the playbook, from the local DB
.venv/bin/python -m swarm.daemon --live       # live, only if signoffs/LIVE exists
```

`swarm/config.py` hard-codes our company id, home pad and start NEV; change them for another team.

### Signoff files (human approvals, all plain files)

| File | Meaning | Value during the match |
|---|---|---|
| `signoffs/LIVE` | Executor may POST | present |
| `signoffs/LAUNCH_GO` | Earth launches allowed | present |
| `signoffs/BIG_SPEND` | Max dollars per proposal | 260000 |
| `signoffs/MAX_PODS` | Max pods the playbook may build (default 1) | 40 |
| `signoffs/LEO_OK` | Permit deploying in `leo_return` under the debris limits above | present |
| `run/MODE` | `leo` or `tug` | `leo`, later `tug` |

### Kill switch and controls

- `touch run/STOP` - the daemon exits at the next loop iteration and refuses to start while the file exists.
- `touch run/PAUSED` - keep ingesting, stop proposing and posting.
- Delete `signoffs/LIVE` - back to dry-run without stopping.
- `touch run/RESUME` - clear a mission hold after a human has checked the state.

## Tests

```
.venv/bin/python -m pytest -q tests      # 25 passed in under 2 s, fully offline (fake API, temp dirs)
```

`tests/test_core.py` covers the linter, verifier gates, spend caps, executor dry/live/receipt/timeout paths, ingestor
dedup and epoch reset, and the sales desk. `tests/test_mission.py` runs whole campaigns against a simulated server:
MEO success, GEO fallback, holds, restart idempotency, LEO mode with and without signoff, the wear gate, and the
scrap exception. The tests read `research/v1_catalog.json`.

## What actually happened in the match

Written at tick 2703 of 10080, from `run/live.out`, `run/daemon.log` and the local DB. The match was still running, so
final numbers will differ.

| Tick | Event |
|---|---|
| 2389-2442 | Two dry-run sessions. First swarm round: four workers, zero proposals; the commander said to deploy only at `meo_ring` and treat all LEO as transit only. Paid test-stand runs had already cost $4,750 (NEV against the start value). |
| 2474 | Went live. NEV $4,154,521, cash $3,995,250. |
| 2482 | First launch: 173.9 x 239.3 km orbit, 12.9 t payload, booster recovered. Pod 1 earning by tick 2489. |
| 2485-2589 | Seven pods deployed at `leo_return`, about one every 15 to 30 ticks. Seven launches, seven orbits, seven booster recoveries. |
| 2594 | Cash $1,483,447, NEV $3,460,763, cumulative revenue $607,840. Revenue peaked near $9,400 per tick (ticks 2574-2594). |
| 2600-2656 | Debris in `leo_return` rose sharply and pod health fell from 1.0 to about 0.55 by tick 2689. Revenue slowed to between $4,100 and $5,000 per tick. NEV $2,990,286 at tick 2656; rank 54 of 66 on the leaderboard at tick 2654. |
| 2656-2690 | Switched to `tug` mode for pod 8: kit launch plus three tankers. The server quoted 33 to 47 t of LOX for the MEO transfer; we had 22.8 t after two tankers. Tank-to-tank transfer moved only 1.63 t and 0.83 t. NEV low point $2,221,015. |
| ~2690-2697 | Stream reset. Pod 8's tug and tankers vanished from telemetry, cash rose by about $1.5M and the next lifter builds repeated the exact prices already paid for pod 8 ($140,750, $145,286, $149,822). We read this as a server-side rollback to about tick 2656; the cause is unverified. The daemon was restarted with a resync step, marked pod 8 abandoned and started pod 9. |
| 2703 | NEV $2,842,191, cash $1,486,127, cumulative revenue $1,098,507 (compute $726,222, beamed power $372,284). Seven pods alive at health 0.53-0.54, seven spent stages at 0.47-0.51. |

### Honest assessment

- At tick 2703 we were about $1.3M below the NEV we started with. Doing nothing would have scored higher at that point.
- Our own research (`research/R3_revenue_model.md`, `R6_verdict.md`) and the swarm commander both said not to deploy in
  LEO. We overrode that with `signoffs/LEO_OK` because the one-launch pipeline was proven and paid back fast on paper.
  The verifier's LEO limits (4 t debris, 40 % risk) and the wear gate measured the shell before the debris arrived.
- Observed wear was 0.22 to 0.44 % health per tick (pod 1 and pod 7, deploy to tick 2689), two to four times the
  0.12 % limit the playbook uses.
- Net cash spent was about $3.6M (start cash plus revenue minus cash at tick 2703) for $1.1M of revenue so far.
- Our buying moved prices against us. Journal receipts show pad LOX going from $154/t (tick 2478) to $314/t (tick 2683)
  and each lifter rebuild costing $4,536 more than the last ($113,534 at tick 2505, $151,334 at tick 2682).
- `orbital_compute` saturation reached 2.07 with the clearing price at $264, so the compute half of each pod earned less
  than modelled.
- The LLM swarm cost $0.67 across 10 calls and originated no executed action. Every journal row came from the
  deterministic playbook. The second swarm round appears to have been lost to a daemon restart.
- The daemon was stopped and restarted five times during the live window for code changes. State, idempotency keys and
  the campaign position survived each restart through SQLite.
- Not verified here: the exact debris tonnage history (the DB keeps only the latest catalog snapshot), and whether pods
  survive to tick 10080.
