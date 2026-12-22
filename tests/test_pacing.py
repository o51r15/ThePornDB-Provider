"""Upstream requests stay under ThePornDB's rate limit (pacing.py)."""
import os
import sys
import threading
import unittest
from unittest import mock

os.environ.setdefault('TPDB_API_KEY', 'test-key')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from tpdb_provider import create_app, tpdb
from tpdb_provider.pacing import Pacer


class Clock(object):
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Reply(object):
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body = status, body
        self.ok = status < 400
        self.headers = headers or {}
        self.text = ''

    def json(self):
        return self._body


def pacer(clock, requests=18, seconds=10):
    return Pacer(requests, seconds, clock=clock, sleep=clock.sleep)


class PacerTest(unittest.TestCase):
    def test_never_more_than_the_limit_in_any_window(self):
        clock = Clock()
        p, sent = pacer(clock), []
        for i in range(100):
            self.assertIsNotNone(p.take(1000))
            sent.append(clock.now)
            clock.now += (i % 7) * 0.05
        for t in sent:
            self.assertLessEqual(sum(1 for x in sent if t - 10 < x <= t), 18)

    def test_a_short_burst_goes_straight_through(self):
        clock = Clock()
        p = pacer(clock)
        self.assertEqual([p.take(12) for _ in range(18)], [0.0] * 18)
        self.assertAlmostEqual(p.take(12), 10.0)

    def test_refused_at_once_when_the_wait_is_too_long(self):
        clock = Clock()
        p = pacer(clock)
        for _ in range(18):
            p.take(12)
        before = clock.now
        self.assertIsNone(p.take(5))
        self.assertEqual(clock.now, before)  # no time spent on it
        self.assertAlmostEqual(p.take(12), 10.0)  # and no place used up

    def test_a_refusal_holds_everything_back(self):
        clock = Clock()
        p = pacer(clock)
        p.hold(10)
        self.assertIsNone(p.take(5))
        self.assertAlmostEqual(p.take(12), 10.0)

    def test_a_refusal_reaches_one_already_waiting(self):
        clock = Clock()
        p = pacer(clock, requests=1)
        p.take(0)

        def sleep(seconds):
            clock.now += seconds
            if not p.held:
                p.hold(5)
        p.sleep = sleep
        self.assertGreaterEqual(p.take(60), 15.0)

    def test_zero_turns_it_off(self):
        p = pacer(Clock(), requests=0)
        self.assertEqual([p.take(0) for _ in range(500)], [0.0] * 500)

    def test_threads_share_one_limit(self):
        p = Pacer(5, 0.4)
        import time
        sent, lock = [], threading.Lock()

        def go():
            p.take(30)
            with lock:
                sent.append(time.monotonic())
        threads = [threading.Thread(target=go) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        sent.sort()
        self.assertGreaterEqual(sent[-1] - sent[0], 3 * 0.4 - 0.1)


class LookupTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.app = create_app().test_client()
        for target, value in ((tpdb, pacer(self.clock)),):
            patch = mock.patch.object(target, '_pacer', value)
            patch.start()
            self.addCleanup(patch.stop)
        tpdb.cache_clear()
        self.calls = []

    def upstream(self, *replies):
        replies = list(replies)

        def get(url, **kw):
            self.calls.append(self.clock.now)
            return replies.pop(0) if len(replies) > 1 else replies[0]
        session = mock.Mock(get=get)
        patch = mock.patch.object(tpdb, '_get_session', return_value=session)
        patch.start()
        self.addCleanup(patch.stop)

    def match(self, title):
        return self.app.post('/scenes/library/metadata/matches', json={'type': 1, 'title': title})

    def test_a_429_is_waited_out_and_asked_again(self):
        self.upstream(Reply(429, headers={'Retry-After': '7'}), Reply(200, {'data': []}))
        self.assertEqual(self.match('One Two').status_code, 200)
        self.assertEqual(len(self.calls), 2)
        self.assertAlmostEqual(self.calls[1] - self.calls[0], 7.0)

    def test_one_lookup_waits_only_so_long_in_all(self):
        # Four requests (words dropped), each of which would wait in turn.
        self.upstream(Reply(200, {'data': []}))
        with mock.patch.object(tpdb, '_pacer', pacer(self.clock, requests=1, seconds=5)):
            start = self.clock.now
            r = self.match('Some Long Release Name Here')
        self.assertEqual(r.status_code, 503)  # never an empty answer
        self.assertLessEqual(self.clock.now - start, tpdb.config.rate_wait)
        self.assertEqual(len(self.calls), 3)
        self.assertLessEqual(int(r.headers['Retry-After']), 10)
        self.match('Other Name')  # a new lookup starts its own count
        self.assertGreater(len(self.calls), 3)

    def test_a_dead_key_still_fails_at_once(self):
        self.upstream(Reply(401))
        r = self.match('One Two')
        self.assertEqual((r.status_code, r.headers['Retry-After']), (503, '300'))
        self.assertEqual(len(self.calls), 1)

    def test_health_shows_it(self):
        self.assertEqual(set(self.app.get('/health').get_json()['cache']['pacing']),
                         {'waits', 'refused', 'upstreamRefusals'})


if __name__ == '__main__':
    unittest.main()
