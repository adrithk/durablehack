# S2 - Cheapest way to move a pod leo_return -> meo_ring / geo_ring (Team UAV, co-38275)

Written at tick ~2765 from run/swarm.db (read-only), research/live_docs/SKILL.md, the catalog/macro snapshots.
No network calls, nothing posted. "UNVERIFIED" = inference, not a server receipt.

## 0. Bottom line
- First MEO pod is up: receipt t2746 `Lambert departure asm-38855: leo_return -> meo_ring (dv 4467 m/s, payload 12.9t, cruise prop 45.26t, ETA T2747)` (tof 8 h). It earns ~$5,000/tick (section 6).
- need() is a closed formula, **independent of departure tick**; only tof, destination and mass matter.
- Cheapest tof for MEO is **>= 10 h** (41.1 t total); 8 h costs 45.3 t, <= 4 h costs 55.9 t.
- Pod 9 took 5 launches ($1.75M). The same hardware needs 4 with the LH2-rich cargo split, 3 if old-stage residuals / a fresh booster core are used.
- Pacing LOX buys is not worth it (half-life 126 ticks); the lever is fewer launches per pod.

## 1. Data used
journal rows (status failed/confirmed, step keeper/transit) joined to telemetry_pulse `fuel_t` of the same assembly at the receipt tick:
- Stage alone (pod already deployed), 7 ticks 2490-2593: `need 19.70-19.93 t` (MEO tof 3.0), `17.59-17.82 t` (GEO tof 5.3), with fuel 5.95-6.22 t; t2593 fuel 1.79 t -> need 23.54 / 21.43.
- Stage + 12.9 t kit: t2665, t2672 (tof 2.2-6.0), t2682 (tof 3-16), t2707, t2716, t2727, t2736, t2746 (pod 9).
- Note: seq <= 1193 ticks 2655-2690 (pod 8, four launches) belong to a timeline the server rolled back ("stream reset": pulses seq 1250+ replay ticks 2655-2699 with 14 assemblies and cash $1.78M -> $1.96M). The physics numbers are still valid; pod 9 reproduced them.

## 2. need(tof, destination, mass) model
Reported `need` = lox still missing from the leo_return **node inventory** after crediting what is in the stage tanks.
Total lox L = need + 0.857 x fuel_t. Fit:
- Stage alone: L = 25.02-25.07 t (MEO, 7 different ticks), 22.91-22.96 t (GEO). Spread 0.05 t over 103 ticks -> **no phase dependence** (a true Lambert would swing by km/s; LEO phase moves 0.6 rev/tick).
- With kit: L = 47.82-47.90 t (MEO tof 3, ticks 2665/2672/2682), 43.87 t (GEO 5.3).
- Ratio kit/no-kit = 1.913 for both destinations -> P = (M + payload) x (exp(dv/ve) - 1), **M = 14.1-14.2 t** effective stage dry mass (not 9.99 or 12.5), Isp 463.8 s (ve 4548 m/s), lox share 0.857.
- dv at short tof equals a Hohmann with the **full 3D plane change at apogee including RAAN** (planes 52.6 deg apart for MEO, 51.7 deg for GEO): computed 5092 / 4828 m/s, fitted 5098 / 4832 m/s.
- The departure receipt confirms the fit: predicted 4467 m/s for tof 8, server printed 4467 m/s.

| MEO tof (h) | <= 4.0 | 5 | 6 | 7 | 8 | >= 10 (10, 12, 16 identical) |
|---|---|---|---|---|---|---|
| dv (m/s) | 5098 | 4923 | 4761 | 4608 | 4467 | **4208** |
| total prop, stage + 12.9 t kit (t) | 55.9 | 52.7 | 50.0 | 47.4 | 45.1-45.3 | **41.1** |
| lox / lh2 (t) | 47.9 / 8.0 | 45.2 / 7.5 | 42.8 / 7.1 | 40.6 / 6.8 | 38.7 / 6.5 | **35.3 / 5.9** |

- tof 9 not sampled (interpolates to ~43 t). Floor behaves like plane angle x 0.60; the formula itself is UNVERIFIED.
- GEO: only tof 5.3 sampled (cap value, 51.2 t with kit, t2665 and t2707). GEO floor at long tof is UNVERIFIED: 37.9 t if the same 0.825 dv ratio applies, 42.3 t if the angle x 0.6 rule applies.
- `transfer_mode` was never sent (all actions omit it); hohmann / lambert / fast_burn / low_energy are untested.
- lh2: t2736 `insufficient lh2: need 5.40t, have 5.11t` at tof 10 (total 5.88 = 0.143 x 41.14, ~0.48 t onboard); t2746 `need 6.64t, have 6.56t` at tof 6.
- Tank propellant is used first: need fell 46.92 -> 45.61 after 1.63 t was pumped into the tug (t2672 vs t2682); the tug arrived at MEO with fuel_t 0.0. No need to pump node inventory into the tug.
- Node inventory decay at leo_return (from `have` values): lox ~0.17 %/tick, **lh2 ~0.9 %/tick** (5.79 t delivered -> 5.11 t at t2736; 4x the catalog 0.0022).

## 3. Tankers per pod (stage tug, tof >= 10)
From the node: lox 35.3 - ~1.1 onboard = 34.2 t, lh2 5.9 - ~0.2 = 5.7 t, plus decay -> ship ~34.9 t lox + ~6.3 t lh2 = 41.2 t.
- 3 tankers x 13.5 t = 40.5 t plus ~0.7-1.4 t residual pumped from each tanker -> **3 tankers are enough only with more LH2**.
- Pod 9 flew 11.57 lox / 1.93 lh2 per tanker: after 3 tankers lox was fine (have 33.90 vs need 31.81) but lh2 was 0.29 t short, which cost a 4th tanker (~$335k).
- swarm/mission.py:32 now reads `TANKER_CARGO = {"lox": 11.3, "lh2": 2.2}` (lh2 6.6 t -> ~5.8 t after decay vs 5.4 needed; lox 33.9 -> ~33.1 vs 31.8). The running daemon still used 11.57/1.93 at t2740; margins are thin (0.4 t lh2, 1.3 t lox).
- Safer: load LH2 last. T1 13.5 lox; T2 13.5 lox; T3 6.6 lox + 6.9 lh2 (margins ~1.1 t lox, ~1.2 t lh2).
- swarm/mission.py:28 `TOF["meo_ring"] = [6.0, 8.0, 10.0, ...]`: the batch fires the first tof that passes, so pod 9 left at tof 8 (45.3 t) instead of 10 (41.1 t). Order should be [10, 12, 16, 8, 7, 6]. tof 10 h arrives 1-2 ticks later; no revenue impact.
- Free propellant already in orbit: 7 old spent stages at leo_return hold 13.4 t (t2755: 2.02, 2.08, 2.41, 2.44, 2.66, 0.22, 1.58), decaying ~0.5 %/tick. `refuel_assembly ... from_assembly_id` works stage-to-stage (4 receipts "transferred 0.70-1.63t"). mission.py:440 only pumps from the newest tanker. LH2 share of old residuals is unknown.
- Estimated leftover in leo_return inventory after pod 9 left: ~11 t lox, ~0.6 t lh2 (44.8 t lox on hand minus ~33.8 drawn). UNVERIFIED; the first pod-10 refusal prints `have`.
- With both, pod 10 needs ~13 t lox + ~6.5 t lh2 from Earth -> **2 tankers** (T1 13.5 lox; T2 6.5-7 lh2 + rest lox).

## 4. Ascent residual dropped from 6.3 t to 1.3 t at the 7th flight
flight_playback rows: flights 1-6 (t2482-2574) liftoff g 1.17-1.185, MECO T+163.5 s, residual 6.19-6.46 t. Flights 7-16 (t2586-2741): liftoff g 1.03-1.05 (ratio 0.88 = 8/9 engines), MECO T+186 s, dv 10,460-10,660 m/s, residual 0.4-1.9 t. Same program ids, same throttle 1.0, same mass.
- SKILL.md line 198: booster reuse discount is "modulated by core wear". Rebuild price rose $113,534 + $4,536 per reuse and is now flat at $151,334. The sister log (/tmp/spacerace.sqlite) shows the same step at their 7th flight (6.1-6.5 t -> 1.6-1.9 t).
- Cause is UNVERIFIED (inference: worn core). If so, expending the worn core once (no booster_landing program on one flight) forces a new core: ~$189k (199,089 x 0.95) then six rebuilds at $113.5k-$136k = $938k per 7 flights vs $1,059k now, and ~4.5 t more residual per flight.
- With 6.3 t on the tug and 13.5 + ~5.8 t per tanker: 6.3 + 2 x 19.3 = 44.9 t >= 41.1 t -> **2 tankers per pod** (LH2 must still be covered by cargo).

## 5. Lighter self-propelled pod
Catalog snapshot (tick 2683): frame_orbital 3.0 t, prop cap 18 t; thruster 1.4 t, 450 s, 480 kN, +14 t, $21k import; uav_pod_a = frame_orbital + compute_cluster 2.4 + solar_power_transmitter 3.8 + 2 solar_array 0.85 + 2 radiator 1.0 = 12.9 t.
- Adding a thruster gives 14.3 t, over the 13.5 t lifter cargo cap. Dropping one solar_array gives 13.45 t.
- Propellant at tof >= 10, Isp 450: 13.45 x (exp(4208/4413) - 1) = **21.5 t** (18.4 lox / 3.1 lh2) vs 41.1 t with the stage. Tanks 32 t.
- Launches: kit + 2 tankers = 3 (vs 4); with a healthy core (section 4) kit + 1 tanker = 2.
- Cost of the swap: -120 kW of 660 kW generation = -18 % beam revenue = about -$385/tick at today's price, i.e. the saved launch (~$350k) is given back after ~900 ticks. Dropping a radiator instead overheats the compute cluster (rejection 246 kW vs 255 kW heat).
- UNVERIFIED: that a deployed pod with a `thruster` module can `launch_transit` itself, and its effective dry mass (the stage came out 4 t heavier than its nominal dry mass). A refused launch_transit is free and prints the need.
- A separate frame_orbital + thruster tug (4.4 t) carrying the kit needs 27.6 t, but costs its own launch: no saving over the stage tug.

## 6. Propellant AMM at earth_wenchang
Catalog economy.market: `mean_reversion_per_tick 0.0055`, `max_price_multiplier 2.6`, bid_ask_spread 0.14. Model:
- mid = base x (1 + excess); excess x 0.9945 each tick; a buy of q multiplies mid by exp(0.00026 q); price paid = mid x 1.07 x (exp(kq) - 1)/(kq); base lox = 140.4 x 0.97 = $136.2.
- Reproduces all 12 lox, 12 lch4 and 12 lh2 buy receipts (t2480-t2739) to within $0.1/t. So impact **does decay**, 0.55 %/tick of the excess, half-life 126 ticks.
- Impact is per spaceport: catalog t2683 earth_wenchang lox 277.9 vs earth 140.4, kourou 160.1, reykjavik 114.1.
- Each launch buys 414.5-426 t lox = +11.7 % on mid. Multiplier after the t2739 buy: 2.29. At one launch per ~9 ticks it reaches the 2.6 cap in two more launches: ~$380-390/t, ~$160k of lox per launch (base would be $64k). Cap applying to this state is UNVERIFIED.
- Steady state by cadence: 40 ticks/launch -> ~$293/t; 60 -> ~$220/t; 100 -> ~$183/t. Below ~21 ticks/launch it always runs to the cap.
- Waiting costs more than it saves: 31 ticks of delay saves ~$36k of lox, a MEO pod earns ~$5,000/tick.
- Other pads: earth_surface_transfer is $0.08/t-km and 2-10 ticks (SKILL.md line 216); >= 1,000 km means >= $80/t plus delay. A second pad is $650k and 12 ticks (line 214). Neither pays for lox alone. lh2 ($658/t, multiplier 1.03) and lch4 ($399/t, 1.18) are minor.
- Lifter rebuild is capped at $151,334 (two consecutive builds t2728, t2737).

## 7. Cost per MEO pod and payback
Prices now: kit $210.9k; lifter $151.3k; lox 414.5-426 t at ~$343-390/t = $145-165k; lch4 $36k; lh2 $12k -> **~$350k per launch** (range $340-365k).
MEO pod revenue, pulses t2751-2757: beam +$2,106/tick (4.9 MWh x $430.6), compute +$2,900/tick -> **~$5,000/tick** for uav_kit_9. The 7 LEO pods together make ~$700/tick (health 0.54).
Macro t2750: beamed_energy $430.59/MWh (saturation 0.18), orbital_compute $237.92 (saturation 2.47).

| Architecture | Launches | Cost | Payback at $5,000/tick |
|---|---|---|---|
| Pod 9 as flown (journal: kit 210.9 + lifters 738.5 + propellant 800.2) | 5 | $1.75M | 350 ticks |
| Stage tug, tof >= 10, LH2-rich cargo | 4 | ~$1.61M | ~320 ticks |
| Same + old-stage residuals / leftover inventory (next pod only) | 3 | ~$1.26M | ~250 ticks |
| Same + healthy booster core (UNVERIFIED) | 3 | ~$1.22M | ~245 ticks |
| Self-propelled 13.45 t pod (UNVERIFIED), $4,600/tick | 3 | ~$1.27M | ~275 ticks |

- 7,300 ticks remain. Each extra pod lowers prices: compute P = 620/(1 + 0.65 Q/100.3) with Q 247.8 now, about -3 % per added pod (12.2 PFLOP); beam about -2.2 % per pod. Ten more pods still leave roughly $3.5k/tick each.
- Cash at t2757 is $332k; income ~$5.7k/tick. Catalog: max_credit_line $1.0M at 0.015 %/tick ($150/tick per $1M). How credit is drawn is UNVERIFIED.

## 8. Not verified
- GEO need at tof > 5.3 h; any `transfer_mode` value; tof 9 h; the exact tof clamp rule (absolute hours vs multiples of the Hohmann time).
- Cause of the thrust drop; whether a new core restores 6.3 t residual; price of a lifter with no matched core.
- Self-transit of a thruster pod; picking up a kit with a different assembly; `repack_assembly` on the 0.54-health LEO pods.
- LH2 content of old-stage residuals; current leo_return inventory; that the 2.6 cap binds the pad price.
