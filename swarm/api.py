"""HTTP client for the Space Race API. Reads are free-endpoint allowlisted; the Executor is the only caller of post_actions."""
import json, time, logging
import httpx
from . import config

log = logging.getLogger("api")


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {str(body)[:300]}")
        self.status, self.body = status, body


class Api:
    def __init__(self, env=None):
        env = env or config.load_env()
        self.base = env["SPACERACE_API_URL"].rstrip("/")
        self._c = httpx.Client(
            verify=env.get("SSL_CERT_FILE") or True, timeout=httpx.Timeout(25.0, connect=8.0),
            headers={"Authorization": "Bearer " + env["SPACERACE_API_TOKEN"], "Accept-Encoding": "gzip",
                     "X-Spacerace-Source": "daemon"})
        self.calls = 0

    def close(self):
        self._c.close()

    def _req(self, method, path, retry_safe, **kw):
        delays = [0.35, 0.8, 1.6, 3.0] if retry_safe else []
        attempt = 0
        while True:
            try:
                self.calls += 1
                r = self._c.request(method, self.base + path, **kw)
            except (httpx.TransportError,) as e:
                if attempt < len(delays):
                    time.sleep(delays[attempt]); attempt += 1; continue
                raise ApiError(-1, type(e).__name__)
            if r.status_code in (429, 502, 503, 504) and attempt < len(delays):
                time.sleep(delays[attempt]); attempt += 1; continue
            if r.status_code != 200:
                try:
                    body = r.json()
                except Exception:
                    body = r.text[:500]
                raise ApiError(r.status_code, body)
            return r.json()

    # ---------- free reads ----------
    def get(self, path, **params):
        if not path.startswith(config.FREE_GET_PREFIXES):
            raise ValueError(f"GET {path} is not on the free-endpoint allowlist")
        return self._req("GET", path, True, params=params or None)

    def stream(self, after_seq, limit=1000):
        return self.get("/v1/company/stream", after_seq=after_seq, limit=limit)

    def telemetry_compact(self, store, tick):
        """Metered cold-recovery pull, hard tick-rate-limited (free quota is 2 compact / 16 ticks)."""
        last = store.get("telemetry_last_tick", -10**9)
        if tick - last < config.TELEMETRY_MIN_TICK_GAP:
            return None
        store.set("telemetry_last_tick", tick)
        body = self._req("GET", config.METERED_GET, False)
        store.snap_put("telemetry", tick, body)
        return body

    def sample_duty(self, store, tick, label):
        """One full sample per trial phase, or a rate-limited rolling observation."""
        if label == "rollout":
            from .rollout import SAMPLE_GAP
            if tick - store.get("telemetry_last_tick", -10**9) < SAMPLE_GAP:
                return
        elif label not in ("before", "check", "after", "followup") or store.get("duty_sample_" + label) is not None:
            return
        if tick - store.get("telemetry_last_tick", -10**9) < 33:
            return
        store.set("telemetry_last_tick", tick, commit=False)
        store.set("duty_sample_" + label, tick)
        body = self._req("GET", config.METERED_GET, False, params={"compact": 0})
        assemblies = body.get("assemblies") or {}
        if isinstance(assemblies, list):
            assemblies = {a.get("assembly_id") or a.get("id"): a for a in assemblies}
        if label == "rollout" and store.snap_tick("duty_rollout") >= 0:
            store.snap_put("duty_previous", store.snap_tick("duty_rollout"), store.snap("duty_rollout"))
        store.snap_put("duty_" + label, body.get("tick", tick), assemblies)
        log.info("saved duty sample %s at tick %s", label, body.get("tick", tick))

    # ---------- writes (Executor / TestStand only) ----------
    def post_actions(self, actions, idempotency_key):
        assert idempotency_key and 1 <= len(actions) <= 64
        return self._req("POST", "/v1/company/actions", True,
                         json={"actions": actions, "idempotency_key": idempotency_key})

    def test_stand(self, which, body):
        """Never auto-retried."""
        assert which in ("flight", "autonomy")
        return self._req("POST", f"/v1/company/test-stand/{which}", False, json=body,
                         timeout=httpx.Timeout(180.0, connect=8.0))
