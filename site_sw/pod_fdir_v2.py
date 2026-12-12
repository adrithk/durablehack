def _num(telem, key, default):
    val = telem.get(key, default)
    if val == None:
        return default
    return val


def step_site(telem, mem):
    # Orbital power-satellite FDIR. Priority: stay alive, then beam at full duty.
    t_bus = _num(telem, "bus_temp_k", 290.0)
    flux = _num(telem, "solar_flux", 1.0)
    seu = _num(telem, "edac_seu_count", 0)
    health = _num(telem, "health", 1.0)
    cap = _num(telem, "battery_cap_kwh", 0.0)
    kwh = _num(telem, "battery_kwh", 0.0)
    batt = 1.0
    if cap > 1.0:
        batt = clamp(kwh / cap, 0.0, 1.0)

    mem["ticks"] = mem.get("ticks", 0) + 1
    if t_bus > mem.get("peak_k", 0.0):
        mem["peak_k"] = t_bus
    if t_bus < mem.get("min_k", 999.0):
        mem["min_k"] = t_bus

    # Use only coolant loops that still hold pressure (isolates a leaking loop).
    # A loop that has fallen 25 kPa below its twin is leaking: isolate it now (stand high_heat run:
    # the coolant_loop anomaly clears and the leak stops as soon as the bad loop is switched out).
    pa = _num(telem, "loop_a_kpa", 240.0)
    pb = _num(telem, "loop_b_kpa", 240.0)
    a_ok = pa > 45.0 and pa > pb - 25.0
    b_ok = pb > 45.0 and pb > pa - 25.0
    degraded = not (a_ok and b_ok)
    loop = "dual"
    if a_ok and not b_ok:
        loop = "loop_a"
    elif b_ok and not a_ok:
        loop = "loop_b"

    # Test stand (kessler_debris + orbital_conjunction, seed 42, run/teststand_autonomy_*_v1.json):
    # waiting for in_conjunction never fired and the craft took a debris strike every 5 ticks
    # (-14% health each, "set evade_conjunction=True"). Evade whenever the node reports any risk.
    # v2 (MEO/GEO): threshold 1.0 -> 0.05 because meo_ring sits at 0.87% and would never evade.
    risk = _num(telem, "collision_risk_pct", 0.0)
    conj = bool(telem.get("in_conjunction", False)) or risk > 0.05
    cmd = {
        "enabled": True,
        "duty_cycle": 1.0,
        "heater_kw": 0.0,
        "cryocooler_kw": 0.0,
        "coolant_loop": loop,
        "edac_scrub": seu > 0,
        "evade_conjunction": conj,
        "auto_repair": health < 0.96 and _num(telem, "repair_parts_needed_t", 0.0) > 0.0 and batt > 0.35,
    }
    if conj:
        mem["evades"] = mem.get("evades", 0) + 1

    # 1. Radiation latch-up: power-cycle avionics, no load this tick.
    if telem.get("sel_latched", False):
        mem["sel_clears"] = mem.get("sel_clears", 0) + 1
        cmd["avionics_power_cycle"] = True
        cmd["edac_scrub"] = True
        cmd["duty_cycle"] = 0.0
        if t_bus < 250.0:
            cmd["coolant_loop"] = "stowed"
            cmd["heater_kw"] = clamp((254.0 - t_bus) * 2.5, 3.0, 30.0)
        return cmd

    # 2. Solar flare / CME about to hit: shed load and scrub memory.
    cme = telem.get("cme_eta_ticks")
    if bool(telem.get("flare_active", False)) or (cme != None and cme >= 0.0 and cme <= 2.0):
        cmd["duty_cycle"] = 0.10
        cmd["edac_scrub"] = True

    # 3. Eclipse or low battery: nothing to beam, keep the bus alive.
    eclipse = flux < 0.08
    if eclipse:
        cmd["duty_cycle"] = 0.0
    elif batt < 0.20:
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.05)
    elif batt < 0.40:
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.50)

    # 4. Damaged radiator loop: run derated so one loop can carry the heat.
    if degraded:
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.0 if t_bus > 325.0 else 0.55)

    # 5. Thermal envelope: battery derates below 238 K, damage above 395 K.
    if t_bus < 252.0:
        cmd["coolant_loop"] = "stowed"
        cmd["heater_kw"] = clamp((256.0 - t_bus) * 2.5, 2.0, 60.0 if batt > 0.30 else 15.0)
    elif t_bus > 344.0:
        cmd["duty_cycle"] = 0.0
    elif t_bus > 322.0:
        frac = clamp((t_bus - 322.0) / 22.0, 0.0, 1.0)
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 1.0 - 0.9 * frac)

    # No cryocooler logic on purpose: our pods fly with empty tanks. A 60 kW cryocooler version was
    # tried on the stand (v2) and drained the battery every other tick, halving duty. Do not re-add
    # without a stand run.
    return cmd
