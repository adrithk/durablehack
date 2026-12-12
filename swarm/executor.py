"""Executor: the ONLY component that POSTs actions. Dry-run by default; live needs --live AND signoffs/LIVE.
One batch in flight at a time; each batch is confirmed against action_receipt packets from the stream (HTTP 200 = queued only)."""
import hashlib, json, logging
from . import config
from .verifier import verify

log = logging.getLogger("exec")
CONFIRM_TIMEOUT_TICKS = 20          # receipts stay in the server ring for 32 ticks


def idem_key(proposal_id, actions):
    h = hashlib.sha256(json.dumps(actions, sort_keys=True).encode()).hexdigest()[:12]
    return f"uav-{proposal_id}-{h}"[:120]


class Executor:
    def __init__(self, api, store, world, live_flag=False):
        self.api, self.store, self.world, self.live_flag = api, store, world, live_flag
        self.inflight = store.get("inflight", None)      # {"idem","tick","after_seq","n"}

    def is_live(self):
        return bool(self.live_flag and config.LIVE_FILE.exists() and not config.STOP_FILE.exists() and not config.PAUSE_FILE.exists())

    def busy(self):
        # also busy while a deferred (queued-for-pass) batch has not executed: its late receipts must not be
        # mistaken for the next batch's results
        return self.inflight is not None or self.world.tick <= self.store.get("defer_until", 0)

    def submit(self, proposal):
        """Verify + (live) POST. Returns (status, info). status in dry|queued|rejected|busy|duplicate|error."""
        actions = proposal["actions"]
        key = idem_key(proposal["id"], actions)
        prev = self.store.journal_get(key)
        if prev and prev["status"] == "queued" and not self.inflight and self.is_live():
            # crashed between journaling and tracking: re-POST the SAME key (server dedups) and resume tracking
            try:
                self.api.post_actions(actions, key)
            except Exception as e:
                return "error", str(e)
            self.inflight = {"idem": key, "tick": self.world.tick, "after_seq": prev["after_seq"], "n": len(actions)}
            self.store.set("inflight", self.inflight)
            return "queued", {"recovered": True}
        if prev and prev["status"] in ("queued", "confirmed", "deferred", "failed", "unconfirmed"):
            return "duplicate", prev
        v = verify(proposal, self.world, self.store)
        tick = self.world.tick
        if not v.ok:
            if not prev:
                self.store.journal_add(key, tick, proposal.get("source", "?"), actions, v.est_cost, "rejected", 0, "; ".join(v.reasons)[:1500])
            return "rejected", v.reasons
        if not self.is_live():
            if not prev:
                self.store.journal_add(key, tick, proposal.get("source", "?"), actions, v.est_cost, "dry", 0, proposal.get("rationale", "")[:500])
            return "dry", {"est_cost": v.est_cost}
        if self.busy():
            return "busy", self.inflight
        retry = bool(prev) and prev["status"] == "error"   # POST may have landed: keep the ORIGINAL receipt window
        after_seq = prev["after_seq"] if retry else self.store.get("last_seq", 0)
        # journal BEFORE the POST so a crash can never double-send under a different key
        self.store.db.execute("DELETE FROM journal WHERE idem=? AND status IN ('dry','rejected')", (key,))
        if retry:
            self.store.journal_update(key, "queued")
        else:
            self.store.journal_add(key, tick, proposal.get("source", "?"), actions, v.est_cost, "queued", after_seq, proposal.get("rationale", "")[:500])
        try:
            r = self.api.post_actions(actions, key)
        except Exception as e:
            self.store.journal_update(key, "error", note=str(e)[:800])
            log.error("POST failed for %s: %s", key, e)
            return "error", str(e)
        self.inflight = {"idem": key, "tick": tick, "after_seq": after_seq, "n": len(actions)}
        self.store.set("inflight", self.inflight)
        log.info("QUEUED %s (%d actions, est $%.0f): %s", key, len(actions), v.est_cost, json.dumps(r)[:200])
        return "queued", r

    def reconcile(self):
        """Match action_receipt packets to the in-flight batch. Returns finished journal row or None."""
        if not self.inflight:
            return None
        f = self.inflight
        rec = [p for p in self.store.packets(kind="action_receipt", since_seq=f["after_seq"], limit=200)]
        if len(rec) >= f["n"]:
            rec = rec[:f["n"]]
            datas = [p["data"] for p in rec]
            deferred = any(d.get("command_id") for d in datas)
            ok = all(d.get("ok") for d in datas)
            status = "confirmed" if ok and not deferred else ("deferred" if ok else "failed")
            if deferred:
                self.store.set("defer_until", max([int(d.get("execute_tick") or d.get("queued_for_pass_tick") or 0) for d in datas if d.get("command_id")] + [self.world.tick]) + 1)
            self.store.journal_update(f["idem"], status, receipts=datas)
            self._clear()
            log.info("RECEIPT %s -> %s: %s", f["idem"], status, " | ".join(str(d.get("summary"))[:160] for d in datas))
            return self.store.journal_get(f["idem"])
        if self.world.tick - f["tick"] > CONFIRM_TIMEOUT_TICKS:
            self.store.journal_update(f["idem"], "unconfirmed", receipts=[p["data"] for p in rec], note="no receipt within timeout")
            self._clear()
            log.error("UNCONFIRMED %s", f["idem"])
            return self.store.journal_get(f["idem"])
        return None

    def reset(self, why="stream reset"):
        """Receipts for anything still in flight can no longer be matched: close those rows as unconfirmed."""
        self.store.db.execute("UPDATE journal SET status='unconfirmed', note=? WHERE status='queued'", (why,))
        self.store.db.commit()
        self.store.set("defer_until", 0)
        self._clear()

    def _clear(self):
        self.inflight = None
        self.store.set("inflight", None)
