# Team UAV - Space Race ground-segment daemon

An autonomous company harness for the Space Race simulation (company `co-38275`, home pad `earth_wenchang`).
One Python process ingests the company stream, keeps a local world model, and flies a launch-and-deploy campaign
without a human in the loop. A deterministic playbook does the flying; an LLM swarm watches and advises; a
deterministic verifier sits between every proposer and the one component allowed to POST.

Score is Net Economic Value (NEV) at tick 10080. This README includes an honest account of how the match went,
including the roughly 700 ticks we spent below the do-nothing baseline.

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
| `site_sw/pod_fdir_v2.py` | Default autonomy for new pods and spent stages. Handles thermal limits, battery, SEUs and conjunctions. |
| `swarm/duty.py`, `swarm/rollout.py`, `site_sw/pod_fdir_v3.py` | Single-pod trial and optional staged rollout for running on loop B while loop A is isolated. |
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
- The mission may scrap its own registered spent stages off Earth and individually approved zero-health pod wrecks.
  Other scrap requests are denied.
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
| `signoffs/MAX_PODS` | Revenue pod slots, including pending kits. Support flights and lost pods do not occupy slots. | 40 |
| `signoffs/DUTY_CANARY` | Assembly ID of the one earning pod approved for the loop B trial | Optional |
| `signoffs/DUTY_ROLLOUT` | Exact program ID approved for gradual expansion following a successful trial | Optional |
| `signoffs/RECOVERY` | First eligible supply mission number and expiry tick, separated by a space | Optional |
| `signoffs/WRECKS` | Individual pod assembly IDs approved for salvage, separated by whitespace | Optional |
| `signoffs/LEO_OK` | Permit deploying in `leo_return` under the debris limits above | present |
| `run/MODE` | `leo` or `tug` | `leo`, later `tug` |

### Kill switch and controls

- `touch run/STOP` - the daemon exits at the next loop iteration and refuses to start while the file exists.
- `touch run/PAUSED` - keep ingesting, stop proposing and posting.
- Delete `signoffs/LIVE` - back to dry-run without stopping.
- `touch run/RESUME` - clear a mission hold after a human has checked the state.

### Resupply and single-pod duty trial

Resupply starts between missions. The daemon confirms the fuel purchase before ordering spares.
It records each purchased commodity so a restart or partial fill does not cause a second purchase.
Mission IDs continue increasing independently of the number of active revenue pods.

Spare flights require a catalog reading no more than 40 ticks old and at most 10 tonnes of debris at
`leo_return`. If debris rises before launch, the daemon retains paid inventory and the current step.
Already launched vehicles continue through arrival. The verifier independently checks the launch limit.

Signed recovery allows at most three supply missions in its window, counting manual requests.
It requires at least $1.2M in cash, a recent parts or avionics shortage, no remaining stage to salvage
and at least three repairable earning pods below 80% health. The normal avionics schedule resumes
after the window expires. Repair attempts skip assemblies at or below 5% health.

Wreck salvage requires three consecutive zero-health, zero-power readings for an approved pod with
the expected ID and label. The daemon confirms each receipt before proceeding. For the first live
trial, list only one ID and inspect the result before adding further IDs.

The live daemon reads `run/DUTY_SAMPLE` for a one-time telemetry request per phase
(`before`, `check`, `after`, `followup`), at least 33 ticks apart. The `check` sample must show
the signed pod using loop B under v2. The daemon pins its ID and source hash in `duty_trial`,
waits for the upload receipt, then binds the new program to that pod only.
With stable pressure, temperature, health and power, the trial moves from 55% to 65% after
four stable readings and to 75% after 24. A loss of margin resets the ramp.
Duty goes to zero above 325 K. Removing `signoffs/DUTY_CANARY` requests restoration of the previous
program on all confirmed trial pods, one at a time during idle contacts. Check the journal for receipts.

After separate rollout approval, the daemon samples full telemetry at most once every 40 ticks.
It binds at most one extra pod per 160 ticks, up to `MAX_PODS`. Each candidate must be earning,
at least 95% healthy, below 300 K, and running at 55% on loop B. The verifier repeats the selection.
Two full samples about 40 ticks apart must each show at least one upgraded pod at 75% on stable loop B.
The newest must have reached stable
75% or recovered to full dual-loop operation. Existing trial pods must be below 310 K with no
reported faults or power loss beyond 2% throughout the observation window. Missing pulses, stale data, an unresolved bind, or any rollback blocks
further expansion. Remove `signoffs/DUTY_ROLLOUT` to pause additions and leave existing bindings in place.

## Tests

```
.venv/bin/python -m pytest -q tests      # offline with a fake API and temporary directories
```

`tests/test_core.py` covers the linter, verifier gates, spend caps, executor dry/live/receipt/timeout paths, ingestor
dedup and epoch reset, and the sales desk. `tests/test_mission.py` runs whole campaigns against a simulated server:
MEO success, GEO fallback, holds, restart idempotency, LEO mode with and without signoff, the wear gate, and the
scrap exception. The tests read `research/v1_catalog.json`.

## Reviewer

The in-repo reviewer programs (`swarm/reviewer.py`, `swarm/intel.py`) were removed to save LLM credit. Independent review
of the daemon's decisions is now done by a separate Astra agent outside this repo. The daemon itself is unchanged and
still plays without any reviewer in the loop.

## What actually happened in the match

Written at tick 3940 of 10080, from the local DB (telemetry pulses, event packets, the action journal, the
`nev`/`cash`/`rev` series), `run/live.out` and `run/review/pack_t3692.json`. The match was still running, so final
numbers will differ. The DB keeps only the latest catalog snapshot, so there is no debris history: debris tonnages for
past ticks below are inferred from measured health loss using the wear law in `research/S1_wear_law.md`
(loss per tick about 5.5e-5 + 2.2e-4 x debris tonnes) and are marked as such.

### State at tick 3940

| Item | Value |
|---|---|
| NEV | $5,303,381 (start value $4,159,271, so +$1.14M; peak $5,686,103 at tick 3883; low $2,141,104 at tick 2747) |
| Cash | $380,586, no debt |
| Cumulative revenue | $11,589,161 (at tick 3936: compute $6,863,605, beamed power $4,696,395) |
| Revenue rate | about $9,700 per tick over the last 20 ticks, $10,600 per tick over the last 200 |
| Pods | 23 earning, all at `leo_return`, health 0.90 to 0.92 (tick 3936). 24 pod kits deployed in total; one was lost at `meo_ring`. Pod 8 never deployed (rolled back by the server) |
| Other hardware | 1 repair tender, 6 spent stages (health 0.78 to 0.98), and pod kit 30 in orbit but not yet deployed |
| `leo_return` | 6.94 t debris, 89.8 % collision risk (catalog at tick 3923); the debris gate is refusing the pod 30 deploy |
| Leaderboard | rank 6 of 78 (snapshot at tick 3914) |
| Mode and caps | `run/MODE` = `leo`, `signoffs/MAX_PODS` = 40, `signoffs/BIG_SPEND` = 400000 |

### Timeline

| Tick | Event |
|---|---|
| 2389-2442 | Two dry-run sessions. First swarm round: four workers, zero proposals; the commander said to deploy only at `meo_ring` and treat all LEO as transit only. Paid test-stand runs had already cost $4,750 (NEV against the start value). |
| 2474 | Went live. NEV $4,154,521, cash $3,995,250. |
| 2482 | First launch: 173.9 x 239.3 km orbit, 12.9 t payload, booster recovered. Pod 1 earning by tick 2489. |
| 2485-2589 | Seven pods deployed at `leo_return`, about one every 15 to 30 ticks. Seven launches, seven orbits, seven booster recoveries. Revenue reached $9,727 per tick at tick 2592. |
| 2590-2690 | First debris spike at `leo_return`. Pod 1 health went 0.96 (tick 2590) to 0.76 (2610) to 0.54 (2690); peak loss about 1 % per tick. Revenue fell to about $4,100 per tick. NEV $2,991,494 at tick 2651. `research/S1_wear_law.md` fits the peak at 64 t; the cause is unknown. |
| 2656-2690 | Switched to `tug` mode for pod 8: kit launch plus three tankers. The server quoted 33 to 47 t of LOX for the MEO transfer; we had 22.8 t after two tankers. Tank-to-tank transfer moved only 1.63 t and 0.83 t. |
| ~2690-2697 | Server rollback. The stream reset, pod 8's tug and tankers vanished from telemetry, cash rose by about $1.5M and the next lifter builds repeated the exact prices already paid for pod 8 ($140,750, $145,286, $149,822). We read this as a rollback to about tick 2656; the cause is unverified. The daemon was restarted with a resync step, marked pod 8 abandoned and started pod 9. |
| 2701-2749 | Pod 9 by the tug route: one kit launch and four tanker launches (ticks 2712, 2723, 2732, 2741), arrival at `meo_ring` at tick 2747, earning from about tick 2749. Cost about $1.75M (S1 note, receipts for ticks 2697-2748). Cash fell to $285,988 and NEV to its match low of $2,141,104 at tick 2747. |
| 2749-2940 | Eight pods: seven in LEO stuck at health 0.53 and one in MEO at 0.99 to 1.0. Revenue $4,200 to $5,500 per tick. Six spent stages at `leo_return` were scrapped (ticks 2819-2947, 6.3 t of structural_parts each). The first repair attempts failed 7 times because no robotic capability was co-located. |
| 2941-2986 | Back to `leo` mode with a repair tender. Tender (8.3 t kit, $89,300) launched at tick 2946 and deployed at 2948. A supply flight carrying 2 t of avionics arrived at tick 2982. First successful repairs at ticks 2985-2986 (+24 % each); mean pod health went from 0.59 (tick 2946) to 0.93 (tick 3005) and revenue to $9,567 per tick. |
| 2935-3087 | The MEO pod was lost to debris. Its health was 0.99 at tick 2922, then fell about 0.6 % per tick (0.72 at 2980, 0.33 at 3040, 0.06 at 3082), which the wear law reads as roughly 26 t of debris at `meo_ring` (inferred). Thermal runaway at tick 3084 (395.3 K), then it shattered at tick 3087 and added 9.2 t of debris. The tender could not reach it. `meo_ring` showed 49 t and 100 % risk at tick 3923. |
| 3025-3439 | Replication in LEO: pods 12 to 21 deployed, one launch each, so 17 pods by tick 3457. Fleet-wide repairs at ticks 3279-3326 (+11 to 12 % each) after a small dip. Revenue $10,000 to $12,500 per tick. NEV passed the start value near tick 3200 ($4,263,144) and reached $5,191,374 at tick 3427. |
| 3430-3645 | Second debris spike at `leo_return`. Pod 17 health went 0.97 (tick 3430) to 0.65 (3540) to 0.32 (3640). Loss was about 0.3 % per tick in ticks 3440-3540 (about 13 t, inferred) and 0.55 % per tick in ticks 3580-3600 (about 21 to 25 t, inferred). Mean pod health reached 0.54 at tick 3594, the weakest pod 0.29 at tick 3634. Revenue fell to $4,342 per tick and NEV to $3,202,202 at tick 3611. |
| 3546-3653 | How it was survived. Repairs need structural_parts and avionics in the node inventory, and both ran out: 123 repair attempts had failed by tick 3692, nearly all for missing parts or avionics. The playbook took parts out of our own spent stages: 17 stages scrapped in ticks 3546-3652, 3.2 to 6.7 t of structural_parts each from the worn ones and 12.9 and 13.8 t from two at near-full health. Two spares flights (6 t avionics + 7.5 t structural_parts each, about $214,000 of cargo per flight) reached orbit at ticks 3611 and 3641. By tick 3653 mean pod health was 0.976 and all 17 pods were alive. Stages in orbit went from 17 to 2. |
| 3653-3722 | Recovery. Revenue back to $12,762 per tick at tick 3673; cash rebuilt from $774,125 to $1,618,038 (tick 3723). Replication waited for the debris to decay (7.2 t at tick 3692). |
| 3723-3922 | Replication resumed: pods 24 to 27 deployed at ticks 3730-3777, pods 28 and 29 at ticks 3890 and 3912, pod 30 launched at tick 3922. Two smaller debris episodes (pod health 0.97 to 0.89 around ticks 3790-3812 and 0.97 to 0.90 around 3825-3860) were repaired the same way: three more stages scrapped (ticks 3813, 3819, 3877) and about 25 repairs. NEV peaked at $5,686,103 at tick 3883. |
| 3885-3940 | Another episode in progress. Pod health fell from 0.99 to 0.90 in 50 ticks (about 8 t inferred; the catalog read 6.94 t at tick 3923). The verifier rejected the pod 30 deploy at tick 3925 on the debris gate; the kit is waiting in orbit. |

Journal totals to tick 3925: 481 proposals (330 confirmed, 148 failed, 2 rejected, 1 unconfirmed); 37 Earth launches,
all reached orbit; 25 kit deploys (24 pods and the tender); 49 confirmed repairs and 126 failed ones; 27 stages scrapped. Receipts show
$10.83M paid for builds and $5.83M for propellant and spares. That is about $1.45M more than the cash balance implies
(start cash + revenue - cash on hand = $15.2M), which matches the pod 8 spending the rollback gave back.

### What went wrong

- We spent about 700 ticks (roughly 2480 to 3200) below the NEV we started with, $2.0M below at the worst point (tick
  2747). Our own research (`research/R3_revenue_model.md`, `R6_verdict.md`) and the swarm commander both said not to
  deploy in LEO; we overrode that with `signoffs/LEO_OK`. The seven first pods lost 45 % of their health within 100
  ticks of the seventh deploy.
- The MEO detour lost money. Pod 8's tug campaign was erased by the rollback, and pod 9 cost about $1.75M for five
  launches, earned for about 335 ticks (at most about $0.74M at the S1 estimate of $2.2k per tick, less as health fell;
  inferred) and was then destroyed. Nothing in the playbook could repair or move it.
- Repair capability came late. The first pods ran at health 0.53 for about 300 ticks (2690 to 2985) because there was
  no tender in orbit, and the first repair attempts failed for that reason.
- The second spike caught the node without spares. 126 repair proposals failed over the match. Recovery took about
  100 ticks (3546 to 3653) and consumed 17 stages that NEV had been valuing at up to about $158k x health each.
  Revenue for ticks 3500-3653 averaged about $6,800 per tick against about $10,000 before.
- The site is still exposed. `leo_return` has had six debris episodes in 1,450 ticks, two of them large, the debris
  gate has been open and shut repeatedly, and the stage stock that paid for the last repairs is now only 6. The daemon
  will run unattended from about tick 5700.
- Revenue per pod is falling. 17 pods earned $12,762 per tick at tick 3673; 23 pods earn about $9,700 now. The compute
  clearing price is $111.5 at saturation 7.0 and beamed energy $218.9 at saturation 1.84 (tick 3926), against $264
  and 2.07 for compute at tick 2703. Each new pod pays back more slowly than the last.
- Our buying moves pad prices. LOX went from $154/t (tick 2478) to $316/t (tick 2739) during back-to-back launches
  and sits at $200 to $255/t in the current campaign; each lifter now costs $151,334 against $113,534 at tick 2505.
- The LLM swarm cost $4.64 over 28 calls (including one reviewer call) and originated no executed action. Its one
  journalled proposal, a `deploy_kit`, was rejected by the verifier because only the playbook may propose that kind.
- The daemon was started 17 times in the live window (16 stops via `run/STOP`) for code changes while flying. State,
  idempotency keys and the campaign position survived each restart through SQLite, but the playbook that survived the
  second spike was written during the match, not before it.
- Not verified here: the cause of any debris episode (the stream carries only our own events), the debris tonnage
  history, the rollback's cause, and whether the pods survive to tick 10080.
