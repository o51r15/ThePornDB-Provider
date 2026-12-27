"""/jav is matched by release code (mapping.jav_code, tpdb.search_jav)."""
import os
import sys
import unittest
from unittest import mock

os.environ.setdefault('TPDB_API_KEY', 'test-key')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from tpdb_provider import create_app, mapping, tpdb
from tpdb_provider.config import config


def row(n, external_id):
    return {'id': str(n), 'external_id': external_id, 'title': external_id.upper(), 'date': '2024-01-01'}


class CodeTests(unittest.TestCase):
    def test_codes_in_names(self):
        for text, want in (('MEKO-422', ('meko', 422)), ('SONE-907-AI', ('sone', 907)),
                           ('juq-625-C', ('juq', 625)), ('JUQ-625C', ('juq', 625)),
                           ('hhd800.com@SW-080 FHD', ('sw', 80)), ('300MIUM-1100', ('300mium', 1100)),
                           (u'DASS-732 \u50d5\u9054\u306f', ('dass', 732)),
                           ('Some Title Part-02', None), ('Some Title XXX-1080p', None),
                           ('Site 24 05 12 Name', None), ('FC2-PPV-1234567', None), ('', None), (None, None)):
            self.assertEqual(mapping.jav_code(text), want, text)

    def test_only_the_row_with_the_code(self):
        rows = [row(1, 'hmn-836'), row(2, 'hmn-876-2'), row(3, 'hmn-876'), row(4, '4hmn-876'), {'id': '5'}, None]
        self.assertEqual([r['id'] for r in mapping.jav_rows(rows, ('hmn', 876))], ['3', '2'])


class MatchTests(unittest.TestCase):
    def setUp(self):
        for patch in (mock.patch.object(config, 'jav_enable', True),
                      mock.patch.object(tpdb, '_search_once', side_effect=self.search)):
            patch.start()
            self.addCleanup(patch.stop)
        self.asked, self.rows = [], [row(1, 'hmn-836'), row(2, 'hmn-876')]
        self.c = create_app().test_client()

    def search(self, query, oshash, kind):
        self.asked.append((kind, query))
        return self.rows

    def match(self, **hints):
        r = self.c.post('/jav/library/metadata/matches', json=dict({'type': 1}, **hints))
        self.assertEqual(r.status_code, 200)
        self.found = r.get_json()['MediaContainer'].get('Metadata') or []
        return [m['ratingKey'] for m in self.found]

    def test_the_code_alone_is_searched(self):
        self.assertEqual(self.match(title='HMN-876-AI uncensored'), ['2'])
        self.assertEqual(self.asked, [('jav', 'HMN-876')])

    def test_a_code_it_lacks_is_no_match_not_a_near_one(self):
        self.assertEqual(self.match(title='HMN-999'), [])
        self.assertEqual(len(self.asked), 1)

    def test_fix_match_offers_the_near_ones_too(self):
        self.assertEqual(self.match(title='HMN-876', manual=1), ['2', '1'])
        self.assertEqual([m.get('matchedTitle') for m in self.found], ['HMN-876', None])

    def test_a_name_without_a_code(self):
        self.assertEqual(self.match(title='Some Title'), [])
        self.assertEqual(self.match(title='Some Title', manual=1), ['1', '2'])
        self.asked.clear()
        with mock.patch.object(config, 'jav_codes_only', True):
            self.assertEqual(self.match(title='Some Title'), [])
        self.assertEqual(self.asked, [])


if __name__ == '__main__':
    unittest.main()
