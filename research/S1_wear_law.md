# S1 - Pod wear law, debris decay, LEO/MEO/GEO life (Team UAV, co-38275)
Read-only sources, ticks 2690-2832: run/swarm.db (`packets` telemetry_pulse/event, `snapshots.catalog` t2683, 2723,
2763, 2803, `series`, `journal`, `kv.mission`); run/live.out; /tmp/spacerace.sqlite (HYP team, t528-922);
ground-segment/run/cache catalog*.json (t1418, 1880, 2091) and telemetry2/3.json (sister pod, full-precision health);
research/v1_catalog.json (t2436); SKILL.md lines 339, 360; v1_schema. Pulse health is rounded to 0.01, so rates
are regressions over the mean of 7 pods / 7 stages.

## 1. Wear law (fitted)
    dh/dt = -(w0 + k * D)      D = orbital_debris_t of the node, k = 2.2e-4 per tonne per tick

| Evidence | D (t) | observed loss/tick | k*D |
|---|---|---|---|
| Sister pod asm-38199, leo_equatorial, h 0.901307 (t1880) -> 0.612139 (t1910) | 44.5 -> 43.1 | 9.64e-3 | 9.64e-3 |
| Our 7 pods t2640-2650 (D = 13 t at t2643 is from the task brief, not a stored row) | ~13 | 2.81e-3 | 2.9e-3 |
| Our 7 pods t2675-2690 (catalog t2683 = 2.834 t) | 2.83 | 3.9e-4 (+-3e-4) | 6.2e-4 |
| Our 7 pods t2713-2805 (catalog 0.028 -> 0.0037 t) | ~0.01 | 0 steps in 92 ticks (<1.1e-4) | 2e-6 |

- Absolute, not proportional to health: sister pod lost 0.15 per 16 ticks at h=0.83 and again at h=0.53
  (R2 section 4); HYP pods lost more per tick late (h 0.2) than early (h 0.9) as debris rose.
- Not proportional to collision_risk_pct: at leo_return risk 33-44% (t2683-2805) a risk-scaled law (0.94%/tick at
  100%) predicts 3-4e-3/tick; observed 0 to 4e-4. Risk % = about 4 %/t * D + an occupancy term (leo_return: 24% at
  t2436 before we arrived, 33-37% now with D ~ 0; meo_ring 2.98% -> 5.45% across t2723-2763, when our 2 objects arrived).
- Same for pods and stages (difference 1-5e-4/tick), independent of duty (sister pod duty 0.78 -> 0.08, same
  rate), not stopped by evasion (all 9 of our conjunction events to t2805 read "0% damage").
- w0: catalog `processes.physics.base_wear_per_tick` = 5.5e-5. Pods quiet: kit_4 held 1.00 for 38 ticks, all 7
  pods held their value for 92 ticks -> w0 <= 1.1e-4. Stages still holding residual propellant (fault flag set,
  cryo_ullage warnings) lose 3.3-4.2e-4/tick; emptied tankers p9f1-p9f4 held 0.99 for 85 ticks (<1.2e-4).

Episode fit (mean of 7 pods, t2589-2713, single exponential, w0 = 5.5e-5): D0 = 64 t at t2589, e-folding 32.5
ticks, rms 0.0034. Model D: 46 t (t2600), 32 t (t2612), 12 t (t2643), 3.6 t (t2683; catalog 2.83). Integral of
D = 2,008 t*ticks -> 0.442 health lost per assembly (0.984 -> 0.536). Onset was 1-2 ticks: -0.013 and -0.019 per
pod at t2589 and t2590. Stages went 0.967 -> 0.490.

## 2. Debris decay (catalog snapshots; each rate reproduced on 2-5 intervals)
| Node | series (t) | rate /tick | e-folding |
|---|---|---|---|
| geo_ring | 4.330 (1418), 3.437 (1880), 3.093 (2091), 2.602 (2436), 2.300 (2683), 2.254, 2.210, 2.165 (2803) | 5.0e-4 | 2,000 ticks |
| meo_ring | 1.113, 0.701, 0.568, 0.402, 0.314, 0.302, 0.290, 0.278 | 1.0e-3 | 1,000 ticks |
| leo_freeflyer | 46.54 (2436), 10.53 (2683), 8.27 (2723), 6.50 (2763) | 6.0e-3 | 167 ticks |
| leo_return | 0.028 (2723), 0.0103 (2763), 0.0037 (2803); episode fit 32.5 | 2.5e-2 | 40 ticks |

Unexplained: leo_return 2.834 t (t2683) -> 0.028 t (t2723) needs 0.115/tick. It spans the server stream reset
(live.out 12:52:16-12:54:05; ticks ~2656-2690 exist in two timelines, pod 8 undone) and the CME start (t2714).
Pods felt about 1 t until t2713 (loss 2.9e-4/tick) and nothing afterwards.

One shattered hulk adds 9.5-13.9 t (17 HYP events, catalog recent_impacts). Cost to every co-located assembly =
k * 12 t * e-folding: leo_return 0.09-0.11 health; meo_ring 2.6; geo_ring 5.3 (i.e. fatal at MEO/GEO).

## 3. Spike history at leo_return
- Catalog: 10.4 t (t1418), 21.0 (t1880), 13.9 (t2091, collision +9.9 t that tick), 7.6 (t2189), 0.79 (t2436, strike
  +2.74 t at t2420), then our episode (64 t at t2589), 2.83 (t2683), 0.004 (t2803). With a 40-tick e-folding any
  reading >= 7 t means a shatter in the previous ~40 ticks: hot at 4 of 4 snapshots in t1418-2189.
- Since t2436 (370 ticks): one episode, D > 5 t for ~65 ticks (18% of the time), mean D 5.4 t, mean wear
  1.2e-3/tick. Its cause is unknown (stream carries only our events; no catalog kept); 64 t is ~5 hulks.
- HYP log: 16 Kessler collisions at leo_return in t713-810; all 16 of their assemblies that went uncontrolled
  (health <= 0.05 or bus > 395 K) shattered 10-45 ticks later, each "+9.5-13.9 t orbital debris, +3.7 t salvage".

## 4. Revenue vs health
- Linear in health. t2594-2713 log-log slope vs summed pod health: beam 0.95, compute 0.87 (price rises as our
  supply falls). Beam per health-unit stayed 336-349 $/tick while mean health fell 0.93 -> 0.54. Not health^2.
- Separate duty steps: (a) t2591-2592 revenue per health-unit fell x0.562 (beam 601 -> 338) and bus 307 -> 292 K on
  all pods. site_sw/pod_fdir_v2.py rule 4 caps duty at 0.55 on a leaking coolant loop; the sister pod under
  shrapnel shows loop_a_kpa 58, pinhole_rate 32. Inferred: our pulse has no loop pressure. (b) CME shock
  shk-38868 t2714-2750: FDIR sheds to duty 0.10, revenue x0.19 ($3.8k -> $0.73k/tick), pod wear 0.
- Rates: fresh LEO pod $1,712/tick per health-unit (t2589); 7 LEO pods now $3.2k/tick ($458 each, h 0.536 x duty
  0.55, t2786 prices); MEO pod 9 about $2.2k/tick (beam ~$1,115, compute ~$1,100) at h 1.0.
- NEV: nev-cash fits $232k*h per pod (1.10 x $210.9k) + about $73k*h per spent stage, intercept ~0 (t2600-2652).

## 5. Answers
**(1) Remaining life and revenue of the 7 LEO pods (h 0.53-0.54, tick 2805, 7,275 ticks left).**
- No further episode: wear <= 6e-5/tick, h at match end >= 0.10, never a wreck. Revenue $3.2k/tick now, $14-23M to
  the end at today's prices (compute supply rose 206 -> 294 PFLOP in 85 ticks, so prices will fall).
- One more episode like t2589 (-0.44): pods end near 0.09; the 7 old stages (0.45-0.49) reach 0.05 after ~38
  ticks, shatter (+91 t) and finish the pods. Revenue about zero afterwards.
- Hazard from one event in 370 ticks: about 1 per 350 ticks (very wide). Planning value: 350 productive ticks,
  about $1.1M (10-90% range $0.1M-$2.6M).

**(2) More LEO pods?** Default no; MEO is the better use of cash while the tug works.
- LEO pod: ~$0.50-0.56M (kit $210.9k, lifter $136-150k, propellant $136-180k), $1.55k/tick fresh at today's
  prices, payback ~320 ticks, then loses 0.44 health and 45% duty per episode. Break-even needs >= ~230 quiet
  ticks; observed interval ~350. Roughly a 1.4x return with a total-loss tail.
- MEO pod: $1.75M (pod 9 receipts t2697-2748, 5 launches), $2.2k/tick, payback ~800 ticks, wear 1.2e-4/tick.
- If LEO is used, gate on tonnes: catalog <= 10 ticks old (verifier allows 150), leo_return D <= 1.0 t
  (config has 4.0 = 9.4e-4/tick), risk <= 45%, no leo_return entry in recent_impacts for 40 ticks, pod wear over
  the last 20 ticks <= 3e-4/tick (config 1.2e-3), no active_shocks, tick <= 9,100.
- Urgent: swarm/verifier.py node_ok passes MEO only at collision_risk_pct <= 6.0. meo_ring is 7.45% at t2803
  (D 0.278 t, falling), so by code reading the next MEO deploy_kit / transfer is refused (none attempted since
  t2757) though wear there is 1.2e-4/tick. Gate MEO/GEO on D <= 1.0 t instead (risk cap ~25%).

**(3) Scrap before shatter?** Yes.
- SKILL.md:339: wreck at health <= 0.05; "dead hulks raise node debris & collision risk for everyone";
  scrap_assembly not while in transit; "wrecks yield only 0.35 * dry_mass metals". SKILL.md:360: NEV counts
  active assets at 1.10x, wrecks at 0.05x. Schema: scrap returns metals + structural_parts at the node;
  repair_assembly is "$0 cash when local structural_parts are present"; repack needs a "healthy idle" assembly.
  SKILL.md says nothing on collecting salvage.
- A wreck is worth ~$3-12k NEV; its shatter costs 0.09-0.11 health on each LEO neighbour (7 pods = ~$160k NEV
  plus 10% of revenue). Old stage at 0.47 = ~$34k NEV.
- Thresholds: stages keep STAGE_SCRAP_HEALTH 0.45 (Starter Lifter is at 0.45 now, the rest cross within ~120
  ticks). Episode rule: any pod losing >= 0.02 in 3 ticks -> scrap every stage with h <= 0.55 at once. Pods:
  scrap at h <= 0.10, or h <= 0.20 while wear >= 3e-3/tick.
- Gap: mission.py _housekeeping only scraps stages whose node_id is leo_return; tug p9f0 sits at meo_ring (0.98).
- First scrap (journal t2817): Starter Lifter at h 0.44 -> "+9.5t metals, +6.3t structural_parts" at leo_return.
  Pods did not heal in the next 13 ticks (FDIR sets auto_repair but no repair_kw), so repair_assembly on one pod
  is the open test; 7 pods back to 1.0 would be +$0.75M NEV and +87% revenue.

**(4) Wear at meo_ring / geo_ring** (w0 5.5e-5 + k*D, D decaying as in section 2, no local shatter).
- meo_ring: D 0.278 t -> 1.2e-4/tick now. Over 7,275 ticks: 0.40 base + 0.06 debris -> h ~0.54 at match end.
  Pod 9 measured: 1.00 at t2749 -> 0.99 at t2813, i.e. 0.005 in 64 ticks = 0.8e-4/tick. Tug p9f0 0.98 -> 0.97.
- geo_ring: D 2.165 t -> 5.3e-4/tick now. Reaches 0.05 after ~3,300 ticks (about tick 6,100), mean health ~0.5.
  MEO gives about 3.5x the health-ticks of GEO.

## 6. Unverified
- Peak D and cause of the t2589 episode (42 t and 13 t readings are from the brief; 64 t is a fit); the
  2.83 -> 0.028 t drop over t2683-2723 and whether a CME clears debris.
- Coolant-loop derate (inferred from the x0.562 step); whether repair restores it.
- Orbital repair with structural_parts (parts are now at leo_return), repack health threshold, whether
  `insured: true` (+8% premium, 45% RUD payout per schema) pays on debris loss.
- Whether w0 scales with duty; the occupancy coefficient of risk %; the episode hazard (one event); the stage
  NEV per health-unit (pods and stages decline together, so the split is collinear).
