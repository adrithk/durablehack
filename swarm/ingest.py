"""Stream ingestor: HTTP cursor over the server ring buffer -> SQLite, keyed (stream_epoch, seq).
Handles epoch resets (server restart), eviction gaps, and has_more backfill loops."""
import logging
from . import config

log = logging.getLogger("ingest")


class Ingestor:
    def __init__(self, api, store):
        self.api, self.store = api, store
        self.current_tick = store.get("current_tick", 0)
        self.gaps = 0

    def poll(self):
        """Pull everything after the stored cursor. Returns list of NEW packets (dedup by (epoch, seq))."""
        new_all = []
        for _ in range(20):                                    # has_more loop, bounded
            after = self.store.get("last_seq", 0)
            epoch = self.store.get("stream_epoch", None)
            r = self.api.stream(after_seq=after, limit=1000)
            srv_epoch = r.get("stream_epoch", 0)
            latest = r.get("latest_seq", 0) or 0
            if epoch is None:
                self.store.set("stream_epoch", srv_epoch)
                epoch = srv_epoch
            if srv_epoch != epoch or latest < after:           # hello-equivalent epoch reset detection
                log.warning("stream epoch reset %s->%s (latest_seq %s < stored %s); restarting cursor", epoch, srv_epoch, latest, after)
                self.store.epoch_reset(epoch, srv_epoch, f"latest={latest} stored={after}")
                self.store.set("need_resync", True)
                continue
            ev = r.get("buffer_evicted_before_seq")
            if ev is not None and after and ev > after + 1:
                self.gaps += 1
                log.warning("stream gap: packets %s..%s evicted before we read them", after + 1, ev - 1)
                self.store.set("need_resync", True)
            self.current_tick = r.get("current_tick", self.current_tick)
            self.store.set("current_tick", self.current_tick, commit=False)
            pk = r.get("packets") or []
            new_all += self.store.add_packets(srv_epoch, pk)
            if not r.get("has_more"):
                break
        return new_all
