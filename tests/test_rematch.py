import io, os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))

import rematch_unmatched as rm


class FakePlex(object):
    """Enough of Plex to drive the repair tool without a server."""

    def __init__(self, sections, items, matches):
        self._sections = sections
        self._items = items
        self._matches = matches
        self.applied = []

    def sections(self):
        return self._sections

    def items(self, key):
        return iter(self._items.get(key, []))

    def matches(self, rating_key):
        return self._matches.get(rating_key, [])

    def apply_match(self, rating_key, guid, name):
        self.applied.append((rating_key, guid, name))
        return {}


def movie(rating_key, title, guid, path='/x/y.mp4'):
    return {'ratingKey': rating_key, 'title': title, 'guid': guid,
            'Media': [{'Part': [{'file': path}]}]}


SECTIONS = [{'key': '30', 'title': 'XXX Scenes',
             'agent': 'tv.plex.agents.custom.theporndb.scenes'},
            {'key': '99', 'title': 'Home Videos',
             'agent': 'tv.plex.agents.media.movie'}]


class UnmatchedDetectionTests(unittest.TestCase):
    def test_local_stubs_are_unmatched(self):
        self.assertTrue(rm.is_unmatched('local://12345'))

    def test_a_blank_guid_is_unmatched(self):
        self.assertTrue(rm.is_unmatched(''))
        self.assertTrue(rm.is_unmatched(None))

    def test_a_real_guid_is_matched(self):
        self.assertFalse(
            rm.is_unmatched('tv.plex.agents.custom.theporndb.scenes://movie/abc'))


class PickTests(unittest.TestCase):
    """Binding the wrong scene is worse than leaving a visible stub."""

    def test_a_clear_winner_is_chosen(self):
        rows = [{'guid': 'g1', 'name': 'A', 'score': 100},
                {'guid': 'g2', 'name': 'B', 'score': 60}]
        best, reason = rm.pick(rows, 85, 5)
        self.assertEqual(best['guid'], 'g1')
        self.assertEqual(reason, '')

    def test_a_close_call_is_refused(self):
        rows = [{'guid': 'g1', 'name': 'A', 'score': 92},
                {'guid': 'g2', 'name': 'B', 'score': 90}]
        best, reason = rm.pick(rows, 85, 5)
        self.assertIsNone(best)
        self.assertIn('too close', reason)

    def test_a_low_score_is_refused(self):
        best, reason = rm.pick([{'guid': 'g1', 'score': 40}], 85, 5)
        self.assertIsNone(best)
        self.assertIn('below', reason)

    def test_no_candidates_is_refused(self):
        best, reason = rm.pick([], 85, 5)
        self.assertIsNone(best)

    def test_a_candidate_without_a_guid_is_refused(self):
        best, reason = rm.pick([{'name': 'A', 'score': 100}], 85, 5)
        self.assertIsNone(best)


class ScanTests(unittest.TestCase):
    def _plex(self):
        return FakePlex(
            SECTIONS,
            {'30': [movie('1', 'Stub One', 'local://1'),
                    movie('2', 'Real', 'tv.plex.agents.custom.theporndb.scenes://movie/x'),
                    movie('3', 'Stub Two', 'local://3')],
             '99': [movie('9', 'Holiday', 'local://9')]},
            {})

    def test_only_our_agent_is_scanned(self):
        result = rm.scan(self._plex(), rm.DEFAULT_AGENT, out=io.StringIO())
        self.assertEqual(result.sections, ['XXX Scenes'])
        self.assertEqual(result.checked, 3)

    def test_stubs_are_found_and_matched_items_are_not(self):
        result = rm.scan(self._plex(), rm.DEFAULT_AGENT, out=io.StringIO())
        self.assertEqual(sorted(i['ratingKey'] for i in result.unmatched),
                         ['1', '3'])

    def test_a_named_library_overrides_the_agent_filter(self):
        result = rm.scan(self._plex(), rm.DEFAULT_AGENT,
                         names=['Home Videos'], out=io.StringIO())
        self.assertEqual(result.sections, ['Home Videos'])


class RepairTests(unittest.TestCase):
    def _plex(self):
        return FakePlex(
            SECTIONS,
            {'30': [movie('1', 'Stub One', 'local://1'),
                    movie('3', 'Stub Two', 'local://3')]},
            {'1': [{'guid': 'g-one', 'name': 'Scene One', 'score': 100}],
             '3': [{'guid': 'g-a', 'name': 'A', 'score': 90},
                   {'guid': 'g-b', 'name': 'B', 'score': 89}]})

    def test_a_dry_run_changes_nothing(self):
        plex = self._plex()
        result = rm.scan(plex, rm.DEFAULT_AGENT, out=io.StringIO())
        rm.repair(plex, result, apply=False, pause=0, out=io.StringIO())
        self.assertEqual(plex.applied, [])
        self.assertTrue(all(r.get('dry_run') for r in result.applied))

    def test_apply_rematches_only_the_clear_one(self):
        plex = self._plex()
        result = rm.scan(plex, rm.DEFAULT_AGENT, out=io.StringIO())
        rm.repair(plex, result, apply=True, pause=0, out=io.StringIO())
        self.assertEqual(plex.applied, [('1', 'g-one', 'Scene One')])
        self.assertEqual([r['ratingKey'] for r in result.skipped], ['3'])

    def test_a_failing_apply_is_reported_not_raised(self):
        plex = self._plex()

        def boom(*a, **k):
            raise RuntimeError('plex said no')
        plex.apply_match = boom
        result = rm.scan(plex, rm.DEFAULT_AGENT, out=io.StringIO())
        rm.repair(plex, result, apply=True, pause=0, out=io.StringIO())
        self.assertEqual(len(result.failed), 1)
        self.assertIn('plex said no', result.failed[0]['reason'])

    def test_limit_stops_early(self):
        plex = self._plex()
        result = rm.scan(plex, rm.DEFAULT_AGENT, out=io.StringIO())
        rm.repair(plex, result, apply=True, limit=1, pause=0, out=io.StringIO())
        self.assertEqual(len(plex.applied), 1)


class ReportTests(unittest.TestCase):
    def test_it_says_nothing_changed_on_a_dry_run(self):
        plex = FakePlex(SECTIONS,
                        {'30': [movie('1', 'Stub', 'local://1')]},
                        {'1': [{'guid': 'g', 'name': 'N', 'score': 100}]})
        buf = io.StringIO()
        result = rm.scan(plex, rm.DEFAULT_AGENT, out=buf)
        rm.repair(plex, result, apply=False, pause=0, out=buf)
        rm.report(result, apply=False, out=buf)
        self.assertIn('Nothing was changed', buf.getvalue())

    def test_no_libraries_is_an_error_code(self):
        buf = io.StringIO()
        result = rm.scan(FakePlex([], {}, {}), rm.DEFAULT_AGENT, out=buf)
        self.assertEqual(rm.report(result, apply=False, out=buf), 1)

    def test_main_refuses_without_a_token(self):
        buf = io.StringIO()
        os.environ.pop('PLEX_TOKEN', None)
        self.assertEqual(rm.main(['--plex', 'http://x'], out=buf), 2)
        self.assertIn('No Plex token', buf.getvalue())


if __name__ == '__main__':
    unittest.main(verbosity=2)
