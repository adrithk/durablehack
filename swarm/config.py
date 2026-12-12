"""Paths, env loading (token never printed/logged), tunable caps."""
import os, pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
RUN = ROOT / "run"
SIGNOFFS = ROOT / "signoffs"
DB_PATH = RUN / "swarm.db"
LOCK_PATH = RUN / "token.lock"
STOP_FILE = RUN / "STOP"
PAUSE_FILE = RUN / "PAUSED"
LIVE_FILE = SIGNOFFS / "LIVE"
LAUNCH_FILE = SIGNOFFS / "LAUNCH_GO"
BIGSPEND_FILE = SIGNOFFS / "BIG_SPEND"      # contains max $ per proposal the human approved
LOG_PATH = RUN / "daemon.log"

COMPANY_ID = "co-38275"
HOME_PAD = "earth_wenchang"
MATCH_END_TICK = 10080
START_NEV = 4_159_271.0
DUTY_TRIAL_PROGRAM = "uav_pod_b_trial_v3"

# --- verifier caps (USD) ---
CAP_PER_PROPOSAL = 50_000.0          # above this needs signoffs/BIG_SPEND
CAP_PER_TICK = 150_000.0
CAP_PRE_REVENUE = 1_600_000.0        # cumulative (conservatively estimated) spend allowed before first revenue: 1 pod + up to 5 launches
NEV_FLOOR_FRAC = 0.35                # pause all spending below this fraction of START_NEV (campaign capex is ~25%)
DEBRIS_MAX_RISK_PCT = 6.0            # deploy / transit destination gate (collision_risk_pct)
LEO_MAX_DEBRIS_T = 4.0               # with signoffs/LEO_OK: leo_return allowed only while its debris field is below this (t)
SUPPLY_MAX_DEBRIS_T = 10.0
LEO_MAX_RISK_PCT = 100.0             # risk % rises with our own occupancy; wear follows debris tonnes, so gate on tonnes
DEEP_MAX_RISK_PCT = 20.0             # meo_ring / geo_ring: wear follows debris tonnes (observed), so gate on tonnes
DEEP_MAX_DEBRIS_T = 1.0
LEO_TRANSIT_MAX_TICKS = 12           # a kit may pass through LEO packed, never deploy there

# --- LLM budget ---
LLM_MODEL = "claude-fable-5-2"
LLM_BUDGET_USD = 25.0                # hard cap per daemon run (persisted in DB across restarts)
LLM_ROUND_EVERY_TICKS = 240          # strategy round cadence
PRICE_IN, PRICE_OUT, PRICE_CACHE_READ, PRICE_CACHE_WRITE = 8.0, 40.0, 0.20, 10.0  # $/Mtok

FREE_GET_PREFIXES = (
    "/v1/company/whoami", "/v1/company/stream", "/v1/company/events", "/v1/catalog", "/v1/market/macro",
    "/v1/market/orderbook", "/v1/rfps", "/v1/p2p/listings", "/v1/p2p/contracts",
    "/v1/leaderboard", "/v1/comms", "/v1/event", "/v1/health",
)
METERED_GET = "/v1/company/telemetry"   # tick-rate-limited in api.py
TELEMETRY_MIN_TICK_GAP = 24             # <= 1 compact pull / 24 ticks (free quota is 2 / 16)


def load_env() -> dict:
    """Load .env from ROOT only. Returns dict; caller must never log values."""
    env = {}
    p = ROOT / ".env"
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    if env.get("SSL_CERT_FILE"):
        os.environ.setdefault("SSL_CERT_FILE", env["SSL_CERT_FILE"])
    return env
