"""Keeps upstream requests under ThePornDB's rate limit.

ThePornDB sits behind Cloudflare, which refuses a client's requests past
about 20 in 10 seconds (429, error 1015). Measured 2026-12-22 over 13 hours
and 8,422 requests: nearly every refusal began at the 21st request inside
10 seconds, and all four providers count together.

A request takes the next free place in the window and waits for it. The
time one incoming lookup may spend waiting is limited in total, not per
request, because a lookup can make several (search_scenes tries again with
words dropped) and whoever asked stops listening after a while. When the
next place is further off than that, the caller hears so at once instead
of waiting for nothing.
"""
import threading
import time
from collections import deque


class Pacer(object):
    def __init__(self, requests, seconds, clock=time.monotonic,
                 sleep=time.sleep):
        self.requests, self.seconds = requests, seconds
        self.clock, self.sleep = clock, sleep
        self._lock = threading.Lock()
        self._places = deque(maxlen=max(1, requests))
        self._held_until = 0.0
        self.waits = 0
        self.refused = 0
        self.held = 0

    def _next(self, now):
        """When a request asking now may go. Caller holds the lock."""
        at = max(now, self._held_until)
        if self._places:
            at = max(at, self._places[-1])  # places are given in order
        if len(self._places) == self.requests:
            at = max(at, self._places[0] + self.seconds)
        return at

    def take(self, budget):
        """Wait for a place. Returns the seconds waited, or None (at once)
        when the wait would be longer than `budget`."""
        if self.requests <= 0:
            return 0.0
        waited = 0.0
        while True:
            with self._lock:
                now = self.clock()
                at = self._next(now)
                if waited + (at - now) > budget:
                    self.refused += 1
                    return None
                self._places.append(at)
                if at > now:
                    self.waits += 1
            if at > now:
                self.sleep(at - now)
                waited += at - now
            with self._lock:
                if self.clock() >= self._held_until:
                    return waited
            # A refusal came in while this one waited: take a later place.

    def hold(self, seconds):
        """Upstream refused a request: nothing goes out for this long."""
        with self._lock:
            self._held_until = max(self._held_until, self.clock() + seconds)
            self.held += 1

    def next_in(self):
        """Seconds until a request asking now could go."""
        if self.requests <= 0:
            return 0.0
        with self._lock:
            now = self.clock()
            return self._next(now) - now

    def stats(self):
        return {'waits': self.waits, 'refused': self.refused,
                'upstreamRefusals': self.held}
