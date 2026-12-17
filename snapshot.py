#!/usr/bin/env python3
"""Kix & Sole gone-pair snapshots for the store's 404 page.

Every run reads the live product list (kixandsole.com/products.json, all pages). data/live.json keeps each live pair
(by product id): handle, title, cover image. A pair that was live last run and is missing now gets
docs/gone/<handle>.json, served by GitHub Pages to the theme's assets/gone-pair.js:
  status "sold"  — gone (photo mirrored to docs/img/<handle>.jpg; the page shows it with a SOLD band)
  status "moved" — same product id still live under a new handle (page sends the shopper there)
  status "twin"  — a different live product has the exact same title (a deleted duplicate; page: "Still available")
A handle that is live again loses its gone file. GUARD: any read error, 0 products, or more than MAX_DROP of last
run's pairs gone at once → GuardError, nothing written (a broken read must never mark the store sold).
Plan: Kix plans/SOLD-PAIR-SYSTEM-PLAN-2026-12-17.md §8. Tests: tests/test_snapshot.py.
"""
import json
import os
import re
import sys
import time
import urllib.request

STORE = 'https://kixandsole.com'
UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'
MAX_DROP = 0.25
MIN_DROP = 5  # always allowed per run, whatever the share
SAFE = re.compile(r'^[a-z0-9][a-z0-9-]{0,254}$')


class GuardError(Exception):
    pass


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json,image/*,*/*'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status != 200:
            raise GuardError(f'{url} HTTP {r.status}')
        return r.read()


def fetch_products(get=_get):
    out, page = [], 1
    while True:
        body = json.loads(get(f'{STORE}/products.json?limit=250&page={page}'))
        batch = body.get('products')
        if batch is None:
            raise GuardError(f'page {page}: no products key')
        if not batch:
            return out
        out.extend(batch)
        if len(batch) < 250:
            return out
        page += 1
        if page > 40:
            raise GuardError('more than 40 pages: refusing')
        time.sleep(1)


def _download(url):
    return _get(url, timeout=30)


def _norm(t):
    return re.sub(r'\s+', ' ', (t or '').strip().lower())


def _cover(p):
    imgs = p.get('images') or []
    return imgs[0].get('src', '') if imgs else ''


def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write('\n')
    os.replace(tmp, path)


def _mirror(root, handle, url, download):
    if not url:
        return ''
    sep = '&' if '?' in url else '?'
    try:
        data = download(url + sep + 'width=800')
        if not data:
            raise OSError('empty')
        p = os.path.join(root, 'docs', 'img', handle + '.jpg')
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as f:
            f.write(data)
        return f'img/{handle}.jpg'
    except Exception:  # keep Shopify's own URL; it served deleted pairs for 2+ weeks (measured 2026-12-17)
        return url


def _gone_path(root, handle):
    return os.path.join(root, 'docs', 'gone', handle + '.json')


def run(root, products, now, download=_download):
    live_path = os.path.join(root, 'data', 'live.json')
    prev = _load(live_path, {})
    if not products:
        raise GuardError('0 products read')
    cur = {}
    for p in products:
        h = p.get('handle', '')
        if not SAFE.match(h):
            continue
        cur[str(p['id'])] = {'handle': h, 'title': p.get('title', ''), 'image': _cover(p)}
    gone_ids = sorted(i for i in prev if i not in cur)
    pend_path = os.path.join(root, 'data', 'pending-drop.json')
    if prev and len(gone_ids) > max(MIN_DROP, MAX_DROP * len(prev)):
        # A real mass removal (TJ pulls many listings) is accepted when the NEXT read shows the same missing set.
        if _load(pend_path, None) != gone_ids:
            _write(pend_path, gone_ids)
            raise GuardError(f'{len(gone_ids)} of {len(prev)} pairs missing in one read: held until the next read agrees')
    if os.path.exists(pend_path):
        os.remove(pend_path)

    live_handles = {v['handle'] for v in cur.values()}
    by_title = {}
    for v in cur.values():
        by_title.setdefault(_norm(v['title']), v['handle'])
    result = {'gone': [], 'moved': [], 'twin': [], 'back': []}

    for i, old in prev.items():
        h = old['handle']
        if h in live_handles:
            continue
        if i in cur:  # same product, new handle
            _write(_gone_path(root, h), {'handle': h, 'status': 'moved', 'to': cur[i]['handle'], 'title': old['title'], 'gone_at': now})
            result['moved'].append(h)
            continue
        twin = by_title.get(_norm(old['title']))
        if twin:
            _write(_gone_path(root, h), {'handle': h, 'status': 'twin', 'to': twin, 'title': old['title'], 'gone_at': now})
            result['twin'].append(h)
            continue
        img = _mirror(root, h, old.get('image', ''), download)
        _write(_gone_path(root, h), {'handle': h, 'status': 'sold', 'title': old['title'], 'image': img, 'gone_at': now})
        result['gone'].append(h)

    gdir = os.path.join(root, 'docs', 'gone')
    if os.path.isdir(gdir):
        for f in os.listdir(gdir):
            h = f[:-5] if f.endswith('.json') else None
            if h and h in live_handles:
                os.remove(os.path.join(gdir, f))
                img = os.path.join(root, 'docs', 'img', h + '.jpg')
                if os.path.exists(img):
                    os.remove(img)
                result['back'].append(h)

    _write(live_path, cur)
    os.makedirs(gdir, exist_ok=True)
    return result


def backfill(root, rows, now, download=_download):
    """Pairs that left before the job existed: rows of {handle, title, image}. Live handles are skipped."""
    cur = _load(os.path.join(root, 'data', 'live.json'), {}).values()
    live = {v['handle'] for v in cur}
    by_title = {}
    for v in cur:
        by_title.setdefault(_norm(v['title']), v['handle'])
    n = 0
    for r in rows:
        h = r.get('handle', '')
        if not SAFE.match(h) or h in live or os.path.exists(_gone_path(root, h)):
            continue
        twin = by_title.get(_norm(r.get('title', '')))
        if twin:
            _write(_gone_path(root, h), {'handle': h, 'status': 'twin', 'to': twin, 'title': r.get('title', ''), 'gone_at': now, 'backfilled': True})
            n += 1
            continue
        img = _mirror(root, h, r.get('image', ''), download)
        _write(_gone_path(root, h), {'handle': h, 'status': 'sold', 'title': r.get('title', ''), 'image': img, 'gone_at': now, 'backfilled': True})
        n += 1
    return n


def main():
    root = os.path.dirname(os.path.abspath(__file__))
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    if len(sys.argv) > 2 and sys.argv[1] == '--backfill':
        print('backfilled', backfill(root, json.load(open(sys.argv[2])), now))
        return
    try:
        products = fetch_products()
        r = run(root, products, now)
    except GuardError as e:
        print('GUARD:', e, file=sys.stderr)
        sys.exit(2)
    print(f'live {len(products)} · sold {len(r["gone"])} · moved {len(r["moved"])} · twin {len(r["twin"])} · back {len(r["back"])}')
    for k, v in r.items():
        for h in v:
            print(k, h)


if __name__ == '__main__':
    main()
