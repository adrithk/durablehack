"""World model assembled only from free data: stream packets, free GET snapshots and our own registry of created ids."""
import logging
from . import config

log = logging.getLogger("world")

# name -> (path, refresh every N ticks)
FREE_FEEDS = {
    "whoami": ("/v1/company/whoami", 4),
    "contracts": ("/v1/p2p/contracts", 4),
    "macro": ("/v1/market/macro", 12),
    "comms": ("/v1/comms", 12),
    "catalog": ("/v1/catalog", 40),
    "leaderboard": ("/v1/leaderboard", 60),
    "listings": ("/v1/p2p/listings", 60),
    "rfps": ("/v1/rfps", 60),
    "orderbook": ("/v1/market/orderbook", 60),
}

EMPTY_REGISTRY = {"blueprints": {}, "kits": {}, "programs": {}, "assemblies": {}, "listings": {}, "teststand": {}, "notes": {}}


class World:
    def __init__(self, store, api=None):
        self.store, self.api = store, api

    # ---------- refresh ----------
    def refresh(self, tick, force=()):
        if not self.api:
            return
        for name, (path, every) in FREE_FEEDS.items():
            if name in force or tick - self.store.snap_tick(name) >= every:
                try:
                    self.store.snap_put(name, tick, self.api.get(path))
                except Exception as e:                      # never crash the loop on a read
                    log.warning("refresh %s failed: %s", name, e)
        w = self.store.snap("whoami") or {}
        if w.get("net_economic_value") is not None:
            self.store.series_put(tick, "nev", w["net_economic_value"])
            self.store.series_put(tick, "cash", w.get("cash_usd", 0))
            self.store.series_put(tick, "rev", (w.get("beamed_power_revenue_usd") or 0) + (w.get("orbital_compute_revenue_usd") or 0))
            self.store.db.commit()

    # ---------- accessors ----------
    @property
    def tick(self):
        return self.store.get("current_tick", 0)

    @property
    def registry(self):
        r = self.store.get("registry", None)
        if r is None:
            r = {k: dict(v) for k, v in EMPTY_REGISTRY.items()}
        for k in EMPTY_REGISTRY:
            r.setdefault(k, {})
        return r

    def reg_put(self, section, key, value):
        r = self.registry
        r[section][key] = value
        self.store.set("registry", r)

    def pulse(self):
        p = self.store.latest("telemetry_pulse")
        return (p or {}).get("data") or {}

    def whoami(self):
        return self.store.snap("whoami") or {}

    def cash(self):
        return self.pulse().get("cash", self.whoami().get("cash_usd", 0.0))

    def debt(self):
        return self.pulse().get("credit_debt", 0.0)

    def nev(self):
        return self.whoami().get("net_economic_value", config.START_NEV)

    def revenue_total(self):
        p, w = self.pulse(), self.whoami()
        return max((p.get("beamed_power_revenue_usd") or 0) + (p.get("orbital_compute_revenue_usd") or 0),
                   (w.get("beamed_power_revenue_usd") or 0) + (w.get("orbital_compute_revenue_usd") or 0))

    def weather(self):
        return self.pulse().get("home_weather") or (self.whoami().get("home_spaceport") or {}).get("weather") or {}

    def assemblies(self):
        out = {a.get("assembly_id"): a for a in (self.pulse().get("assemblies") or [])}
        return out

    def catalog(self):
        return self.store.snap("catalog") or {}

    def nodes(self):
        return {n["id"]: n for n in (self.catalog().get("nodes") or [])}

    def node_risk(self, node_id):
        n = self.nodes().get(node_id)
        return None if n is None else float(n.get("collision_risk_pct") or 0.0)

    def modules(self):
        return {m["kind"]: m for m in (self.catalog().get("modules") or [])}

    def spaceport(self, sid=None):
        sid = sid or config.HOME_PAD
        for s in self.catalog().get("earth_spaceports") or []:
            if s["id"] == sid:
                return s
        return (self.whoami().get("home_spaceport") or {}) if sid == config.HOME_PAD else {}

    def macro(self):
        m = self.store.snap("macro") or {}
        return m.get("sectors") or {}

    def spot_price(self, commodity, hub=None):
        hubs = self.catalog().get("spot_prices_by_hub") or {}
        return (hubs.get(hub or config.HOME_PAD) or hubs.get("earth") or {}).get(commodity)

    def contracts(self):
        c = self.store.snap("contracts") or {}
        return c.get("contracts") or []

    def known_ids(self):
        """Every id an action may legitimately reference."""
        reg = self.registry
        ids = set(self.assemblies()) | {"asm_starter_lifter_1", "bp_starter_lifter_mk1", "earth"}
        for sec in ("blueprints", "kits", "programs", "assemblies", "listings"):
            for k, v in reg[sec].items():
                ids.add(k)
                if isinstance(v, dict) and v.get("id"):
                    ids.add(v["id"])
        ids |= set(self.nodes())
        ids |= {s["id"] for s in (self.catalog().get("earth_spaceports") or [])}
        ids |= {c.get("id") or c.get("contract_id") for c in self.contracts()}
        ids.discard(None)
        return ids
