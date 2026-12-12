def _num(telem, key, default):
    val = telem.get(key, default)
    if val == None:
        return default
    return val


def _flag(telem, key):
    val = telem.get(key, False)
    if val == None:
        return False
    if val == True:
        return True
    return False


def step_site(telem, mem):
    # tc_pod_v1: compute_cluster + solar_power_transmitter + 2 radiator + solar + battery on frame_orbital.
    # Priorities: 1 survive (thermal, latch-up, debris)  2 never brown out  3 beam at full duty.
    t_bus = _num(telem, "bus_temp_k", 290.0)
    flux = _num(telem, "solar_flux", 1.0)
    cap = _num(telem, "battery_cap_kwh", 0.0)
    kwh = _num(telem, "battery_kwh", 0.0)
    batt = 1.0
    if cap > 1.0:
        batt = clamp(kwh / cap, 0.0, 1.0)
    health = _num(telem, "health", 1.0)
    seu = _num(telem, "edac_seu_count", 0)
    risk = _num(telem, "collision_risk_pct", 0.0)
    loop_a = _num(telem, "loop_a_kpa", 250.0)
    loop_b = _num(telem, "loop_b_kpa", 250.0)
    parts = _num(telem, "inv_structural_parts", 0.0)
    need = _num(telem, "repair_parts_needed_t", 0.0)
    cme_eta = _num(telem, "cme_eta_ticks", -1.0)
    lit = flux >= 0.08

    mem["n"] = mem.get("n", 0) + 1
    if t_bus > mem.get("tmax", 0.0):
        mem["tmax"] = t_bus
    if t_bus < mem.get("tmin", 999.0):
        mem["tmin"] = t_bus
    if risk > mem.get("rmax", 0.0):
        mem["rmax"] = risk

    # Coolant loop selection: isolate a loop that has lost pressure, keep the healthy one.
    a_ok = loop_a > 60.0
    b_ok = loop_b > 60.0
    loops = "dual"
    if a_ok and not b_ok:
        loops = "loop_a"
    elif b_ok and not a_ok:
        loops = "loop_b"
    degraded = not (a_ok and b_ok)

    duty = 1.0
    heater = 0.0
    scrub = seu > 0
    cycle = False

    # No sun this tick: nothing to beam, do not drain the battery.
    if not lit:
        duty = 0.0

    # Radiation: latch-up needs a power cycle; flares and inbound CMEs get safe mode.
    if _flag(telem, "sel_latched"):
        mem["sel"] = mem.get("sel", 0) + 1
        cycle = True
        scrub = True
        duty = 0.0
    if _flag(telem, "flare_active") or (cme_eta >= 0.0 and cme_eta <= 1.0):
        scrub = True
        duty = 0.0

    # Hot side: derate from 326 K, full shed at 352 K (damage starts at 395 K).
    hot_lo = 330.0
    hot_hi = 352.0
    if degraded:
        hot_lo = 312.0
        hot_hi = 340.0
    if t_bus > hot_hi:
        duty = 0.0
    elif t_bus > hot_lo:
        duty = min(duty, clamp(1.0 - (t_bus - hot_lo) / (hot_hi - hot_lo), 0.0, 1.0))

    pr = _num(telem, "last_power_ratio", 1.0)
    if pr < 0.97 and batt < 0.25:
        duty = min(duty, clamp(pr, 0.3, 1.0))

    # Cold side: radiators are only stowed when dark AND idle (stowed + full duty would cook the bus).
    if duty <= 0.0 and not lit and t_bus < 288.0:
        loops = "stowed"
        if t_bus < 246.0 and batt > 0.20:
            heater = clamp((250.0 - t_bus) * 1.5, 2.0, 10.0)

    cmd = {
        "enabled": True,
        "duty_cycle": duty,
        "coolant_loop": loops,
        "heater_kw": heater,
        "cryocooler_kw": 0.0,
        "edac_scrub": scrub,
        "evade_conjunction": _flag(telem, "in_conjunction"),
    }
    if cycle:
        cmd["avionics_power_cycle"] = True
    if health < 0.97 and need > 0.0 and parts > 0.05 and batt > 0.30:
        cmd["auto_repair"] = True
    return cmd
