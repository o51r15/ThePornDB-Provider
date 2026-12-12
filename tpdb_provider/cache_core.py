"""Tiered TTL cache with negative caching, single-flight and counters.

Ported from TheTVDB-Provider, with one structural change that scenes
forces.

TheTVDB caches a few hundred series keys that are all reused, so one flat
LRU is fine there. A scene library has two populations pulling in opposite
directions:

    population          volume                       reuse
    ------------------  ---------------------------  --------------------
    parse queries       one key per FILE, thousands  none across files
    /scenes/{id}        one key per file             none across files
    /sites/{id}         a few dozen                  every scene in a site

With a single LRU the one-shot flood evicts the site records continuously
- the only entries with real cross-file value - and adding negative
caching makes it worse, because every unmatchable filename becomes another
key competing for the same slots.

So each tier gets its own budget and evicts only within itself. A scan of
ten thousand scenes can churn the search tier as hard as it likes without
touching the sites the collections are built from.

The other three ideas are TheTVDB's, unchanged:

* **Misses are cached too.** Plex retries a failed lookup hard, and
  without remembering the absence each retry is a fresh upstream call for
  a record already known to be missing. Here that matters most *within*
  one scan rather than across days.
* **Single-flight.** Plex fires concurrent requests; a per-key lock
  collapses them into one upstream call. On scenes this buys nothing for
  scene records (every key unique) and a lot for /sites/{id}.
* **Counters.** Claiming a cache works is worthless without a number.
"""
import threading
import time

MISSING = object()       # nothing cached under this key
NEGATIVE = object()      # cached knowledge that upstream has nothing

# Tier names. SEARCH and RECORD are one-shot on a scene library; SITE is
# the one worth protecting; NEGATIVE is kept apart so remembered misses
# can never evict a positive.
SEARCH = 'search'
RECORD = 'record'
SITE = 'site'
NEGATIVE_TIER = 'negative'

TIERS = (SEARCH, RECORD, SITE, NEGATIVE_TIER)

# Shares of the total budget. Sites are few but precious, so the share is
# small in absolute terms and still far more than the few dozen a library
# actually uses.
DEFAULT_SHARES = {SEARCH: 0.30, RECORD: 0.30, SITE: 0.20, NEGATIVE_TIER: 0.20}

MIN_TIER_ENTRIES = 32


def budgets_for(total, overrides=None):
    """Split a total entry budget across the tiers."""
    out = {}
    for tier in TIERS:
        explicit = (overrides or {}).get(tier)
        if explicit:
            out[tier] = max(1, int(explicit))
        else:
            out[tier] = max(MIN_TIER_ENTRIES,
                            int(total * DEFAULT_SHARES[tier]))
    return out


class Cache(object):
    def __init__(self, max_entries=1000, budgets=None):
        self.budgets = budgets_for(max_entries, budgets)
        self._data = {}                                   # key -> (ts, value, tier)
        self._order = dict((t, []) for t in TIERS)        # tier -> [key] oldest first
        self._lock = threading.Lock()
        self._keylocks = {}
        self.hits = 0
        self.misses = 0
        self.negative_hits = 0
        self.evictions = 0
        self.upstream_calls = 0
        self.upstream_errors = 0
        self.upstream_unavailable = 0
        self.coalesced = 0

    # ------------------------------------------------------------- storage

    def get(self, key, ttl):
        """-> value, NEGATIVE, or MISSING."""
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                self.misses += 1
                return MISSING
            stored_at, value, _tier = entry
            if ttl <= 0 or time.time() - stored_at > ttl:
                self._drop(key)
                self.misses += 1
                return MISSING
            # Promote on read, within the tier. TheTVDB's version is
            # insertion-ordered, but ThePornDB's original cache was a real
            # LRU and dropping that would let a site record everything is
            # using fall out behind newer, colder ones.
            order = self._order.get(_tier)
            if order:
                try:
                    order.remove(key)
                except ValueError:
                    pass
                else:
                    order.append(key)
            if value is NEGATIVE:
                self.negative_hits += 1
                return NEGATIVE
            self.hits += 1
            return value

    def put(self, key, value, tier=RECORD):
        if value is NEGATIVE:
            tier = NEGATIVE_TIER
        if tier not in self._order:
            tier = RECORD
        with self._lock:
            existing = self._data.get(key)
            if existing is not None:
                self._drop(key)
            budget = self.budgets[tier]
            order = self._order[tier]
            # Evict oldest-first WITHIN this tier only. A thousand parse
            # lookups must not be able to displace a site record.
            while order and len(order) >= budget:
                self._drop(order[0])
                self.evictions += 1
            order.append(key)
            self._data[key] = (time.time(), value, tier)

    def _drop(self, key):
        """Remove one key. Caller holds the lock."""
        entry = self._data.pop(key, None)
        if entry is None:
            return
        try:
            self._order[entry[2]].remove(key)
        except (KeyError, ValueError):
            pass

    def clear(self):
        with self._lock:
            self._data.clear()
            for order in self._order.values():
                del order[:]
            self._keylocks.clear()

    # -------------------------------------------------------- single-flight

    def key_lock(self, key):
        with self._lock:
            lock = self._keylocks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._keylocks[key] = lock
                # Bound this too: one lock per key would otherwise be a
                # slow leak keyed on every filename ever scanned - which
                # on a scene library is every file in it.
                cap = sum(self.budgets.values()) * 2
                if len(self._keylocks) > cap:
                    for stale in list(self._keylocks)[:len(self._keylocks) // 2]:
                        if stale != key and not self._keylocks[stale].locked():
                            self._keylocks.pop(stale, None)
            return lock

    # --------------------------------------------------------------- report

    def stats(self):
        with self._lock:
            total = self.hits + self.negative_hits + self.misses
            served = self.hits + self.negative_hits
            per_tier = dict(
                (tier, {'entries': len(self._order[tier]),
                        'maxEntries': self.budgets[tier]})
                for tier in TIERS)
            return {
                'entries': len(self._data),
                'maxEntries': sum(self.budgets.values()),
                'tiers': per_tier,
                'hits': self.hits,
                'negativeHits': self.negative_hits,
                'misses': self.misses,
                'hitRate': round(served / float(total), 3) if total else None,
                'evictions': self.evictions,
                'upstreamCalls': self.upstream_calls,
                'upstreamErrors': self.upstream_errors,
                'upstreamUnavailable': self.upstream_unavailable,
                'coalesced': self.coalesced,
            }
