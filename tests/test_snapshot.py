"""Tests for snapshot.py (stdlib unittest, run: python3 -m unittest discover -s tests)."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import snapshot as S  # noqa: E402


def prod(pid, handle, title, img='https://cdn.shopify.com/s/files/1/x/{h}.jpg?v=1'):
    return {'id': pid, 'handle': handle, 'title': title, 'images': [{'src': img.format(h=handle)}] if img else []}


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.got = []
        self.probed = []
        self.status = {}  # handle -> HTTP status the store gives /products/<handle>.js (default 404 = really gone)

        def download(url):
            self.got.append(url)
            return b'JPEG' + url.encode()

        def probe(handle):
            self.probed.append(handle)
            s = self.status.get(handle, 404)
            if isinstance(s, Exception):
                raise s
            return s
        self.download = download
        self.probe = probe

    def tearDown(self):
        shutil.rmtree(self.d)

    def run_once(self, products, now='2026-12-17T10:00:00Z', download=None):
        return S.run(self.d, products, now=now, download=download or self.download, probe=self.probe, pause=0)

    def run_twice(self, products, download=None):
        """A pair counts as gone only when two reads in a row miss it and the store answers 404 for it."""
        self.run_once(products, now='2026-12-17T10:15:00Z', download=download)
        return self.run_once(products, now='2026-12-17T10:30:00Z', download=download)

    def gone(self, handle):
        p = os.path.join(self.d, 'docs', 'gone', handle + '.json')
        return json.load(open(p)) if os.path.exists(p) else None


class TestSnapshot(Base):
    def test_first_run_records_live_and_marks_nothing_gone(self):
        r = self.run_once([prod(1, 'aj4-size-11m', 'AJ4 Size 11M')])
        self.assertEqual(r['gone'], [])
        live = json.load(open(os.path.join(self.d, 'data', 'live.json')))
        self.assertEqual(live['1']['handle'], 'aj4-size-11m')

    def test_one_missing_read_is_only_pending(self):
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        r = self.run_once([prod(2, 'b', 'B')], now='2026-12-17T10:15:00Z')
        self.assertEqual(r['gone'], [])
        self.assertEqual(r['pending'], ['a'])
        self.assertIsNone(self.gone('a'))
        self.assertEqual(self.probed, [])

    def test_missing_twice_and_404_becomes_gone_with_mirrored_photo(self):
        self.run_once([prod(1, 'aj4-size-11m', 'AJ4 "Thunder" Size 11M'), prod(2, 'dunk-size-9m', 'Dunk Size 9M')])
        r = self.run_twice([prod(2, 'dunk-size-9m', 'Dunk Size 9M')])
        self.assertEqual(r['gone'], ['aj4-size-11m'])
        g = self.gone('aj4-size-11m')
        self.assertEqual(g['title'], 'AJ4 "Thunder" Size 11M')
        self.assertEqual(g['status'], 'gone')
        self.assertEqual(g['image'], 'img/aj4-size-11m.jpg')
        self.assertEqual(g['gone_at'], '2026-12-17T10:30:00Z')
        self.assertTrue(os.path.exists(os.path.join(self.d, 'docs', 'img', 'aj4-size-11m.jpg')))
        self.assertIn('width=800', self.got[-1])
        self.assertEqual(self.probed, ['aj4-size-11m'])

    def test_pair_the_store_still_serves_is_not_gone(self):
        self.status['a'] = 200  # a short products.json read, not a removal
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        r = self.run_twice([prod(2, 'b', 'B')])
        self.assertIsNone(self.gone('a'))
        self.assertEqual(r['pending'], ['a'])

    def test_probe_error_keeps_it_pending(self):
        self.status['a'] = OSError('429')
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        r = self.run_twice([prod(2, 'b', 'B')])
        self.assertIsNone(self.gone('a'))
        self.assertEqual(r['pending'], ['a'])
        self.status['a'] = 404
        r = self.run_once([prod(2, 'b', 'B')], now='2026-12-17T10:45:00Z')
        self.assertEqual(r['gone'], ['a'])

    def test_pair_back_before_second_read_is_never_gone(self):
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        self.run_once([prod(2, 'b', 'B')])  # TJ drafts it to edit
        r = self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        self.assertEqual(r['pending'], [])
        self.run_once([prod(2, 'b', 'B')])
        self.assertIsNone(self.gone('a'))  # one missing read again: pending, not gone

    def test_photo_download_failure_keeps_shopify_url(self):
        self.run_once([prod(1, 'aj4-size-11m', 'AJ4'), prod(2, 'b', 'B')])

        def boom(url):
            raise OSError('nope')
        self.run_twice([prod(2, 'b', 'B')], download=boom)
        self.assertTrue(self.gone('aj4-size-11m')['image'].startswith('https://cdn.shopify.com/'))

    def test_pair_that_comes_back_is_no_longer_gone(self):
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        self.run_twice([prod(2, 'b', 'B')])
        self.assertIsNotNone(self.gone('a'))
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        self.assertIsNone(self.gone('a'))
        self.assertFalse(os.path.exists(os.path.join(self.d, 'docs', 'img', 'a.jpg')))

    def test_renamed_handle_is_moved_at_once(self):
        self.run_once([prod(1, 'old-handle', 'A'), prod(2, 'b', 'B')])
        r = self.run_once([prod(1, 'new-handle', 'A'), prod(2, 'b', 'B')])
        self.assertEqual(r['gone'], [])
        g = self.gone('old-handle')
        self.assertEqual(g['status'], 'moved')
        self.assertEqual(g['to'], 'new-handle')

    def test_deleted_duplicate_with_live_twin_is_twin(self):
        self.run_once([prod(1, 'aj12-size-13m', 'AJ12 Gamma Size 13M'), prod(5, 'aj12-size-13m-1', 'AJ12 Gamma Size 13M'), prod(2, 'b', 'B')])
        self.run_twice([prod(5, 'aj12-size-13m-1', 'AJ12 Gamma Size 13M'), prod(2, 'b', 'B')])
        g = self.gone('aj12-size-13m')
        self.assertEqual(g['status'], 'twin')
        self.assertEqual(g['to'], 'aj12-size-13m-1')

    def test_gone_record_becomes_twin_when_a_copy_is_relisted(self):
        self.run_once([prod(1, 'aj12-size-13m', 'AJ12 Gamma Size 13M'), prod(2, 'b', 'B')])
        self.run_twice([prod(2, 'b', 'B')])
        self.assertEqual(self.gone('aj12-size-13m')['status'], 'gone')
        self.run_once([prod(9, 'aj12-size-13m-1', 'AJ12 Gamma Size 13M'), prod(2, 'b', 'B')])
        g = self.gone('aj12-size-13m')
        self.assertEqual(g['status'], 'twin')
        self.assertEqual(g['to'], 'aj12-size-13m-1')

    def test_twin_record_becomes_gone_when_the_twin_leaves(self):
        self.run_once([prod(1, 'x-size-9m', 'X Size 9M'), prod(5, 'x-size-9m-1', 'X Size 9M'), prod(2, 'b', 'B')])
        self.run_twice([prod(5, 'x-size-9m-1', 'X Size 9M'), prod(2, 'b', 'B')])
        self.assertEqual(self.gone('x-size-9m')['status'], 'twin')
        self.assertEqual(self.gone('x-size-9m')['image'], 'img/x-size-9m.jpg')  # photo copied when the record is written
        self.run_twice([prod(2, 'b', 'B')])
        self.assertEqual(self.gone('x-size-9m')['status'], 'gone')
        self.assertEqual(self.gone('x-size-9m')['image'], 'img/x-size-9m.jpg')
        self.assertEqual(self.gone('x-size-9m-1')['status'], 'gone')

    def test_moved_record_follows_a_second_rename(self):
        self.run_once([prod(1, 'h1', 'A'), prod(2, 'b', 'B')])
        self.run_once([prod(1, 'h2', 'A'), prod(2, 'b', 'B')])
        self.run_once([prod(1, 'h3', 'A'), prod(2, 'b', 'B')])
        self.assertEqual(self.gone('h1')['to'], 'h3')
        self.assertEqual(self.gone('h2')['to'], 'h3')

    def test_twin_whose_copy_misses_one_read_stays_twin(self):
        self.status['x-size-9m-1'] = 200
        self.run_once([prod(1, 'x-size-9m', 'X Size 9M'), prod(5, 'x-size-9m-1', 'X Size 9M'), prod(2, 'b', 'B')])
        self.run_twice([prod(5, 'x-size-9m-1', 'X Size 9M'), prod(2, 'b', 'B')])
        self.run_once([prod(2, 'b', 'B')])  # one short read: the copy is only waiting
        self.assertEqual(self.gone('x-size-9m')['status'], 'twin')
        self.run_once([prod(2, 'b', 'B')])  # second miss, but the store still sells it (200)
        self.assertEqual(self.gone('x-size-9m')['status'], 'twin')

    def test_moved_whose_target_misses_one_read_stays_moved(self):
        self.run_once([prod(1, 'h1', 'A'), prod(2, 'b', 'B')])
        self.run_once([prod(1, 'h2', 'A'), prod(2, 'b', 'B')])
        self.run_once([prod(2, 'b', 'B')])
        self.assertEqual(self.gone('h1')['status'], 'moved')

    def test_same_title_without_a_size_is_not_a_twin(self):
        self.run_once([prod(1, 'kobe-5-dark-knight', 'Nike Kobe 5 Dark Knight'), prod(5, 'kobe-5-dark-knight-1', 'Nike Kobe 5 Dark Knight'), prod(2, 'b', 'B')])
        self.run_twice([prod(5, 'kobe-5-dark-knight-1', 'Nike Kobe 5 Dark Knight'), prod(2, 'b', 'B')])
        self.assertEqual(self.gone('kobe-5-dark-knight')['status'], 'gone')  # could be another size: never redirect

    def test_moved_record_copies_the_photo(self):
        self.run_once([prod(1, 'h1', 'A'), prod(2, 'b', 'B')])
        self.run_once([prod(1, 'h2', 'A'), prod(2, 'b', 'B')])
        self.assertEqual(self.gone('h1')['image'], 'img/h1.jpg')

    def test_waiting_records_first_missed_and_probe_errors(self):
        self.status['a'] = OSError('429')
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')], now='2026-12-17T10:00:00Z')
        self.run_once([prod(2, 'b', 'B')], now='2026-12-17T10:15:00Z')
        self.run_once([prod(2, 'b', 'B')], now='2026-12-17T17:00:00Z')
        m = json.load(open(os.path.join(self.d, 'data', 'missing.json')))
        self.assertEqual(m['1']['first_missed'], '2026-12-17T10:15:00Z')
        self.assertEqual(S.stuck(self.d, '2026-12-17T17:00:00Z'), ['a'])  # > 6 h of check errors: the run must fail
        self.assertEqual(S.stuck(self.d, '2026-12-17T12:00:00Z'), [])

    def test_waiting_because_the_store_answers_200_is_not_stuck(self):
        self.status['a'] = 200
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        self.run_once([prod(2, 'b', 'B')], now='2026-12-17T10:15:00Z')
        self.run_once([prod(2, 'b', 'B')], now='2026-12-17T20:00:00Z')
        self.assertEqual(S.stuck(self.d, '2026-12-17T20:00:00Z'), [])

    def test_guard_empty_read_changes_nothing(self):
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        with self.assertRaises(S.GuardError):
            self.run_once([])
        self.assertIsNone(self.gone('a'))

    def test_lost_page_twice_in_a_row_marks_nothing(self):
        allp = [prod(i, f'h{i}', f'T{i}') for i in range(1, 21)]
        for p in allp[10:]:
            self.status[p['handle']] = 200  # the store still sells them; only the list read came back short
        self.run_once(allp)
        r = self.run_twice(allp[:10])
        self.assertEqual(r['gone'], [])
        self.assertEqual(os.listdir(os.path.join(self.d, 'docs', 'gone')), [])

    def test_real_bulk_removal_lands_without_help(self):
        allp = [prod(i, f'h{i}', f'T{i}') for i in range(1, 21)]
        self.run_once(allp)
        r = self.run_twice(allp[:10])
        self.assertEqual(len(r['gone']), 10)

    def test_handle_is_safe_for_a_file_name(self):
        self.run_once([prod(1, '../evil', 'X'), prod(2, 'b', 'B')])
        self.run_twice([prod(2, 'b', 'B')])
        self.assertFalse(os.path.exists(os.path.join(self.d, 'docs', 'evil.json')))
        self.assertEqual(os.listdir(os.path.join(self.d, 'docs', 'gone')), [])

    def test_no_photo_product(self):
        self.run_once([prod(1, 'a', 'A', img=None), prod(2, 'b', 'B')])
        self.run_twice([prod(2, 'b', 'B')])
        self.assertEqual(self.gone('a')['image'], '')

    def test_backfill_writes_gone_records(self):
        self.run_once([prod(2, 'b', 'B')])
        n = S.backfill(self.d, [{'handle': 'old-pair-size-9m', 'title': 'Old Pair Size 9M', 'image': 'https://cdn.shopify.com/x.jpg'}],
                       now='2026-12-17T11:00:00Z', download=self.download)
        self.assertEqual(n, 1)
        self.assertEqual(self.gone('old-pair-size-9m')['status'], 'gone')
        self.assertEqual(S.backfill(self.d, [{'handle': 'b', 'title': 'B', 'image': ''}], now='x', download=self.download), 0)  # live → skipped

    def test_old_sold_records_are_renamed_gone(self):
        self.run_once([prod(2, 'b', 'B')])
        os.makedirs(os.path.join(self.d, 'docs', 'gone'), exist_ok=True)
        S._write(os.path.join(self.d, 'docs', 'gone', 'old.json'), {'handle': 'old', 'status': 'sold', 'title': 'Old', 'image': ''})
        self.run_once([prod(2, 'b', 'B')])
        self.assertEqual(self.gone('old')['status'], 'gone')


class TestBackfillTwin(Base):
    def test_backfill_with_live_twin_is_twin(self):
        self.run_once([prod(5, 'aj12-size-13m-1', 'AJ12 Gamma Size 13M'), prod(2, 'b', 'B')])
        S.backfill(self.d, [{'handle': 'aj12-size-13m', 'title': 'AJ12 Gamma Size 13M', 'image': 'https://cdn.shopify.com/x.jpg'}],
                   now='t', download=self.download)
        g = self.gone('aj12-size-13m')
        self.assertEqual(g['status'], 'twin')
        self.assertEqual(g['to'], 'aj12-size-13m-1')


if __name__ == '__main__':
    unittest.main()
