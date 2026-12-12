import math


def compute_apsides(telem):
    """Derive (apoapsis_m, periapsis_m, ecc) from raw kinematic telem via vis-viva."""
    r = telem["r_m"]
    r_body = telem["body_radius_m"]
    mu = telem["local_g_ms2"] * r * r
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]

    energy = 0.5 * (vr * vr + vt * vt) - mu / r
    ang_mom = r * vt
    disc = 1.0 + (2.0 * energy * ang_mom * ang_mom) / (mu * mu)
    ecc = math.sqrt(disc) if disc > 0.0 else 0.0
    if energy >= -1e-6:
        return [1e12, r - r_body, ecc]
    sma = -mu / (2.0 * energy)
    return [sma * (1.0 + ecc) - r_body, sma * (1.0 - ecc) - r_body, ecc]


def step(telem, mem):
    alt = telem["alt_m"]
    r = telem["r_m"]
    mu = telem["local_g_ms2"] * r * r
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    v_rel_t = telem["v_rel_tangential_ms"]
    v_surf = telem["v_surface_ms"]
    v_air = telem["v_air_ms"]
    wind = telem["wind_shear_ms"]
    q = telem["dyn_pressure_pa"]
    max_q = telem["max_q_limit_pa"]
    mass_t = telem["mass_t"]
    max_thrust_kn = telem["max_thrust_kn"]
    min_thr = telem["min_throttle"]
    stage_idx = telem["stage_idx"]
    stage_fuel = telem["stage_fuel_t"]
    target_alt = telem["target_alt_m"]
    n_eng = telem["engine_count"]

    aps = compute_apsides(telem)

    apo = aps[0]

    peri = aps[1]

    ecc = aps[2]

    # Effective safe periapsis & direct-insertion altitude across 220..620 km shells
    if target_alt < 150000.0:
        req_peri = max(15000.0, 0.55 * target_alt)
        req_apo = max(28000.0, 0.85 * target_alt)
        insert_alt = max(28000.0, 0.85 * target_alt)
    else:
        req_peri = max(170000.0, 165000.0)
        req_apo = max(230000.0, 0.90 * target_alt)
        insert_alt = clamp(0.55 * target_alt, 212000.0, 260000.0)

    # 1. Explicit SECO once inside a valid, non-reentering target orbit
    if alt > 10000.0 and peri >= req_peri and apo >= req_apo and ecc < 0.160 and apo < 3.6 * max(target_alt, insert_alt):
        mem["seco"] = True
        return {"throttle": 0.0, "pitch_deg": 0.0}

    # 2. Adaptive Stage-1 separation reserve (retains booster recovery fuel on 0..13.5 t payloads)
    stage_sep = False
    if stage_idx == 0:
        eff_res = 34.00
        if 34.00 >= 20.0:
            eff_res = 34.00 + clamp((v_surf - 1850.0) * 0.055, 0.0, 14.0)
        if stage_fuel <= eff_res:
            stage_sep = True
            mem["staged_t"] = telem["t"]

    # 3. Jettison fairing only above sensible atmosphere to avoid 14 kPa Q limit
    jettison = telem["fairing_attached"] and alt > 95000.0 and q < 45.0

    # 4. Lofted gravity-turn pitch schedule + closed-loop upper-stage insertion
    if alt < 1000.0:
        pitch = 89.5
    elif alt < 55000.0:
        frac = clamp((alt - 1000.0) / 54000.0, 0.0, 1.0)
        pitch = 89.0 - 54.0 * (frac ** 0.780)
    else:
        # Hold positive climb until alt reaches insert_alt (~212-260 km), then circularize & raise apo to target_alt
        alt_err = insert_alt - alt
        v_circ = math.sqrt(mu / r)
        v_frac = clamp(vt / max(1.0, v_circ), 0.0, 1.2)
        if alt < req_peri + 12000.0:
            vr_des = clamp(alt_err * 0.0085, 35.0, 520.0)
            pitch = clamp(12.0 + (vr_des - vr) * 0.09, 2.0, 40.0)
        elif v_frac < 0.92:
            vr_des = clamp(alt_err * 0.0050, -10.0, 180.0)
            pitch = clamp((vr_des - vr) * 0.08, -10.0, 26.0)
        else:
            vr_des = clamp(alt_err * 0.0025, -25.0, 25.0)
            pitch = clamp((vr_des - vr) * 0.11, -22.0, 14.0)

    # 5. Physics-derived AoA wind-shear guard: guarantees Q * sin(aoa) <= 0.18 * max_q (< 0.30 limit)
    if q > 5000.0 and v_air > 45.0:
        v_air_t = v_rel_t - wind
        fpa_deg = math.degrees(math.atan2(vr, v_air_t))
        sin_lim = clamp((0.18 * max_q) / max(1.0, q), 0.05, 0.90)
        aoa_cap = min(22.0, math.degrees(math.asin(sin_lim)))
        pitch = clamp(pitch, fpa_deg - aoa_cap, fpa_deg + aoa_cap)

    pitch = clamp(pitch, -90.0, 90.0)

    # 6. Max-Q throttle bucket with positive-climb TWR floor (never stall in dense atmosphere)
    throttle = 1.0
    g_loc = telem["local_g_ms2"]
    a_full_ms2 = max_thrust_kn / max(0.1, mass_t)
    if q > 0.520 * max_q:
        q_ratio = clamp((q - 0.520 * max_q) / max(1.0, 0.30 * max_q), 0.0, 1.0)
        q_thr = 1.0 - q_ratio * (1.0 - 0.550)
        # Maintain TWR >= 1.35 during ascent climb unless Q exceeds 82% of max_q
        twr_floor = clamp((1.35 * g_loc) / max(0.1, a_full_ms2), min_thr, 1.0)
        if q > 0.82 * max_q:
            twr_floor = min_thr
        throttle = min(throttle, max(twr_floor, q_thr))

    # 7. Axial G-load limiter (keeps axial load well below 13 g structural RUD limit)
    if throttle > 0.0 and mass_t > 0.1 and max_thrust_kn > 0.1:
        a_cap_ms2 = 5.50 * 9.80665
        if a_full_ms2 * throttle > a_cap_ms2:
            throttle = max(min_thr, a_cap_ms2 / a_full_ms2)

    # 8. Gentle throttle taper right before SECO to nail low eccentricity without overshoot
    if throttle > 0.0 and peri > req_peri - 45000.0 and apo > req_apo - 60000.0 and alt > req_peri:
        throttle = min(throttle, max(min_thr, 0.42))

    return {
        "throttle": throttle,
        "active_engines": n_eng,
        "pitch_deg": pitch,
        "stage_sep": stage_sep,
        "fairing_jettison": jettison,
    }
