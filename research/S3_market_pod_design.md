# S3 - Market forecast and MEO pod design (Team UAV, co-38275)
Basis: run/swarm.db read-only (packets, snapshots, series, kv), run/live.out, research/v1_*.json, /tmp/spacerace.sqlite.
No network, no POST, no .env. Reference tick for prices: 2798. Written at tick ~2810 (15:00 local is about tick 5,720).
Tags: [OBS] read from a row/line, [INF] my inference, UNVERIFIED = not confirmed by any row.
## 0. What changed while this was being written (all [OBS])
- The server rolled back: ticks 2686-2690 exist twice (telemetry seq 1181-1193 vs 1303-1309). Pod 8 and its tankers never
  happened in the surviving timeline; cash at tick 2686 is $1.909M, not $0.45M.
- Pod 9 reached meo_ring: receipt seq 1494 (tick 2746) "Lambert departure ... dv 4467 m/s, payload 12.9t, cruise prop 45.26t",
  live.out line 616 "TRANSIT OK (4 tankers)", deployed tick 2749, FDIR bound tick 2751. It took 5 launches and $1.75M.
- CME shock shk-38868 ran ticks 2714-2750 (catalog active_shocks, tick 2723). Our FDIR dropped to duty 0.10 and revenue fell 5x.
## 1. Market
Price law checked on every snapshot: P = base / (1 + 0.65 x Q/Qcap). Qcap fits exactly: compute 90 x (1 + 0.42 t/10080),
beam 115 x (1 + 0.40 t/10080) (macro tick 2798: 100.49 and 127.77).

| tick | compute PFLOP / sat / $ | beam MWh / sat / $ | source |
|---|---|---|---|
| 920 | 60.7 / 0.65 / 436 | 7.3 / 0.06 / 462 | /tmp/spacerace.sqlite market_snapshots kind=macro |
| 2189 | 59.6 / 0.61 / 445 | 6.8 / 0.05 / 464 | R3_revenue_model.md s2 |
| 2436 | 146.6 / 1.48 / 316 | 18.1 / 0.14 / 439 | research/v1_market_macro.json |
| 2690 | 207.2 / 2.07 / 264 | 29.6 / 0.23 / 417 | snapshots macro |
| 2714 (CME) | 188.0 / 1.88 / 279 | 9.7 / 0.08 / 457 | snapshots macro |
| 2846 (after the tables below were computed) | 348.5 / 3.46 / 191 | 54.7 / 0.43 / 376 | snapshots macro |
| 2762 | 262.3 / 2.61 / 230 | 36.0 / 0.28 / 406 | snapshots macro |
| 2798 | 293.7 / 2.92 / 214 | 52.7 / 0.41 / 379 | snapshots macro |

- Supply growth: compute +0.38 PFLOP/tick since 2189, +0.80/tick over the last 108 ticks. Beam +0.075 MWh/tick since 2189,
  +0.21/tick over the last 108 ticks, +0.46/tick over the last 36. Both prices fell about 7% in the last 36 ticks.
- History is boom and bust: compute was ~270 PFLOP at t1405 and 60 at t2189 (R3 s2) when LEO pods were destroyed.
  leo_equatorial now holds 107.8 t debris and sso_polar 74.6 t, both at 100% risk (catalog tick 2803).
- Cross-check: our own revenue deltas reproduce the macro price within 2% at ticks 2690, 2762, 2798 (see s2).

Forecast, compute $/PFLOP and beam $/MWh at ticks 3500 / 5000 / 7500 / 10080. Which scenario holds is UNVERIFIED.
Compute saturation grows about 5x faster than beam saturation (0.8%/tick vs 0.16%/tick).

| scenario | compute | beam | pod A $/tick at t5000 | twin-beam at t5000 |
|---|---|---|---|---|
| supply flat at t2798 level | 217 / 225 / 237 / 249 | 380 / 384 / 390 / 396 | 2,065 | 2,105 |
| trend for 500 ticks, then flat (my central case, a judgment) | 115 / 120 / 129 / 137 | 269 / 275 / 285 / 293 | 1,294 | 1,508 |
| half trend forever (+0.4, +0.10 per tick) | 134 / 77 / 48 / 36 | 298 / 210 / 146 / 116 | 922 | 1,151 |
| 108-tick trend forever (+0.8, +0.21) | 97 / 47 / 27 / 19 | 241 / 140 / 87 / 65 | 595 | 767 |
## 2. Revenue model, verified on our own pods
Per pod per tick = duty x health x (4.5 PFLOP x P_compute + E x P_beam), E = 420 kW x 8.64 h x coupling x sunlit / 1000.
- LEO: E = 1.485 MWh (0.62 x 0.66). Tick 2490, one pod at health 1.0: compute $1,394, beam $625 (telemetry_pulse deltas).
- MEO: E = 2.741 MWh (0.88 x 0.86). Ticks 2749-2750 the new pod added $1,176/tick beam at $430.6 = 2.73 MWh [OBS].
  At tick 2762: total compute $3,173 = $229.7 x 4.5 x (0.55 x 3.75 + 1.00), so the MEO pod runs exactly 4.5 PFLOP, power_ratio 1.0.
- No 0.82 beam-efficiency factor and no pass gating apply. The 7 LEO pods earn 0.55 x health (sum of health 3.75) since
  tick 2591: beam per unit health stepped 601.7 -> 334 in one tick. [INF] this is FDIR rule 4 (pod_fdir_v2.py line 87,
  both coolant loops under 45 kPa -> duty 0.55). Cause UNVERIFIED; T_bus is 314.7 K, under the 322 K trim.
- Now (tick 2798-2808): MEO pod A $962 + $1,037 = $2,000/tick. Seven LEO pods together $1,985 + $1,160 = $3,145/tick.
  Company total about $5.1k/tick (cash 578,005 -> 608,838 over ticks 2802-2808).
## 3. Thermal and power at MEO
Model: Q_rad = P_cap x louver x (T^4 - Tsink^4) / 9.19e9, Tsink = 196 K (catalog meo_ring ambient_temp_k).
- Pod A nominal: heat 255 kW, P_cap 426 kW -> 289.0 K. Observed 289.9 K at ticks 2749-2750 (before FDIR bind, during CME).
- Observed 319.0 K at every tick from 2751 to 2808 (FDIR bound, duty 1.0, health 1.0). That equals 62% of nominal P_cap.
  Cause UNVERIFIED (not seen in LEO, where 305 K at full duty matched 100%). I carry the 0.62 factor as "observed".
- In LEO, T_bus rose 292.6 -> 314.7 K at constant duty while health fell 0.94 -> 0.535: rejection scales with health [INF].
  So pod A reaches the FDIR trim (322 K, pod_fdir_v2.py line 95) at health 0.96, and then loses duty faster than health:
  duty 0.94 at health 0.9, 0.83 at 0.8, 0.72 at 0.7, 0.59 at 0.6. The compute derate itself starts only at 335 K.
- Power: pod A draws 199 kW against 2 x 120 x 0.86 = 206 kW; live power_ratio 1.0, battery 150/150 kWh [OBS].
  Whether the transmitter's 420 kW feeds the bus is UNVERIFIED, so every design below keeps at least one solar_array.
## 4. Transfer cost barely depends on pod mass
Receipt seq 1494 gives the upper stage dry mass: 45.26 t prop for dv 4467 m/s at Isp 455 s -> final mass 26.3 t = 13.4 t stage + 12.9 t kit [INF].
Tick 2728 receipts (seq 1415-1422): LOX need 39.35 t at tof 6 h, 35.23 at 8 h, 31.81 at 10 h or longer (dv about 4,220 m/s).
- Propellant for a kit of mass m at tof 10 h = (13.4 + m) x 1.576 t. One tonne of kit costs 1.58 t of propellant.
- A tanker lands 11.5 t LOX + 1.93 t LH2 at the node. Two tankers (22.7 t LOX) only close for m <= 6.2 t. No pod with a
  radiator is that light (transmitter + frame + radiator + array = 8.65 t). Every viable pod needs 3 tankers, so fill the kit to 13.5 t.
- Pod 9 needed a 4th tanker only for 0.29 t of LH2: tick 2737 (seq 1454-1461) at tof 10 h "insufficient lh2: need 5.40t,
  have 5.11t" while LOX was sufficient (need ~31.1 t, have 33.90 t). LH2 at the node lost 12% in 24 ticks, LOX 2%.
  Tanker cargo of 11.25 t LOX + 2.25 t LH2 would have left +0.56 t LH2 and +1.9 t LOX margin (pod A) after 3 tankers.
- Launch prices paid for pod 9 (seq 1321-1469): lifter $140.8k, 145.3k, 149.8k, 151.3k, 151.3k (plateau);
  propellant per launch $136k -> $182k as LOX went $223 -> $316/t. Launches cost $277k, 295k, 310k, 322k, 334k.
- LOX premium decays about 0.55%/tick (half-life 126 ticks, catalog mean_reversion_per_tick): the buy at tick 2584 cost
  $257/t and the next one, 118 ticks later with none between, $223/t [OBS]. [INF] a pod started 250 ticks after the last
  buy pays about $400k for LOX over four launches; one started now (multiplier ~1.87) about $560k.
## 5. Pod comparison at meo_ring (prices of tick 2798; cost = kit + 4 launches at pod-9 prices, $1.205M)
| pod (frame_orbital +) | mass t | kit $k | heat / P_cap kW | T_bus nominal / at 0.62 | health at 322 K | bus kW vs arrays | $/tick | all-in | cash payback |
|---|---|---|---|---|---|---|---|---|---|
| A: compute, transmitter, 2 array, 2 radiator | 12.90 | 210.9 | 255 / 426 | 289 / 319 (obs 319.0) | 0.96 | 199 / 206 | 2,000 (obs) | $1.42M (paid $1.75M) | 710 ticks (875) |
| B2: 2 transmitter, 1 array, 2 radiator | 13.45 | 192.9 | 143 / 438 | 280 / 285 | 0.52 | 31 / 103 | 2,075 | $1.40M | 675 |
| B1: 2 transmitter, 1 array, 1 radiator | 12.45 | 184.3 | 143 / 258 | 286 / 314 | 0.89 | 29.5 / 103 | 2,075 | $1.39M | 670 |
| beam-only: transmitter, array, radiator | 8.65 | 119.7 | 75 / 222 | 280 / 286 | 0.54 | 17.5 / 103 | 1,037 | $1.32M | 1,275 |
| compute-only: compute, 2 array, 2 radiator | 9.10 | 146.3 | 187 / 390 | 284 / 304 | 0.77 | 187 / 206 | 962 | $1.35M | 1,405 |
| 2 compute, 3 array, 3 radiator | 13.35 | 237.5 | 367 / 594 | 291 / 321 | 0.99 | 368.5 / 310 (84%) | 1,620-1,925 | $1.44M | 750-890 |
| A-swap: compute, transmitter, 1 array, 3 radiator | 13.05 | 205.2 | 251 / 606 | 282 / 295 | 0.66 | 200.5 / 103 | 2,000 or 1,530 | $1.41M | 705-920 |

- Single-sector small pods pay the same four launches for half the revenue: rejected. B2 vs A: +4% revenue at tick 2798 (+9% at tick 2846: $2,059 vs $1,889), $18k cheaper, sells into the sector at 0.41 saturation instead of 2.92, and holds duty 1.0
  down to health 0.5. Lifetime revenue to tick 10080 for a pod online at tick 2850 (wear 5.5e-5 to 1.5e-4 per tick,
  8% CME downtime): flat prices A $4.1-9.4M, B2 $6.0-11.3M; central case A $2.7-6.1M, B2 $4.4-8.3M;
  108-tick trend forever A $1.8-2.9M, B2 $2.7-4.0M. B2 is ahead in every scenario.
- B2 risks, all UNVERIFIED: two transmitters on one frame both selling; a 13.45 t kit (tankers fly 13.5 t payload, 7 of 7 receipts).
- NEV view (leaderboard row tick 2774, sums exactly): an active pod is carried at $185.6k x health and each spent
  upper stage at about $113k x health. A 4-launch pod costs $1.40M cash but only about $0.76M of NEV on arrival.
- GEO: +30% beam energy, one more tanker, 2.16 t debris vs 0.28 t at MEO (catalog 2803); not assessed further. meo_ring risk
  rose 0.87% (t2189) -> 4.56% (t2683) -> 7.45% (t2803). MEO pod health went 1.00 -> 0.99 by tick 2846 (97 ticks): too early for a wear rate.
## 6. Leaderboard (snapshots tick 2654, 2714, 2774; research/v1_leaderboard.json tick 2436)
- 1st Banjo Aeronautics $34.40M: +$18.4k/tick since 2436 (+$32.4k/tick over 2654-2714, +$10.0k/tick over 2714-2774). Out of reach.
- 2nd Ad Astra $4.72M: $3.77M -> $4.32M -> $4.72M, i.e. +$9.2k then +$6.6k/tick. Linear to tick 10080: $53M-$72M.
- 3rd plantastic $4.18M (flat); ranks 4-20 idle at $4,159,271. UAV: rank 59, $2.30M at tick 2774, $2.34M at tick 2783 (whoami), growing about $5.1-5.3k/tick with no spending.
- 3rd place needs more than $4.19M: reached near tick 3,150 if we spend nothing. A new pod delays that by 380-500 ticks.
- 2nd place needs our average NEV growth to beat Ad Astra's by $0.33k/tick: about $7-9.5k/tick, i.e. our current fleet
  plus 1-2 more MEO pods at today's prices. Both teams sell into the same prices, so this is pod count x health x duty.
## 7. Recommendations
1. Blueprint for the next pod: frame_orbital + [solar_power_transmitter, solar_power_transmitter, solar_array, radiator, radiator]
   (13.45 t, $192.85k at Wenchang). Build one while humans can still watch. Accept if, within 3 ticks of bind, beam revenue
   rises by at least $1,700/tick (two transmitters at $379 = $2,075) and T_bus < 300 K. Otherwise revert to pod A
   (frame_orbital + [compute_cluster, solar_power_transmitter, solar_array, solar_array, radiator, radiator]), which is proven at $2,000/tick.
2. Tanker cargo 11.25 t LOX + 2.25 t LH2 (was 11.57 + 1.93). Saves the 4th tanker, about $334k per pod (19%).
3. Stop rule. Start flight 0 only if all hold: tick <= 8,800; cash >= $1.5M; (10,030 - tick) x R_now >= $2.4M, where
   R_now = 5.48 x P_beam (twin beam) or 4.5 x P_compute + 2.74 x P_beam (pod A). No tanker launch after tick 9,700.
   At today's R_now of $2,000-2,075 the price test alone binds at tick 8,830; at $1,000 it binds at tick 7,630; at $500, tick 5,230.
4. Cash reaches $1.5M near tick 2,985 at $5.1k/tick; that wait also lets the LOX premium decay (about $160k per pod).
5. For the FDIR owner (outside this task): LEO pods sit at duty 0.55 with T_bus 314.7 K. If the clamp were lifted, my thermal
   model settles near duty 0.73 at 327 K, about +$1.0k/tick. And the 319 K MEO reading under FDIR needs an explanation.
## 8. Unverified, ranked by money at stake
1. Future supply path (decides whether a pod started after about tick 7,000 pays back). 2. Two transmitters on one frame
both earning. 3. Why T_bus is 319 K at MEO under FDIR but 289.9 K before bind.
4. MEO wear rate and whether rejection scales with health there. 5. CME frequency (one 36-tick event in 430 ticks of log).
6. Three-tanker closure with the new cargo mix (margins +0.4 to +0.6 t LH2, +1.2 to +1.9 t LOX; tug residual varies 0.4-1.8 t).
7. Lifter rebuild price staying at the $151.3k plateau. 8. Stage dry mass 13.4 t (one receipt, Isp 455 s assumed).
