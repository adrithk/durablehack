import math


def step(telem, mem):
    alt = telem["alt_m"]
    vr = telem["v_radial_ms"]
    v_rel_t = telem["v_rel_tangential_ms"]
    v_surf = telem["v_surface_ms"]
    q = telem["dyn_pressure_pa"]
    g_loc = telem["local_g_ms2"]
    mass_t = telem["mass_t"]
    n_eng = telem["engine_count"]
    f1_kn = telem["single_engine_thrust_kn"]
    min_thr = telem["min_throttle"]
    fuel = telem["stage_fuel_t"]

    # Always compute explicit surface-relative retrograde attitude (omitted pitch holds +90)
    if v_surf > 0.4:
        retro_deg = math.degrees(math.atan2(-vr, -v_rel_t))
    else:
        retro_deg = 90.0

    if fuel <= 0.01:
        return {"throttle": 0.0, "active_engines": 1, "pitch_deg": retro_deg}

    a1_ms2 = f1_kn / max(0.1, mass_t)
    n3 = 3 if n_eng >= 3 else n_eng
    a3_ms2 = n3 * a1_ms2

    # 1. Fuel-conserving atmospheric entry burn: pre-brake hot chained boosters and keep Q < 72 kPa
    if alt > 26000.0 and vr < -150.0 and v_surf > 1860.0 and fuel > 20.0:
        return {
            "throttle": 0.80,
            "active_engines": n3,
            "pitch_deg": retro_deg,
        }
    if alt > 9500.0 and v_surf > 700.0 and (q > 48000.0 or (q > 40000.0 and v_surf > 1450.0)) and (fuel > 14.5 or q > 61000.0):
        thr_entry = clamp(0.60 + (q - (48000.0 - 4000.0)) / 22000.0, 0.55, 1.0)
        return {
            "throttle": thr_entry,
            "active_engines": n3,
            "pitch_deg": retro_deg,
        }

    # 2. Coast through upper/mid atmosphere while aerodynamic drag brakes horizontal speed
    burning = mem.get("landing_burn", False)
    if not burning and alt > 6500.0:
        return {"throttle": 0.0, "active_engines": 1, "pitch_deg": retro_deg}

    if vr >= -1.0 and not burning:
        return {"throttle": 0.0, "active_engines": 1, "pitch_deg": retro_deg}

    # Compute onboard braking distance using single-engine net upward deceleration
    a_net_1 = max(1.5, a1_ms2 - g_loc)
    v_down = -vr if vr < 0.0 else 0.0
    d_stop_1 = (v_surf * v_surf) / (2.0 * 0.62 * a_net_1)

    if not burning:
        if alt <= d_stop_1 + 200.0 and vr < -4.0:
            burning = True
            mem["landing_burn"] = True

    if not burning:
        return {"throttle": 0.0, "active_engines": 1, "pitch_deg": retro_deg}

    # 3. Closed-loop suicide burn & final vertical soft touchdown
    if alt > 220.0:
        a_req = (v_surf * v_surf) / (2.0 * max(25.0, alt - 45.0)) + g_loc
        if a_req > 0.92 * a1_ms2 and n3 > 1:
            use_eng = n3
            thr = clamp(a_req / max(0.5, a3_ms2), min_thr, 1.0)
        else:
            use_eng = 1
            thr = clamp(a_req / max(0.5, a1_ms2), min_thr, 1.0)
        return {
            "throttle": thr,
            "active_engines": use_eng,
            "pitch_deg": retro_deg,
        }

    # Terminal descent below 220 m: damp horizontal drift and track soft descent curve
    # +90 is radial up; >90 tilts thrust retrograde (-t) to cancel positive v_rel_t
    horiz_tilt = clamp(v_rel_t * 2.2, -32.0, 32.0)
    pitch = 90.0 + horiz_tilt

    # Desired downward speed approaches touchdown_target_ms smoothly at alt = 0
    alt_eff = max(0.0, alt - 2.0)
    v_des = clamp(math.sqrt(2.0 * 0.35 * a_net_1 * alt_eff) + 1.10, 1.10, 42.0)

    a_r_req = g_loc + (v_down - v_des) * 2.2
    if vr > 0.25 or (a_r_req <= 0.15 * a1_ms2 and alt > 15.0 and v_down < v_des * 0.65):
        return {"throttle": 0.0, "active_engines": 1, "pitch_deg": pitch}

    sin_p = max(0.55, math.sin(math.radians(pitch)))
    a_tot_req = max(0.0, a_r_req / sin_p)
    thr = clamp(a_tot_req / max(0.5, a1_ms2), min_thr, 1.0)

    return {
        "throttle": thr,
        "active_engines": 1,
        "pitch_deg": pitch,
    }
