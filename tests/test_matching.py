"""Sure matches only, ids left on an item, outages, and odd requests."""
import os
import sys
import unittest
from unittest import mock

os.environ.setdefault('TPDB_API_KEY', 'test-key')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from tpdb_provider import create_app, matching, tpdb
from tpdb_provider import app as app_mod
from tpdb_provider.config import config


def row(n, title, date, site, *people):
    return {'id': n, 'title': title, 'date': date,
            'site': {'id': 1, 'name': site, 'short_name': site.replace(' ', '').lower()},
            'performers': [{'name': p} for p in people]}


RIGHT = row('right', 'A Walk in the Garden', '2021-05-04', 'Quiet Meadow', 'Jane Example')
SAME_DAY = row('same-day', 'Rainy Afternoon', '2021-05-04', 'Quiet Meadow', 'Ann Sample')
OTHER = row('other', 'Nothing Alike', '2009-01-01', 'Some Other Place', 'Bea Person')


class JudgeTests(unittest.TestCase):
    def sure(self, name, *rows, **hints):
        return [r['id'] for r, sure in
                matching.judge(rows, dict(hints, title=name)) if sure]

    def test_what_makes_a_scene_sure(self):
        for name in ('QuietMeadow 21 05 04 Jane Example A Walk in the Garden XXX 1080p',
                     'Quiet Meadow - 2021-05-04 - Jane Example',
                     'quietmeadow.21.05.04.a.walk.in.the.garden',
                     'Quiet Meadow - A Walk in the Garden',
                     'Jane Example - A Walk in the Garden',
                     'A Walk in the Garden [1080p]',
                     'QuietMeadow 21 05 05 Jane Example'):
            self.assertEqual(self.sure(name, OTHER, SAME_DAY, RIGHT)[:1], ['right'], name)

    def test_what_does_not(self):
        for name in ('Something Else Entirely', 'QuietMeadow 19 02 03 Cat Nobody Another Title',
                     'A Walk', 'Quiet Meadow', '21 05 04', u'\u7d93\u5178'):
            self.assertEqual(self.sure(name, RIGHT, SAME_DAY, OTHER), [], name)

    def test_two_scenes_of_one_site_on_one_day_need_more_than_that(self):
        name = 'QuietMeadow 21 05 04'
        self.assertEqual(self.sure(name, RIGHT, SAME_DAY), [])
        self.assertEqual(self.sure(name, RIGHT, OTHER), ['right'])

    def test_a_number_after_the_title_is_another_one(self):
        one = row('one', 'Garden Walks', '2015-01-01', 'Quiet Meadow')
        self.assertEqual(self.sure('Garden Walks 3', one), [])
        self.assertEqual(self.sure('Garden Walks (2015)', one), ['one'])
        self.assertEqual(self.sure('Garden Walks', one, year=1985), [])

    def test_full_length_names(self):
        film = row('film', 'Garden Walks of Jane, the', '2015-01-01', 'Quiet Meadow')
        for name in ('The Garden Walks of Jane (2015) cd2', 'The.Garden.Walks.of.Jane.XXX.DVDRip.XviD-GRP',
                     'The Garden Walks of Jane (2016) (1)'):
            self.assertEqual(self.sure(name, OTHER, film), ['film'], name)
        self.assertEqual(self.sure('Jane Example', row('p', 'Jane Example', '2015-01-01', 'X Site', 'Jane Example')), [])

    def test_a_name_is_whole_words(self):
        self.assertEqual(matching.run_end(['gangbang', 'x'], ['bang']), 0)
        self.assertEqual(matching.run_end(['brattysis', '20'], ['bratty', 'sis']), 1)
        self.assertEqual(matching.run_end(['bratty', 'sis'], ['brattysis']), 2)

    def test_scores_never_rise(self):
        judged = matching.judge([OTHER, SAME_DAY, RIGHT],
                                {'title': 'QuietMeadow 21 05 04 Jane Example'})
        scores = matching.scores(judged)
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual((judged[0][0]['id'], scores[0]), ('right', 100))
        self.assertTrue(all(s <= 75 for s in scores[1:]))


class RouteTests(unittest.TestCase):
    def setUp(self):
        tpdb.cache_clear()
        self.addCleanup(tpdb.cache_clear)
        self.c = create_app().test_client()

    def match(self, path='/scenes', rows=(), scene=None, **hints):
        with mock.patch.object(tpdb, 'search_scenes', return_value=list(rows)) as self.search, \
                mock.patch.object(tpdb, 'search_sites', return_value=list(rows)), \
                mock.patch.object(tpdb, 'get_site', return_value={'id': 7, 'name': 'By Guid'}), \
                mock.patch.object(tpdb, 'get_scene', return_value=scene):
            r = self.c.post(path + '/library/metadata/matches', json=dict({'type': 1}, **hints))
        self.assertEqual(r.status_code, 200)
        return [(m['ratingKey'], m['score']) for m in r.get_json()['MediaContainer']['Metadata']]

    def test_a_guess_is_for_fix_match_only(self):
        self.assertEqual(self.match(rows=[OTHER], title='Not In There'), [])
        self.assertEqual(self.match(rows=[OTHER], title='Not In There', manual=1), [('other', 75)])
        with mock.patch.object(config, 'sure_only', False):
            self.assertEqual(self.match(rows=[OTHER], title='Not In There'), [('other', 75)])

    def test_a_windows_path(self):
        found = self.match(rows=[RIGHT], title='x',
                           filename='Quiet Meadow [Scenes]\\Quiet Meadow - 2021-05-04 - Jane Example.mp4')
        self.assertEqual(found, [('right', 100)])
        self.assertEqual(self.search.call_args[0][0], 'Quiet Meadow - 2021-05-04 - Jane Example')

    def guid(self, scene):
        return '%s://movie/%s' % (config.identifier, scene['id'])

    def test_an_id_left_from_a_wrong_match(self):
        name = 'QuietMeadow 21 05 04 Jane Example'
        self.assertEqual(self.match(rows=[RIGHT], scene=OTHER, title=name, guid=self.guid(OTHER)),
                         [('right', 100)])
        self.assertEqual(self.match(rows=[], scene=OTHER, title=name, guid=self.guid(OTHER)), [])
        self.assertEqual(self.match(rows=[], scene=RIGHT, title=name, guid=self.guid(RIGHT)),
                         [('right', 100)])

    def test_a_hand_picked_scene_with_an_odd_name_stays(self):
        self.assertEqual(self.match(rows=[SAME_DAY], scene=RIGHT, title='clip0001', guid=self.guid(RIGHT)),
                         [('right', 100)])

    def test_fix_match_still_lists_others(self):
        self.assertEqual(self.match(rows=[SAME_DAY], scene=RIGHT, title='clip0001', manual=1,
                                    guid=self.guid(RIGHT)), [('same-day', 75), ('right', 75)])

    def test_an_id_in_the_name_is_trusted(self):
        self.assertEqual(self.match(scene=OTHER, title='QuietMeadow 21 05 04 [TPDBID=other]'),
                         [('other', 100)])

    def test_tv_shows_and_seasons_need_the_site_by_name(self):
        sites = [{'id': 5, 'name': 'Quiet Meadow', 'short_name': 'quietmeadow'}, {'id': 6, 'name': 'Else'}]
        self.assertEqual(self.match('/tv', sites, type=2, title='QuietMeadow'), [('show-5', 99)])
        self.assertEqual(self.match('/tv', sites, type=2, title='Loud Meadow'), [])
        self.assertEqual(self.match('/tv', sites, type=3, parentTitle='Loud Meadow', index=2021), [])
        self.assertEqual(self.match('/tv', sites, type=3, parentTitle='Quiet Meadow', index=2021),
                         [('season-5-2021', 100)])

    def test_tv_season_follows_the_shows_guid(self):
        self.assertEqual(self.match('/tv', [], type=3, parentTitle='Odd Folder', index=2021,
                                    parentGuid='%s://show/show-7' % config.tv_identifier),
                         [('season-7-2021', 100)])

    def test_a_body_that_is_not_an_object(self):
        for path in ('/scenes', '/movies', '/tv'):
            for body in ('"x"', '[1]', '5', 'true', 'null', '{'):
                r = self.c.post(path + '/library/metadata/matches', data=body,
                                content_type='application/json')
                self.assertEqual(r.status_code, 200, (path, body))

    def test_identifiers_are_checked(self):
        self.assertEqual(app_mod.identifier_problems(), [])
        with mock.patch.object(app_mod.config, 'identifier', 'bogus'):
            self.assertIn('TPDB_IDENTIFIER', app_mod.identifier_problems()[0])
        with mock.patch.object(app_mod.config, 'identifier', config.tv_identifier):
            self.assertIn('are the same', app_mod.identifier_problems()[0])


class OutageTests(unittest.TestCase):
    def setUp(self):
        tpdb.cache_clear()
        self.addCleanup(tpdb.cache_clear)
        self.now, self.calls, self.answer = 1000.0, 0, None
        for p in (mock.patch.object(tpdb.time, 'monotonic', lambda: self.now),
                  mock.patch.object(tpdb.time, 'sleep', self.wait),
                  mock.patch.object(tpdb._pacer, 'requests', 0),
                  mock.patch.object(tpdb, '_get_session', lambda: self)):
            p.start()
            self.addCleanup(p.stop)
        self.c = create_app().test_client()

    def wait(self, seconds):
        self.now += seconds

    def get(self, url, **kw):
        self.calls += 1
        if self.answer:
            return self.answer
        self.now += kw['timeout']
        raise tpdb.requests.ReadTimeout('slow')

    def ask(self, n):
        return self.c.post('/scenes/library/metadata/matches', json={'type': 1, 'title': 'Some name %d' % n})

    def test_one_timeout_then_at_once_then_again(self):
        self.assertEqual(self.ask(1).status_code, 503)
        self.assertEqual((self.calls, self.now), (1, 1030.0))
        r = self.ask(2)
        self.assertEqual((r.status_code, self.calls, self.now), (503, 1, 1030.0))
        self.assertTrue(1 <= int(r.headers['Retry-After']) <= 31)
        self.now += tpdb.DOWN_SECONDS + 1
        self.answer = mock.Mock(status_code=200, ok=True, json=lambda: {'data': []})
        self.assertEqual((self.ask(3).status_code, self.calls > 1), (200, True))
        self.assertEqual(tpdb.down_for(), 0)

    def test_one_slow_request_among_answered_ones_is_no_outage(self):
        def get(url, **kw):
            self.now += kw['timeout']
            tpdb._health['answered'] = self.now - 5
            raise tpdb.requests.ReadTimeout('slow')
        with mock.patch.object(tpdb, '_get_session', lambda: mock.Mock(get=get)):
            self.assertEqual(self.ask(1).status_code, 503)
        self.assertEqual(tpdb.down_for(), 0)


class BracketTests(unittest.TestCase):
    def test_brackets_come_off_as_before(self):
        strip = lambda t: ' '.join(matching.BRACKETS_RE.sub(' ', t).split())
        self.assertEqual(strip('A Walk [1080p] (2021) {x} in the Garden'),
                         'A Walk in the Garden')
        self.assertEqual(strip('Title [a] [b]'), 'Title')
        self.assertEqual(strip('Title [open'), 'Title [open')

    def test_a_name_of_open_brackets_costs_nothing(self):
        import time
        for ch in '[({':
            began = time.monotonic()
            matching.Name({'title': ch * 200000})
            self.assertLess(time.monotonic() - began, 2, ch)


if __name__ == '__main__':
    unittest.main()
