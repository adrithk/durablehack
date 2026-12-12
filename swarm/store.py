"""SQLite WAL store: stream packets keyed (stream_epoch, seq), kv state, action journal, snapshots, llm spend."""
import json, sqlite3, time
from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS packets(epoch INTEGER, seq INTEGER, tick INTEGER, kind TEXT, data TEXT, PRIMARY KEY(epoch, seq));
CREATE INDEX IF NOT EXISTS packets_kind_tick ON packets(kind, tick);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS journal(idem TEXT PRIMARY KEY, ts REAL, tick INTEGER, source TEXT, actions TEXT, est_cost REAL,
  status TEXT, after_seq INTEGER, receipts TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS snapshots(name TEXT PRIMARY KEY, tick INTEGER, ts REAL, body TEXT);
CREATE TABLE IF NOT EXISTS llm(ts REAL, role TEXT, in_tok INTEGER, out_tok INTEGER, cache_read INTEGER, cache_write INTEGER, usd REAL);
CREATE TABLE IF NOT EXISTS series(tick INTEGER, name TEXT, value REAL, PRIMARY KEY(tick, name));
CREATE TABLE IF NOT EXISTS epochs(ts REAL, old_epoch INTEGER, new_epoch INTEGER, note TEXT);
"""


class Store:
    def __init__(self, path=None, readonly=False):
        self.path = str(path or config.DB_PATH)
        if readonly:
            self.db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5)
        else:
            self.db = sqlite3.connect(self.path, timeout=10)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.executescript(SCHEMA)
            self.db.commit()
        self.db.row_factory = sqlite3.Row

    # ---- kv ----
    def get(self, k, default=None):
        r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def set(self, k, v, commit=True):
        self.db.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))
        if commit:
            self.db.commit()

    # ---- packets ----
    def add_packets(self, epoch, packets):
        """Idempotent insert; atomically advances the (epoch, last_seq) cursor. Returns newly inserted packets."""
        new = []
        last = self.get("last_seq", 0)
        for p in packets:
            seq = p.get("seq")
            if seq is None:
                continue
            cur = self.db.execute("INSERT OR IGNORE INTO packets(epoch,seq,tick,kind,data) VALUES(?,?,?,?,?)",
                                  (epoch, seq, p.get("tick"), p.get("kind"), json.dumps(p.get("data"))))
            if cur.rowcount:
                new.append(p)
            last = max(last, seq)
        self.set("stream_epoch", epoch, commit=False)
        self.set("last_seq", last, commit=False)
        self.db.commit()
        return new

    def packets(self, kind=None, since_seq=0, since_tick=None, limit=500, desc=False):
        q, a = "SELECT epoch,seq,tick,kind,data FROM packets WHERE epoch=? AND seq>?", [self.get("stream_epoch", 0), since_seq]
        if kind:
            q += " AND kind=?"; a.append(kind)
        if since_tick is not None:
            q += " AND tick>=?"; a.append(since_tick)
        q += f" ORDER BY seq {'DESC' if desc else 'ASC'} LIMIT ?"; a.append(limit)
        return [{"seq": r["seq"], "tick": r["tick"], "kind": r["kind"], "data": json.loads(r["data"])} for r in self.db.execute(q, a)]

    def latest(self, kind):
        r = self.packets(kind=kind, limit=1, desc=True)
        return r[0] if r else None

    def epoch_reset(self, old, new, note=""):
        self.db.execute("INSERT INTO epochs VALUES(?,?,?,?)", (time.time(), old, new, note))
        if old == new:                                      # server restarted its ring without changing the epoch id:
            self.db.execute("DELETE FROM packets WHERE epoch=?", (new,))   # old rows would shadow the new (epoch, seq) keys
        self.set("stream_epoch", new, commit=False)
        self.set("last_seq", 0, commit=False)
        self.db.commit()

    # ---- journal ----
    def journal_add(self, idem, tick, source, actions, est_cost, status, after_seq, note=""):
        self.db.execute("INSERT OR IGNORE INTO journal VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (idem, time.time(), tick, source, json.dumps(actions), est_cost, status, after_seq, "[]", note))
        self.db.commit()

    def journal_update(self, idem, status, receipts=None, note=None):
        if receipts is not None:
            self.db.execute("UPDATE journal SET status=?, receipts=? WHERE idem=?", (status, json.dumps(receipts), idem))
        else:
            self.db.execute("UPDATE journal SET status=? WHERE idem=?", (status, idem))
        if note is not None:
            self.db.execute("UPDATE journal SET note=? WHERE idem=?", (note, idem))
        self.db.commit()

    def journal_get(self, idem):
        r = self.db.execute("SELECT * FROM journal WHERE idem=?", (idem,)).fetchone()
        return self._j(r) if r else None

    def journal_rows(self, status=None, limit=50):
        if status:
            rows = self.db.execute("SELECT * FROM journal WHERE status=? ORDER BY ts DESC LIMIT ?", (status, limit))
        else:
            rows = self.db.execute("SELECT * FROM journal ORDER BY ts DESC LIMIT ?", (limit,))
        return [self._j(r) for r in rows]

    @staticmethod
    def _j(r):
        d = dict(r); d["actions"] = json.loads(d["actions"]); d["receipts"] = json.loads(d["receipts"] or "[]"); return d

    def spend_since_tick(self, tick):
        r = self.db.execute("SELECT COALESCE(SUM(est_cost),0) FROM journal WHERE tick>=? AND status IN ('queued','confirmed','deferred','unconfirmed')", (tick,)).fetchone()
        return float(r[0])

    def spend_total(self):
        return self.spend_since_tick(0)

    # ---- snapshots / series / llm ----
    def snap_put(self, name, tick, body):
        self.db.execute("INSERT INTO snapshots VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET tick=excluded.tick, ts=excluded.ts, body=excluded.body",
                        (name, tick, time.time(), json.dumps(body)))
        self.db.commit()

    def snap(self, name, default=None):
        r = self.db.execute("SELECT body FROM snapshots WHERE name=?", (name,)).fetchone()
        return json.loads(r[0]) if r else default

    def snap_tick(self, name):
        r = self.db.execute("SELECT tick FROM snapshots WHERE name=?", (name,)).fetchone()
        return r[0] if r else -10**9

    def series_put(self, tick, name, value):
        self.db.execute("INSERT OR REPLACE INTO series VALUES(?,?,?)", (tick, name, float(value)))

    def series(self, name, since_tick=0):
        return [(r[0], r[1]) for r in self.db.execute("SELECT tick,value FROM series WHERE name=? AND tick>=? ORDER BY tick", (name, since_tick))]

    def llm_add(self, role, in_tok, out_tok, cache_read, cache_write, usd):
        self.db.execute("INSERT INTO llm VALUES(?,?,?,?,?,?,?)", (time.time(), role, in_tok, out_tok, cache_read, cache_write, usd))
        self.db.commit()

    def llm_spend(self):
        return float(self.db.execute("SELECT COALESCE(SUM(usd),0) FROM llm").fetchone()[0])
