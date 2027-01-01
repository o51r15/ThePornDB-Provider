import importlib, json, os, sys, time, unittest
from unittest import mock

os.environ.update({
    'TPDB_API_KEY': 'test-key',
    'TPDB_CACHE_TTL': '0',
    'TPDB_COLLECTIONS_FROM_TAGS': 'true',
    'TPDB_COLLECTION_SITE_PREFIX': 'Site: ',
})
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from tpdb_provider import create_app
from tpdb_provider import app
from tpdb_provider import tpdb, mapping
from tpdb_provider import config as config_mod

SCENE = {
    'id': '0a1b2c3d-4e5f-6789-abcd-ef0123456789',
    'title': 'The Test Scene',
    'description': 'A description.',
    'date': '2023-04-05 00:00:00',
    'duration': 1800,
    'site': {'id': 10, 'name': 'TestSite', 'network_id': 20, 'parent_id': 30,
             'network': {'name': 'TestNetwork'}},
    'tags': [{'name': 'Tag A'}, {'name': 'Tag B'}],
    'performers': [
        {'name': 'Stage Name', 'face': 'http://img/face1.jpg',
         'parent': {'name': 'Real Name', 'face': 'http://img/face2.jpg'}},
        {'name': 'Solo Performer', 'face': 'http://img/face3.jpg'},
    ],
    'posters': {'large': 'http://img/poster.jpg'},
    'background': {'full': 'http://img/bg.jpg'},
    'trailer': 'http://video/trailer.mp4',
}

SEARCH = [dict(SCENE, id='id-%d' % i, title='Result %d' % i) for i in range(5)]


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app().test_client()

    def test_manifest(self):
        r = self.app.get('/scenes')
        self.assertEqual(r.status_code, 200)
        mp = r.get_json()['MediaProvider']
        self.assertTrue(mp['identifier'].startswith('tv.plex.agents.custom.'))
        self.assertEqual(mp['Types'][0]['type'], 1)
        feats = {f['type']: f['key'] for f in mp['Feature']}
        self.assertEqual(feats['metadata'], '/library/metadata')
        self.assertEqual(feats['match'], '/library/metadata/matches')
        self.assertRegex(mp['identifier'].split('tv.plex.agents.custom.')[1],
                         r'^[a-zA-Z0-9.]+$')

    def test_matches_by_title(self):
        with mock.patch.object(tpdb, 'search_scenes', return_value=SEARCH) as m:
            r = self.app.post('/scenes/library/metadata/matches',
                              json={'type': 1, 'title': 'Result 1', 'year': 2023, 'manual': 1})
        self.assertEqual(r.status_code, 200)
        mc = r.get_json()['MediaContainer']
        self.assertEqual(mc['size'], 5)
        first = mc['Metadata'][0]
        self.assertEqual(first['guid'],
                         '%s://movie/%s' % (mapping.config.identifier, first['ratingKey']))
        self.assertEqual(first['key'], '/library/metadata/' + first['ratingKey'])
        self.assertEqual(first['type'], 'movie')
        self.assertRegex(first['ratingKey'], r'^[A-Za-z0-9_-]+$')
        self.assertEqual(m.call_args[0][0], 'Result 1 2023')
        scores = [i['score'] for i in mc['Metadata']]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_matches_by_filename(self):
        with mock.patch.object(tpdb, 'search_scenes', return_value=SEARCH) as m:
            self.app.post('/scenes/library/metadata/matches',
                          json={'type': 1,
                                'filename': '/media/x/TestSite 2023-04-05 The Test Scene.mp4'})
        self.assertEqual(m.call_args[0][0], 'TestSite 2023-04-05 The Test Scene')

    def test_matches_by_embedded_id(self):
        with mock.patch.object(tpdb, 'get_scene', return_value=SCENE) as m:
            r = self.app.post('/scenes/library/metadata/matches',
                              json={'type': 1,
                                    'filename': 'Whatever [TPDBID=abc-123].mp4'})
        self.assertEqual(m.call_args[0][0], 'abc-123')
        mc = r.get_json()['MediaContainer']
        self.assertEqual(mc['size'], 1)
        self.assertEqual(mc['Metadata'][0]['score'], 100)

    def test_matches_wrong_type(self):
        r = self.app.post('/scenes/library/metadata/matches', json={'type': 2, 'title': 'x'})
        self.assertEqual(r.get_json()['MediaContainer']['size'], 0)

    def test_matches_pagination(self):
        with mock.patch.object(tpdb, 'search_scenes', return_value=SEARCH):
            r = self.app.post('/scenes/library/metadata/matches',
                              json={'type': 1, 'title': 'x', 'manual': 1},
                              headers={'X-Plex-Container-Start': '2',
                                       'X-Plex-Container-Size': '2'})
        mc = r.get_json()['MediaContainer']
        self.assertEqual((mc['offset'], mc['size'], mc['totalSize']), (2, 2, 5))

    def test_metadata(self):
        with mock.patch.object(tpdb, 'get_scene', return_value=SCENE), \
             mock.patch.object(tpdb, 'get_site', return_value={'name': 'TestParent'}):
            r = self.app.get('/scenes/library/metadata/' + SCENE['id'])
        self.assertEqual(r.status_code, 200)
        item = r.get_json()['MediaContainer']['Metadata'][0]
        self.assertEqual(item['title'], 'The Test Scene')
        self.assertEqual(item['studio'], 'TestSite')
        self.assertEqual(item['contentRating'], 'XXX')
        self.assertEqual(item['originallyAvailableAt'], '2023-04-05')
        self.assertEqual(item['year'], 2023)
        self.assertEqual(item['duration'], 1800000)
        self.assertEqual([g['tag'] for g in item['Genre']], ['Tag A', 'Tag B'])
        roles = item['Role']
        self.assertEqual(roles[0]['tag'], 'Real Name')
        self.assertEqual(roles[0]['role'], 'Stage Name')
        self.assertEqual(roles[0]['thumb'], 'http://img/face2.jpg')
        self.assertEqual(roles[0]['order'], 1)
        self.assertEqual(roles[1]['tag'], 'Solo Performer')
        cols = [c['tag'] for c in item['Collection']]
        self.assertIn('Site: TestSite', cols)
        self.assertIn('TestParent', cols)
        self.assertIn('TestNetwork', cols)
        self.assertIn('Tag A', cols)
        types = {i['type']: i['url'] for i in item['Image']}
        self.assertEqual(types['coverPoster'], 'http://img/poster.jpg')
        self.assertEqual(types['background'], 'http://img/bg.jpg')
        self.assertEqual(item['Extras']['Metadata'][0]['url'], 'http://video/trailer.mp4')

    def test_metadata_404(self):
        with mock.patch.object(tpdb, 'get_scene', return_value=None):
            r = self.app.get('/scenes/library/metadata/nope')
        self.assertEqual(r.status_code, 404)

    def test_metadata_sparse_payload(self):
        sparse = {'id': 99, 'title': 'Bare'}
        with mock.patch.object(tpdb, 'get_scene', return_value=sparse):
            r = self.app.get('/scenes/library/metadata/99')
        item = r.get_json()['MediaContainer']['Metadata'][0]
        self.assertEqual(item['title'], 'Bare')
        self.assertNotIn('Role', item)
        self.assertNotIn('duration', item)

    def test_images_and_children(self):
        with mock.patch.object(tpdb, 'get_scene', return_value=SCENE), \
             mock.patch.object(tpdb, 'get_site', return_value=None):
            r = self.app.get('/scenes/library/metadata/x/images')
            c = self.app.get('/scenes/library/metadata/x/children')
        self.assertEqual(r.get_json()['MediaContainer']['size'], 2)
        self.assertEqual(c.get_json()['MediaContainer']['totalSize'], 0)

    def test_custom_title_and_cleanup(self):
        cfg = mapping.config
        old = (cfg.custom_title_enable, cfg.cleanup_enable, cfg.cleanup_regex)
        cfg.custom_title_enable = True
        cfg.cleanup_enable = True
        cfg.cleanup_regex = r'\[.*?\],\(.*?\)'
        try:
            self.assertEqual(mapping.cleanup_title('Site (1080p) [XXX] Title'),
                             'Site Title')
            with mock.patch.object(tpdb, 'get_scene', return_value=SCENE), \
                 mock.patch.object(tpdb, 'get_site', return_value=None):
                r = self.app.get('/scenes/library/metadata/x')
            title = r.get_json()['MediaContainer']['Metadata'][0]['title']
            self.assertIn('Real Name, Solo Performer', title)
            self.assertIn('The Test Scene', title)
        finally:
            (cfg.custom_title_enable, cfg.cleanup_enable, cfg.cleanup_regex) = old

    def test_levenshtein_and_health(self):
        self.assertEqual(mapping.levenshtein('kitten', 'sitting'), 3)
        self.assertEqual(mapping.levenshtein('', 'abc'), 3)
        self.assertEqual(self.app.get('/health').get_json()['status'], 'ok')

class HashTest(unittest.TestCase):
    """Regression: Plex puts its own hash in every match request. Forwarding it
    made TPDB reject the whole call with
    422 {"message":"The hash must be valid hash."} - 4222 times in one scan,
    so every single file came back unmatched."""

    def setUp(self):
        self.app = create_app().test_client()

    def _hash_sent(self, payload, oshash_enable=False):
        seen = {}
        def fake(path, params=None, tier=None):
            seen.update(params or {})
            return {'data': []}
        old = tpdb.config.oshash_enable
        tpdb.config.oshash_enable = oshash_enable
        try:
            with mock.patch.object(tpdb, 'get_json', side_effect=fake):
                self.app.post('/scenes/library/metadata/matches', json=payload)
        finally:
            tpdb.config.oshash_enable = old
        return seen

    def test_plex_hash_is_never_forwarded_by_default(self):
        sent = self._hash_sent({'type': 1, 'title': 'Some Scene Title',
                                'hash': '5d7768244de0ee001fcc7fed'})
        self.assertNotIn('hash', sent)

    def test_junk_hash_rejected_even_when_enabled(self):
        for bad in ('abc123', '', 'not-a-hash', '5d7768244de0ee001fcc7fed'):
            sent = self._hash_sent({'type': 1, 'title': 'Some Scene Title',
                                    'hash': bad},
                                   oshash_enable=True)
            self.assertNotIn('hash', sent, 'forwarded bad hash %r' % bad)

    def test_real_oshash_forwarded_when_enabled(self):
        sent = self._hash_sent({'type': 1, 'title': 'Some Scene Title',
                                'hash': '8e245d9679d31e12'}, oshash_enable=True)
        self.assertEqual(sent.get('hash'), '8e245d9679d31e12')

    def test_real_oshash_still_suppressed_when_disabled(self):
        sent = self._hash_sent({'type': 1, 'title': 'Some Scene Title',
                                'hash': '8e245d9679d31e12'})
        self.assertNotIn('hash', sent)

class MoviesProviderTest(unittest.TestCase):
    """The bundle shipped Scenes, Movies and JAV as three copies of one agent
    differing only in the upstream path. Same factory here - so the thing worth
    testing is that each provider hits its own TPDB collection and stamps its
    own identifier."""

    def setUp(self):
        self.app = create_app().test_client()

    def _kind_used(self, prefix):
        seen = {}
        def fake(path, params=None, tier=None):
            seen['path'] = path
            return {'data': []}
        with mock.patch.object(tpdb, 'get_json', side_effect=fake):
            self.app.post(prefix + '/library/metadata/matches',
                          json={'type': 1, 'title': 'anything'})
        return seen.get('path')

    def test_each_provider_queries_its_own_collection(self):
        self.assertEqual(self._kind_used('/scenes'), '/scenes')
        self.assertEqual(self._kind_used('/movies'), '/movies')

    def test_movies_manifest_is_its_own_provider(self):
        scenes = self.app.get('/scenes').get_json()['MediaProvider']
        movies = self.app.get('/movies').get_json()['MediaProvider']
        self.assertNotEqual(scenes['identifier'], movies['identifier'])
        self.assertTrue(movies['identifier'].startswith('tv.plex.agents.custom.'))
        self.assertEqual(movies['title'], 'ThePornDB Movies')
        self.assertEqual(movies['Types'][0]['type'], 1)
        self.assertEqual(movies['Types'][0]['Scheme'][0]['scheme'],
                         movies['identifier'])

    def test_movie_guids_carry_the_movies_identifier(self):
        movie = {'id': 'mv-1', 'title': 'Some Feature', 'date': '2014-05-06',
                 'description': 'd', 'duration': 7200,
                 'site': {'id': 1, 'name': 'Studio'},
                 'performers': [], 'tags': [],
                 'posters': {'large': 'http://img/p.jpg'},
                 'background': {'full': 'http://img/b.jpg'}}
        with mock.patch.object(tpdb, 'get_scene', return_value=movie):
            m = self.app.get('/movies/library/metadata/mv-1').get_json()
        item = m['MediaContainer']['Metadata'][0]
        self.assertTrue(item['guid'].startswith(
            'tv.plex.agents.custom.theporndb.movies://movie/'))
        self.assertEqual(m['MediaContainer']['identifier'],
                         'tv.plex.agents.custom.theporndb.movies')
        self.assertEqual(item['title'], 'Some Feature')
        self.assertEqual(item['duration'], 7200000)

    def test_movies_metadata_fetch_uses_movies_path(self):
        seen = {}
        def fake(path, params=None, tier=None):
            seen['path'] = path
            return {'data': {'id': 'x', 'title': 't'}}
        with mock.patch.object(tpdb, 'get_json', side_effect=fake):
            self.app.get('/movies/library/metadata/x')
        self.assertEqual(seen['path'], '/movies/x')

    def test_jav_is_off_by_default(self):
        self.assertEqual(self.app.get('/jav').status_code, 404)

    def test_health_lists_the_live_providers(self):
        providers = self.app.get('/health').get_json()['providers']
        self.assertEqual(providers.get('scenes'), '/scenes')
        self.assertEqual(providers.get('movies'), '/movies')
        self.assertEqual(providers.get('tv'), '/tv')
        self.assertNotIn('jav', providers)


class MalformedUpstreamTests(unittest.TestCase):
    """One bad record must not take down the whole response.

    mapping runs inside a comprehension over every search result, so an
    unguarded type error discarded the entire match rather than one
    candidate. Same for the metadata route.
    """

    def test_non_string_date_does_not_raise(self):
        for bad in (1680652800, {'y': 2023}, ['2019-01-01'], 20190405):
            scene = {'id': '1', 'title': 'T', 'date': bad}
            item = mapping.to_match(scene, 'q', 0)
            self.assertEqual(item['ratingKey'], '1')
            self.assertNotIn('originallyAvailableAt', item)
            self.assertNotIn('year', item)
            meta = mapping.to_metadata(scene)
            self.assertNotIn('originallyAvailableAt', meta)

    def test_good_date_still_maps(self):
        item = mapping.to_match({'id': '1', 'title': 'T',
                                 'date': '2019-01-25'}, 'q', 0)
        self.assertEqual(item['originallyAvailableAt'], '2019-01-25')
        self.assertEqual(item['year'], 2019)

    def test_extract_id_tolerates_non_strings(self):
        for bad in (12345, ['a'], {'k': 'v'}, None):
            self.assertIsNone(mapping.extract_id(bad))
        self.assertEqual(
            mapping.extract_id('Scene [TPDBID=abc-123].mkv'), 'abc-123')

    def test_build_query_tolerates_non_string_filename(self):
        for bad in (12345, ['/a/b.mp4'], {'p': 'x'}):
            mapping.build_query({'filename': bad})      # must not raise
        self.assertEqual(
            mapping.build_query({'filename': '/x/Site - Title.mkv'}),
            'Site - Title')

    def test_match_survives_one_bad_record_among_good_ones(self):
        results = [
            {'id': 'a', 'title': 'Good A', 'date': '2019-01-01'},
            {'id': 'b', 'title': 'Bad', 'date': 20190405},
            {'id': 'c', 'title': 'Good C', 'date': '2019-02-02'},
        ]
        with mock.patch.object(tpdb, 'search_scenes', return_value=results):
            resp = self.app.post('/scenes/library/metadata/matches',
                                 json={'type': 1, 'title': 'Good', 'manual': 1})
        self.assertEqual(resp.status_code, 200)
        keys = [m['ratingKey']
                for m in resp.get_json()['MediaContainer']['Metadata']]
        self.assertEqual(sorted(keys), ['a', 'b', 'c'])

    def setUp(self):
        self.app = app.create_app().test_client()


class MatchPagingTests(unittest.TestCase):
    """Paging must survive the automatic-match cap.

    The cap was applied with the page size and then sliced again, so page
    two of any match was empty and totalSize reported the truncated count.
    """

    def setUp(self):
        os.environ['TPDB_MAX_RESULTS'] = '50'
        importlib.reload(config_mod)
        importlib.reload(mapping)
        importlib.reload(app)
        self.app = app.create_app().test_client()
        self.results = [{'id': 'r%02d' % i, 'title': 'Scene %02d' % i,
                         'date': '2019-01-01'} for i in range(50)]

    def tearDown(self):
        os.environ.pop('TPDB_MAX_RESULTS', None)
        importlib.reload(config_mod)
        importlib.reload(mapping)
        importlib.reload(app)

    def _page(self, start, size):
        with mock.patch.object(tpdb, 'search_scenes', return_value=self.results):
            resp = self.app.post(
                '/scenes/library/metadata/matches'
                '?X-Plex-Container-Start=%d&X-Plex-Container-Size=%d' % (start, size),
                json={'type': 1, 'title': 'Scene', 'manual': 1})
        return resp.get_json()['MediaContainer']

    def test_later_pages_are_not_empty(self):
        first = self._page(0, 5)
        second = self._page(5, 5)
        third = self._page(10, 5)
        self.assertEqual(first['size'], 5)
        self.assertEqual(second['size'], 5, 'page two came back empty')
        self.assertEqual(third['size'], 5)

    def test_total_size_is_the_real_total(self):
        for start in (0, 5, 10):
            self.assertEqual(self._page(start, 5)['totalSize'], 50)

    def test_pages_do_not_overlap_and_cover_the_set(self):
        seen = []
        for start in range(0, 50, 10):
            seen += [m['ratingKey'] for m in self._page(start, 10)['Metadata']]
        self.assertEqual(len(seen), 50)
        self.assertEqual(len(set(seen)), 50)

    def test_offset_is_echoed(self):
        self.assertEqual(self._page(5, 5)['offset'], 5)


class CacheBoundsTests(unittest.TestCase):
    """The response cache must stay bounded.

    It was a plain dict that only dropped an entry when that same key was
    read again after expiry, so anything fetched once and never re-read
    was held for the life of the process.
    """

    def setUp(self):
        os.environ['TPDB_CACHE_TTL'] = '3600'
        os.environ['TPDB_CACHE_MAX_ENTRIES'] = '100'
        importlib.reload(config_mod)
        importlib.reload(tpdb)

    def tearDown(self):
        os.environ.pop('TPDB_CACHE_MAX_ENTRIES', None)
        os.environ['TPDB_CACHE_TTL'] = '0'
        importlib.reload(config_mod)
        importlib.reload(tpdb)

    def _put(self, key, value, tier=None):
        from tpdb_provider import cache_core
        tpdb._cache.put((key, ()), value, tier or cache_core.RECORD)

    def _get(self, key, ttl=3600):
        from tpdb_provider import cache_core
        got = tpdb._cache.get((key, ()), ttl)
        return None if got in (cache_core.MISSING, cache_core.NEGATIVE) else got

    def test_cache_never_exceeds_its_budget(self):
        for i in range(5000):
            self._put('http://x/%d' % i, {'data': [{'id': i}] * 50})
        stats = tpdb._cache.stats()
        self.assertLessEqual(stats['entries'], stats['maxEntries'])

    def test_newest_survives_and_oldest_is_evicted(self):
        for i in range(5000):
            self._put('k%d' % i, i)
        self.assertIsNotNone(self._get('k4999'))
        self.assertIsNone(self._get('k0'))

    def test_a_reread_entry_survives_eviction(self):
        from tpdb_provider import cache_core
        budget = tpdb._cache.budgets[cache_core.RECORD]
        for i in range(budget):
            self._put('k%d' % i, i)
        self._get('k0')                              # touch the oldest
        for i in range(budget, budget + budget // 2):
            self._put('k%d' % i, i)
        self.assertIsNotNone(self._get('k0'),
                             'LRU did not protect a recently read entry')

    def test_expired_entries_are_not_served(self):
        self._put('e1', 1)
        time.sleep(1.1)
        self.assertIsNone(self._get('e1', ttl=1))

    def test_ttl_zero_disables_reads(self):
        self._put('z', 1)
        self.assertIsNone(self._get('z', ttl=0))

    def test_values_round_trip(self):
        self._put('round', {'data': [1, 2, 3]})
        self.assertEqual(self._get('round'), {'data': [1, 2, 3]})

    def test_a_scan_of_one_shot_keys_cannot_evict_a_site_record(self):
        """The reason the cache is tiered at all.

        A scene library's parse queries are one key per file, thousands of
        them, with no reuse. The /sites records are a few dozen and every
        scene in that site needs them. In one flat pool the flood evicts
        the sites continuously.
        """
        from tpdb_provider import cache_core
        self._put('http://api/sites/92', {'name': 'Baby Got Boobs'},
                  cache_core.SITE)
        for i in range(10000):
            self._put('http://api/scenes?parse=file-%d' % i, {'data': []},
                      cache_core.SEARCH)
        self.assertIsNotNone(
            self._get('http://api/sites/92'),
            'a library scan evicted the site record everything depends on')

    def test_negative_entries_cannot_evict_positives(self):
        from tpdb_provider import cache_core
        self._put('http://api/sites/92', {'name': 'site'}, cache_core.SITE)
        for i in range(10000):
            tpdb._cache.put(('miss-%d' % i, ()), cache_core.NEGATIVE)
        self.assertIsNotNone(self._get('http://api/sites/92'))


class SweepTests(unittest.TestCase):
    """The smaller correctness items from the audit."""

    def setUp(self):
        self.app = app.create_app().test_client()

    def test_rating_key_keeps_a_legitimate_zero(self):
        self.assertEqual(mapping.safe_rating_key(0), '0')
        self.assertEqual(mapping.to_metadata({'id': 0, 'title': 'T'})['ratingKey'], '0')

    def test_missing_id_yields_an_empty_key_and_is_dropped_from_matches(self):
        self.assertEqual(mapping.safe_rating_key(None), '')
        results = [{'title': 'No Id'}, {'id': 'good', 'title': 'Good'}]
        with mock.patch.object(tpdb, 'search_scenes', return_value=results):
            body = self.app.post('/scenes/library/metadata/matches',
                                 json={'type': 1, 'title': 'x', 'manual': 1}).get_json()
        keys = [m['ratingKey'] for m in body['MediaContainer']['Metadata']]
        self.assertEqual(keys, ['good'])

    def test_performer_order_has_no_gaps(self):
        roles = mapping._performer_entries(
            {'performers': [None, {'name': 'A'}, {'no': 'name'}, {'name': 'B'}]})
        self.assertEqual([r['order'] for r in roles], [1, 2])

    def test_series_excludes_by_equality_not_substring(self):
        mapping.config.custom_title_enable = True
        mapping.config.custom_title = '{title} [{studio}/{series}]'
        try:
            out = mapping.apply_custom_title(
                'T', [], 'Brazzers Network',
                ['Brazzers', 'Brazzers Exxtra', 'Other'])
            self.assertIn('Brazzers,', out)
            self.assertEqual(mapping.apply_custom_title('T', [], 12345, ['X']),
                             'T [12345/X]')
        finally:
            mapping.config.custom_title_enable = False

    def test_a_bad_format_string_falls_back_instead_of_raising(self):
        mapping.config.custom_title_enable = True
        mapping.config.custom_title = '{title.nope}'
        try:
            self.assertEqual(mapping.apply_custom_title('T', [], 'S', []), 'T')
        finally:
            mapping.config.custom_title_enable = False
            mapping.config.custom_title = '{actors} - {title} [{studio}/{series}]'

    def test_parent_does_not_duplicate_the_network(self):
        site = {'id': 10, 'name': 'S', 'network_id': 20, 'network': {'name': 'Net'}}
        mapping.config.collection_parent_prefix = 'Parent: '
        mapping.config.collection_network_prefix = 'Network: '
        try:
            names = mapping.collections_for({'site': site})
            self.assertNotIn('Parent: Net', names)
            self.assertIn('Network: Net', names)
        finally:
            mapping.config.collection_parent_prefix = ''
            mapping.config.collection_network_prefix = ''

    def test_tag_collections_survive_a_siteless_scene(self):
        mapping.config.collections_from_tags = True
        try:
            self.assertEqual(mapping.collections_for({'tags': [{'name': 'A'}]}), ['A'])
        finally:
            mapping.config.collections_from_tags = False

    def test_non_dict_records_degrade(self):
        self.assertEqual(mapping.to_match([{'id': '1'}], 'q', 0), {})
        with mock.patch.object(tpdb, 'get_scene', return_value=[{'id': '1'}]):
            self.assertEqual(self.app.get('/scenes/library/metadata/x').status_code, 404)
            self.assertEqual(
                self.app.get('/scenes/library/metadata/x/images').status_code, 404)

    def test_size_zero_probe_returns_no_items(self):
        results = [{'id': 'r%d' % i, 'title': 'S%d' % i} for i in range(10)]
        with mock.patch.object(tpdb, 'search_scenes', return_value=results):
            body = self.app.post(
                '/scenes/library/metadata/matches?X-Plex-Container-Size=0',
                json={'type': 1, 'title': 'S', 'manual': 1}).get_json()['MediaContainer']
        self.assertEqual(body['size'], 0)
        self.assertEqual(body['totalSize'], 10)

    def test_truthy_is_one_definition(self):
        for value in ('1', 'true', 'True', 'YES', ' on '):
            self.assertTrue(config_mod.truthy(value), value)
        for value in ('0', 'false', '', None, 'nope'):
            self.assertFalse(config_mod.truthy(value), repr(value))

    def test_a_non_numeric_setting_falls_back_instead_of_crashing(self):
        os.environ['TPDB_TIMEOUT'] = 'not-a-number'
        try:
            importlib.reload(config_mod)
            self.assertEqual(config_mod.config.timeout, 30)
        finally:
            os.environ.pop('TPDB_TIMEOUT', None)
            importlib.reload(config_mod)


class ReleaseJunkTests(unittest.TestCase):
    """Release tokens must not be read as part of the title.

    TPDB's parse endpoint ignores the tokens it recognises and treats the
    rest as title text, so one unrecognised word decides the match:
    'Submissived Constance 1080p' returned 3 results upstream,
    'Submissived Constance 720hd' returned none.
    """

    def test_unambiguous_junk_is_stripped(self):
        cases = {
            'Submissived Constance Full Hi 720hd': 'Submissived Constance Full Hi',
            'Scene 1080p x264 WEB-DL mkv': 'Scene',
            'Slutty Sluts 480p HEVC': 'Slutty Sluts',
            'Thing 2160p HDR x265 BluRay': 'Thing',
        }
        for raw, want in cases.items():
            self.assertEqual(mapping.strip_release_junk(raw), want, raw)

    def test_ordinary_words_are_left_alone(self):
        # these are exactly the words too common to strip blindly
        for text in ('Full Service', 'Hi Society', 'The 400 Blows',
                     'Pool Party Turns Into A Fuck Fest'):
            self.assertEqual(mapping.strip_release_junk(text), text)

    def test_an_all_junk_name_is_not_emptied(self):
        self.assertEqual(mapping.strip_release_junk('720hd'), '720hd')
        self.assertEqual(mapping.strip_release_junk('1080p x264'), '1080p x264')

    def test_build_query_strips_junk(self):
        self.assertEqual(
            mapping.build_query({'filename': '/x/Submissived Constance 720hd.mkv'}),
            'Submissived Constance')

    def test_it_can_be_turned_off(self):
        mapping.config.strip_release_junk = False
        try:
            self.assertEqual(mapping.strip_release_junk('Scene 1080p'), 'Scene 1080p')
        finally:
            mapping.config.strip_release_junk = True


class MatchRetryTests(unittest.TestCase):
    """On a miss, retry with trailing words dropped."""

    def setUp(self):
        self.tried = []

    def _upstream(self, hit):
        def fake(path, params=None, tier=None):
            query = (params or {}).get('parse')
            self.tried.append(query)
            return {'data': [{'id': 'x', 'title': 'ok'}]} if query == hit else {'data': []}
        return fake

    def test_it_trims_until_something_matches(self):
        with mock.patch.object(tpdb, 'get_json',
                               side_effect=self._upstream('Submissived Constance')):
            rows = tpdb.search_scenes('Submissived Constance Full Hi')
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.tried, ['Submissived Constance Full Hi',
                                      'Submissived Constance Full',
                                      'Submissived Constance'])

    def test_a_first_hit_costs_no_retries(self):
        with mock.patch.object(tpdb, 'get_json', side_effect=self._upstream('Exact Match Here')):
            rows = tpdb.search_scenes('Exact Match Here')
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(self.tried), 1)

    def test_retries_are_bounded(self):
        with mock.patch.object(tpdb, 'get_json', side_effect=self._upstream('never')):
            rows = tpdb.search_scenes('One Two Three Four Five Six Seven')
        self.assertEqual(rows, [])
        self.assertEqual(len(self.tried), 1 + tpdb.config.match_retry_depth)

    def test_it_never_trims_below_two_words(self):
        with mock.patch.object(tpdb, 'get_json', side_effect=self._upstream('never')):
            tpdb.search_scenes('Two Words')
        self.assertEqual(self.tried, ['Two Words'])

    def test_depth_zero_disables_it(self):
        tpdb.config.match_retry_depth = 0
        try:
            with mock.patch.object(tpdb, 'get_json', side_effect=self._upstream('never')):
                tpdb.search_scenes('One Two Three Four')
            self.assertEqual(len(self.tried), 1)
        finally:
            tpdb.config.match_retry_depth = 3


class FakeResponse(object):
    def __init__(self, status=200, payload=None, text='', bad_json=False):
        self.status_code = status
        self.ok = 200 <= status < 300
        self.text = text
        self._payload = payload
        self._bad_json = bad_json

    def json(self):
        if self._bad_json:
            raise ValueError('no JSON object could be decoded')
        return self._payload


class FakeSession(object):
    """Counts calls so an outage's true cost is measurable."""

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        result = self.behaviour
        if isinstance(result, Exception):
            raise result
        return result


class UpstreamClassificationTests(unittest.TestCase):
    """Did the upstream answer, or not?

    A scene library cannot use TheTVDB's rule that an empty result is
    suspicious: a filename TPDB genuinely cannot parse is an everyday
    outcome, and 503ing those would make Plex retry them forever. So the
    line is strictly whether ThePornDB answered at all.
    """

    def setUp(self):
        self.app = create_app().test_client()
        tpdb.cache_clear()
        self.addCleanup(tpdb.cache_clear)
        self.sleep = mock.patch.object(tpdb.time, 'sleep')
        self.sleep.start()

    def tearDown(self):
        self.sleep.stop()

    def _session(self, behaviour):
        session = FakeSession(behaviour)
        return session, mock.patch.object(tpdb, '_get_session',
                                          return_value=session)

    def _match(self):
        return self.app.post('/scenes/library/metadata/matches',
                             json={'type': 1, 'title': 'Some Scene Title'})

    # --- did not answer -> 503 ---

    def test_a_connection_failure_is_a_503_not_an_empty_match(self):
        _, patch = self._session(tpdb.requests.ConnectionError('refused'))
        with patch:
            resp = self._match()
        self.assertEqual(resp.status_code, 503)

    def test_a_500_is_a_503_not_an_empty_match(self):
        _, patch = self._session(FakeResponse(status=500, text='boom'))
        with patch:
            resp = self._match()
        self.assertEqual(resp.status_code, 503)

    def test_a_422_is_a_503_not_an_empty_match(self):
        """The oshash regression, locked down.

        TPDB answered 422 "The hash must be valid hash." to 4222 of 4223
        lookups, and every one became a confident "no match". A 4xx caused
        by our own request is not evidence that the file is unmatchable.
        """
        _, patch = self._session(
            FakeResponse(status=422, text='The hash must be valid hash.'))
        with patch:
            resp = self._match()
        self.assertEqual(resp.status_code, 503)

    def test_an_unreadable_body_is_a_503(self):
        _, patch = self._session(FakeResponse(status=200, bad_json=True))
        with patch:
            resp = self._match()
        self.assertEqual(resp.status_code, 503)

    # --- answered -> an honest empty 200 ---

    def test_an_empty_data_list_is_a_clean_empty_match(self):
        _, patch = self._session(FakeResponse(status=200, payload={'data': []}))
        with patch:
            resp = self._match()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['MediaContainer']['size'], 0)

    def test_a_404_is_a_clean_empty_match(self):
        _, patch = self._session(FakeResponse(status=404))
        with patch:
            resp = self._match()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['MediaContainer']['size'], 0)

    # --- the amplification ---

    def test_an_outage_makes_one_attempt_sequence_not_four(self):
        """The trim-retry loop must not run on an outage.

        _search_once used to flatten an unanswered call into [], so a dead
        upstream looked like a miss and the loop fired MATCH_RETRY_DEPTH
        more queries at it, each with its own RETRIES attempts: up to
        twelve requests per file, aimed at a service already failing.
        """
        session, patch = self._session(
            tpdb.requests.ConnectionError('refused'))
        with patch:
            resp = self._match()
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(len(session.calls), tpdb.config.retries)
        queries = {params.get('parse') for _, params in session.calls}
        self.assertEqual(len(queries), 1)

    def test_a_200_without_data_is_a_503(self):
        """Probed 2026-12-11: every real 200 carries `data`, even for
        garbage queries that return zero rows. So a 200 without it is a
        shape we cannot read, not a miss."""
        _, patch = self._session(
            FakeResponse(status=200, payload={'message': 'something odd'}))
        with patch:
            resp = self._match()
        self.assertEqual(resp.status_code, 503)

    def test_a_200_with_empty_data_is_still_a_clean_miss(self):
        """The shape TPDB actually returns for an unparseable filename."""
        _, patch = self._session(
            FakeResponse(status=200, payload={'data': [], 'meta': {}}))
        with patch:
            resp = self._match()
        self.assertEqual(resp.status_code, 200)

    def test_health_counts_unavailable_answers(self):
        before = tpdb.cache_stats()['upstreamUnavailable']
        _, patch = self._session(tpdb.requests.ConnectionError('refused'))
        with patch:
            self._match()
        after = self.app.get('/health').get_json()['cache']['upstreamUnavailable']
        self.assertGreater(after, before)


class CacheBehaviourTests(unittest.TestCase):
    """Negative caching, single-flight and the counters that prove them."""

    def setUp(self):
        os.environ['TPDB_CACHE_TTL'] = '3600'
        importlib.reload(config_mod)
        importlib.reload(tpdb)
        importlib.reload(app)
        self.app = app.create_app().test_client()

    def tearDown(self):
        os.environ['TPDB_CACHE_TTL'] = '0'
        importlib.reload(config_mod)
        importlib.reload(tpdb)
        importlib.reload(app)

    def test_a_miss_is_remembered_so_plex_retries_cost_nothing(self):
        """Plex retries a failed lookup hard - eight times per item in the
        TheTVDB logs. Without a negative entry each retry is a fresh call
        for a record already known to be missing."""
        calls = []

        class S:
            def get(_s, url, params=None, headers=None, timeout=None):
                calls.append(url)
                return FakeResponse(status=404)

        with mock.patch.object(tpdb, '_get_session', return_value=S()):
            for _ in range(8):
                self.assertIsNone(tpdb.get_scene('missing-id'))
        self.assertEqual(len(calls), 1, '8 lookups should cost 1 upstream call')
        self.assertGreater(tpdb._cache.negative_hits, 0)

    def test_concurrent_identical_lookups_collapse_into_one_call(self):
        import threading as _t
        calls = []
        started = _t.Event()

        class S:
            def get(_s, url, params=None, headers=None, timeout=None):
                calls.append(url)
                started.set()
                time.sleep(0.2)
                return FakeResponse(status=200, payload={'data': {'id': 'x'}})

        with mock.patch.object(tpdb, '_get_session', return_value=S()):
            threads = [_t.Thread(target=tpdb.get_site, args=(92,))
                       for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(calls), 1,
                         '6 concurrent site lookups should cost 1 call')
        self.assertGreater(tpdb._cache.coalesced, 0)

    def test_health_reports_the_counters(self):
        body = self.app.get('/health').get_json()['cache']
        for field in ('hits', 'misses', 'hitRate', 'upstreamCalls',
                      'coalesced', 'negativeHits', 'upstreamUnavailable',
                      'tiers'):
            self.assertIn(field, body)
        self.assertEqual(sorted(body['tiers']),
                         ['negative', 'record', 'search', 'site'])


class GuidHintTests(unittest.TestCase):
    """A GUID is exact; a filename search is not.

    The old code read hints['guid'] and nothing else, so a GUID arriving
    in the `Guid` list was invisible and the lookup silently fell back to
    searching the filename.
    """

    def setUp(self):
        self.app = create_app().test_client()
        self.ident = config_mod.config.identifier

    def _match(self, hints):
        with mock.patch.object(tpdb, 'get_scene', return_value=SCENE) as m, \
             mock.patch.object(tpdb, 'search_scenes', return_value=[]):
            resp = self.app.post('/scenes/library/metadata/matches',
                                 json=dict(hints, type=1))
        return resp, m

    def test_a_plain_guid_string_still_works(self):
        _, m = self._match({'guid': '%s://movie/abc-123' % self.ident})
        m.assert_called_once()
        self.assertEqual(m.call_args[0][0], 'abc-123')

    def test_a_guid_list_of_strings_is_read(self):
        _, m = self._match({'Guid': ['plex://movie/xyz',
                                     '%s://movie/abc-123' % self.ident]})
        m.assert_called_once()
        self.assertEqual(m.call_args[0][0], 'abc-123')

    def test_a_guid_list_of_objects_is_read(self):
        _, m = self._match({'Guid': [{'id': 'plex://movie/xyz'},
                                     {'id': '%s://movie/abc-123' % self.ident}]})
        m.assert_called_once()
        self.assertEqual(m.call_args[0][0], 'abc-123')

    def test_the_guids_spelling_is_read(self):
        _, m = self._match({'guids': '%s://movie/abc-123' % self.ident})
        m.assert_called_once()

    def test_a_query_string_is_stripped(self):
        _, m = self._match({'guid': '%s://movie/abc-123?lang=en' % self.ident})
        self.assertEqual(m.call_args[0][0], 'abc-123')

    def test_a_foreign_guid_falls_through_to_search(self):
        with mock.patch.object(tpdb, 'get_scene') as got, \
             mock.patch.object(tpdb, 'search_scenes', return_value=[]) as searched:
            self.app.post('/scenes/library/metadata/matches',
                          json={'type': 1, 'title': 'Something',
                                'Guid': [{'id': 'plex://movie/xyz'}]})
        got.assert_not_called()
        searched.assert_called_once()

    def test_an_empty_tail_is_not_an_id(self):
        with mock.patch.object(tpdb, 'get_scene') as got, \
             mock.patch.object(tpdb, 'search_scenes', return_value=[]):
            self.app.post('/scenes/library/metadata/matches',
                          json={'type': 1, 'title': 'Some Scene Title',
                                'guid': '%s://movie/' % self.ident})
        got.assert_not_called()


class MinQueryLengthTests(unittest.TestCase):
    """A query too short to carry meaning must not be sent.

    Probed against the live API 2026-12-11: TPDB does a loose substring
    search, so 'a' comes back with a full page of real matches ("A Kink a
    Day...") and 'x' with another ("X Size"). They are not junk rows, which
    is exactly the problem - Plex takes the top one on an automatic match,
    so a filename that cleans down to one character binds to whatever
    sorted first.
    """

    def test_a_single_character_query_is_not_searched(self):
        with mock.patch.object(tpdb, 'get_json') as m:
            self.assertEqual(tpdb.search_scenes('a'), [])
        m.assert_not_called()

    def test_whitespace_does_not_count(self):
        with mock.patch.object(tpdb, 'get_json') as m:
            self.assertEqual(tpdb.search_scenes('  x  '), [])
        m.assert_not_called()

    def test_two_characters_are_searched(self):
        with mock.patch.object(tpdb, 'get_json',
                               return_value={'data': [{'id': 'x'}]}) as m:
            self.assertEqual(len(tpdb.search_scenes('ab')), 1)
        m.assert_called_once()

    def test_the_threshold_is_configurable(self):
        old = tpdb.config.min_query_length
        tpdb.config.min_query_length = 4
        try:
            with mock.patch.object(tpdb, 'get_json') as m:
                tpdb.search_scenes('abc')
            m.assert_not_called()
        finally:
            tpdb.config.min_query_length = old


class UntrustedIdTests(unittest.TestCase):
    """An id from a request or a filename must not change what is asked.

    Ids go into the upstream path, and the request carries the owner's
    token. '[TPDBID=x?add_to_collection=1]' added a scene to the owner's
    collection with TPDB_SAVE_TO_COLLECTION off, and a rating key with an
    encoded '?' or '../' reached another path altogether.
    """

    BAD = ('abc?add_to_collection=1', '../sites/1', 'a/b', 'a%2Fb', 'a b',
           '..', '', 'a#b', 'a&b=c', 'x' * 201, None, True)

    def setUp(self):
        self.app = create_app().test_client()

    def test_only_ids_are_ids(self):
        for good in ('abc-123', 'some_slug-2', 0, 92,
                     '0a1b2c3d-4e5f-6789-abcd-ef0123456789'):
            self.assertEqual(tpdb.clean_id(good), '%s' % good)
        for bad in self.BAD:
            self.assertIsNone(tpdb.clean_id(bad), bad)

    def test_nothing_is_asked_for_a_bad_id(self):
        with mock.patch.object(tpdb, 'get_json') as m:
            for bad in self.BAD:
                self.assertIsNone(tpdb.get_scene(bad, add_to_collection=True))
                self.assertIsNone(tpdb.get_site(bad))
                self.assertEqual(tpdb.scenes_for_site(bad), [])
            self.assertIsNone(tpdb.get_scene('abc', kind='sites/1/..'))
        m.assert_not_called()

    def test_a_good_id_is_asked_for_as_before(self):
        with mock.patch.object(tpdb, 'get_json', return_value={'data': SCENE}) as m:
            self.assertEqual(tpdb.get_scene('abc-123', kind='movies'), SCENE)
            self.assertEqual(tpdb.get_site(10), SCENE)
        self.assertEqual([c[0][0] for c in m.call_args_list],
                         ['/movies/abc-123', '/sites/10'])

    def test_bad_rating_keys_are_not_found(self):
        with mock.patch.object(tpdb, 'get_json') as m:
            for url in ('/scenes/library/metadata/abc%3Fadd_to_collection=1',
                        '/scenes/library/metadata/abc%3Fx=1/images',
                        '/movies/library/metadata/..%3Fq=1',
                        '/tv/library/metadata/show-92%3Fq=1',
                        '/tv/library/metadata/ep-a%3Fadd_to_collection=1',
                        '/tv/library/metadata/show-..%2E/children'):
                self.assertEqual(self.app.get(url).status_code, 404, url)
        m.assert_not_called()

    def test_a_bracket_that_holds_no_id_is_part_of_the_name(self):
        for name in ('Scene [TPDBID=abc?add_to_collection=1].mkv',
                     'Scene [TPDBID=../sites/1].mkv',
                     'Scene [TPDBID=].mkv'):
            self.assertIsNone(mapping.extract_id(name), name)
        self.assertIsNone(mapping.extract_id(
            'https://theporndb.net/scenes/abc%3Fx=1'))
        self.assertEqual(mapping.extract_id(
            'https://theporndb.net/scenes/abc-123?x=1'), 'abc-123')
        with mock.patch.object(tpdb, 'get_json') as gj, \
             mock.patch.object(tpdb, 'search_scenes', return_value=[]) as search:
            r = self.app.post('/scenes/library/metadata/matches', json={
                'type': 1,
                'filename': 'Whatever [TPDBID=abc?add_to_collection=1].mp4'})
        self.assertEqual(r.status_code, 200)
        gj.assert_not_called()
        search.assert_called()


class SelftestTests(unittest.TestCase):
    def test_an_outage_is_named_without_its_details(self):
        secret = 'upstream 422 for https://api.example/x params={} body=token'
        with mock.patch.object(tpdb, 'search_scenes',
                               side_effect=tpdb.UpstreamUnavailable(secret)):
            r = create_app().test_client().get('/scenes/selftest')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.get_json()['status'], 'error')
        self.assertNotIn('api.example', r.get_data(as_text=True))
        self.assertNotIn('token', r.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main(verbosity=2)
