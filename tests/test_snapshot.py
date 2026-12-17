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

        def download(url):
            self.got.append(url)
            return b'JPEG' + url.encode()
        self.download = download

    def tearDown(self):
        shutil.rmtree(self.d)

    def run_once(self, products, now='2026-12-17T10:00:00Z', download=None):
        return S.run(self.d, products, now=now, download=download or self.download)

    def gone(self, handle):
        p = os.path.join(self.d, 'docs', 'gone', handle + '.json')
        return json.load(open(p)) if os.path.exists(p) else None


class TestSnapshot(Base):
    def test_first_run_records_live_and_marks_nothing_gone(self):
        r = self.run_once([prod(1, 'aj4-size-11m', 'AJ4 Size 11M')])
        self.assertEqual(r['gone'], [])
        live = json.load(open(os.path.join(self.d, 'data', 'live.json')))
        self.assertEqual(live['1']['handle'], 'aj4-size-11m')

    def test_missing_pair_becomes_gone_with_mirrored_photo(self):
        self.run_once([prod(1, 'aj4-size-11m', 'AJ4 "Thunder" Size 11M'), prod(2, 'dunk-size-9m', 'Dunk Size 9M')])
        r = self.run_once([prod(2, 'dunk-size-9m', 'Dunk Size 9M')], now='2026-12-17T10:15:00Z')
        self.assertEqual(r['gone'], ['aj4-size-11m'])
        g = self.gone('aj4-size-11m')
        self.assertEqual(g['title'], 'AJ4 "Thunder" Size 11M')
        self.assertEqual(g['status'], 'sold')
        self.assertEqual(g['image'], 'img/aj4-size-11m.jpg')
        self.assertEqual(g['gone_at'], '2026-12-17T10:15:00Z')
        self.assertTrue(os.path.exists(os.path.join(self.d, 'docs', 'img', 'aj4-size-11m.jpg')))
        self.assertIn('width=800', self.got[-1])

    def test_photo_download_failure_keeps_shopify_url(self):
        self.run_once([prod(1, 'aj4-size-11m', 'AJ4'), prod(2, 'b', 'B')])

        def boom(url):
            raise OSError('nope')
        self.run_once([prod(2, 'b', 'B')], download=boom)
        self.assertTrue(self.gone('aj4-size-11m')['image'].startswith('https://cdn.shopify.com/'))

    def test_pair_that_comes_back_is_no_longer_gone(self):
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        self.run_once([prod(2, 'b', 'B')])
        self.assertIsNotNone(self.gone('a'))
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        self.assertIsNone(self.gone('a'))

    def test_renamed_handle_is_moved_not_sold(self):
        self.run_once([prod(1, 'old-handle', 'A'), prod(2, 'b', 'B')])
        r = self.run_once([prod(1, 'new-handle', 'A'), prod(2, 'b', 'B')])
        self.assertEqual(r['gone'], [])
        g = self.gone('old-handle')
        self.assertEqual(g['status'], 'moved')
        self.assertEqual(g['to'], 'new-handle')

    def test_deleted_duplicate_with_live_twin_is_twin_not_sold(self):
        self.run_once([prod(1, 'aj12-size-13m', 'AJ12 Gamma Size 13M'), prod(5, 'aj12-size-13m-1', 'AJ12 Gamma Size 13M'), prod(2, 'b', 'B')])
        self.run_once([prod(5, 'aj12-size-13m-1', 'AJ12 Gamma Size 13M'), prod(2, 'b', 'B')])
        g = self.gone('aj12-size-13m')
        self.assertEqual(g['status'], 'twin')
        self.assertEqual(g['to'], 'aj12-size-13m-1')

    def test_guard_empty_read_changes_nothing(self):
        self.run_once([prod(1, 'a', 'A'), prod(2, 'b', 'B')])
        with self.assertRaises(S.GuardError):
            self.run_once([])
        self.assertIsNone(self.gone('a'))

    def test_guard_big_drop_changes_nothing(self):
        self.run_once([prod(i, f'h{i}', f'T{i}') for i in range(1, 21)])
        with self.assertRaises(S.GuardError):
            self.run_once([prod(i, f'h{i}', f'T{i}') for i in range(1, 11)])  # 50 % gone in one run
        self.assertIsNone(self.gone('h15'))
        live = json.load(open(os.path.join(self.d, 'data', 'live.json')))
        self.assertEqual(len(live), 20)

    def test_big_drop_seen_twice_in_a_row_is_accepted(self):
        self.run_once([prod(i, f'h{i}', f'T{i}') for i in range(1, 21)])
        half = [prod(i, f'h{i}', f'T{i}') for i in range(1, 11)]
        with self.assertRaises(S.GuardError):
            self.run_once(half)
        r = self.run_once(half, now='2026-12-17T10:30:00Z')  # same missing set on the next read: real
        self.assertEqual(len(r['gone']), 10)

    def test_big_drop_then_different_read_still_refused(self):
        self.run_once([prod(i, f'h{i}', f'T{i}') for i in range(1, 21)])
        with self.assertRaises(S.GuardError):
            self.run_once([prod(i, f'h{i}', f'T{i}') for i in range(1, 11)])
        with self.assertRaises(S.GuardError):
            self.run_once([prod(i, f'h{i}', f'T{i}') for i in range(5, 15)])

    def test_normal_sales_pass_the_guard(self):
        self.run_once([prod(i, f'h{i}', f'T{i}') for i in range(1, 21)])
        r = self.run_once([prod(i, f'h{i}', f'T{i}') for i in range(1, 17)])  # 4 of 20 = 20 %
        self.assertEqual(len(r['gone']), 4)

    def test_handle_is_safe_for_a_file_name(self):
        self.run_once([prod(1, '../evil', 'X'), prod(2, 'b', 'B')])
        self.run_once([prod(2, 'b', 'B')])
        self.assertFalse(os.path.exists(os.path.join(self.d, 'docs', 'evil.json')))
        self.assertEqual(os.listdir(os.path.join(self.d, 'docs', 'gone')), [])

    def test_no_photo_product(self):
        self.run_once([prod(1, 'a', 'A', img=None), prod(2, 'b', 'B')])
        self.run_once([prod(2, 'b', 'B')])
        self.assertEqual(self.gone('a')['image'], '')

    def test_backfill_writes_gone_records(self):
        self.run_once([prod(2, 'b', 'B')])
        n = S.backfill(self.d, [{'handle': 'old-pair-size-9m', 'title': 'Old Pair Size 9M', 'image': 'https://cdn.shopify.com/x.jpg'}],
                       now='2026-12-17T11:00:00Z', download=self.download)
        self.assertEqual(n, 1)
        self.assertEqual(self.gone('old-pair-size-9m')['status'], 'sold')
        self.assertEqual(S.backfill(self.d, [{'handle': 'b', 'title': 'B', 'image': ''}], now='x', download=self.download), 0)  # live → skipped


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
