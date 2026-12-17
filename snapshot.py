#!/usr/bin/env python3
"""Kix & Sole gone-pair snapshots for the store's 404 page.

Every run reads the live product list (kixandsole.com/products.json, all pages). data/live.json keeps each live pair
(by product id): handle, title, cover image. docs/gone/<handle>.json is served by GitHub Pages to the theme's
assets/gone-pair.js:
  status "gone"  — off the store (photo mirrored to docs/img/<handle>.jpg; the page shows it under a SOLD OUT band).
                   The store cannot tell a sale from a pair TJ pulled (Draft), so the record never says "sold".
  status "moved" — same product id live under a new handle (page sends the shopper there)
  status "twin"  — a different live product has the exact same title (a deleted duplicate; page sends the shopper there)
A pair missing from the list goes to data/missing.json first. It becomes "gone" only when the NEXT read misses it too
AND the store answers 404 for /products/<handle>.js; a 200 or an error keeps it waiting. Every run re-checks old
records (a relisted copy turns "gone" into "twin"; a twin/moved record whose target is CONFIRMED gone turns "gone"),
and a handle live again loses
its record. GUARD: a read error or 0 products → GuardError, nothing written.
Plan: Kix plans/SOLD-PAIR-SYSTEM-PLAN-2026-12-17.md §8–9. Tests: tests/test_snapshot.py.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

STORE = 'https://kixandsole.com'
UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'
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


def _probe(handle):
    """HTTP status the storefront gives /products/<handle>.js (404 = not on the store: deleted or Draft)."""
    req = urllib.request.Request(f'{STORE}/products/{handle}.js', headers={'User-Agent': UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        if e.code in (404, 200):
            return e.code
        raise


def _norm(t):
    return re.sub(r'\s+', ' ', (t or '').strip().lower())


def _twin_key(t):
    """Two listings are copies of one pair only when the shared title names the size (else: maybe another size)."""
    n = _norm(t)
    return n if re.search(r'\bsize\b', n) else None


def _ts(t):
    return time.mktime(time.strptime(t, '%Y-%m-%dT%H:%M:%SZ'))


STUCK_H = 6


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


def _rec(root, h):
    return _load(_gone_path(root, h), None)


def _drop(root, h):
    for p in (_gone_path(root, h), os.path.join(root, 'docs', 'img', h + '.jpg')):
        if os.path.exists(p):
            os.remove(p)


def _mark_gone(root, h, title, image, now, download, extra=None):
    img = _mirror(root, h, image, download) if image and not image.startswith('img/') else (image or '')
    rec = {'handle': h, 'status': 'gone', 'title': title, 'image': img, 'gone_at': now}
    rec.update(extra or {})
    _write(_gone_path(root, h), rec)


def _img(root, h, url, download):
    return _mirror(root, h, url, download) if url and not url.startswith('img/') else (url or '')


def stuck(root, now):
    """Pairs waiting more than STUCK_H hours because the store check keeps erroring (not because it answers 200)."""
    m = _load(os.path.join(root, 'data', 'missing.json'), {})
    return sorted(v['handle'] for v in m.values()
                  if v.get('probe') == 'error' and v.get('first_missed') and _ts(now) - _ts(v['first_missed']) > STUCK_H * 3600)


def run(root, products, now, download=_download, probe=_probe, pause=0.5):
    live_path = os.path.join(root, 'data', 'live.json')
    miss_path = os.path.join(root, 'data', 'missing.json')
    prev = _load(live_path, {})
    missing = _load(miss_path, {})
    if not products:
        raise GuardError('0 products read')
    cur = {}
    for p in products:
        h = p.get('handle', '')
        if not SAFE.match(h):
            continue
        cur[str(p['id'])] = {'handle': h, 'title': p.get('title', ''), 'image': _cover(p)}
    live_handles = {v['handle'] for v in cur.values()}
    by_title = {}
    for v in cur.values():
        k = _twin_key(v['title'])
        if k:
            by_title.setdefault(k, v['handle'])
    result = {'gone': [], 'moved': [], 'twin': [], 'back': [], 'pending': []}

    def settle(h, old):
        twin = by_title.get(_twin_key(old['title']))
        if twin and twin != h:
            _write(_gone_path(root, h), {'handle': h, 'status': 'twin', 'to': twin, 'title': old['title'],
                                         'image': _img(root, h, old.get('image', ''), download), 'gone_at': now})
            result['twin'].append(h)
        else:
            _mark_gone(root, h, old['title'], old.get('image', ''), now, download)
            result['gone'].append(h)

    # 1. Same product id live under a new handle: a fact, recorded at once.
    for i, old in prev.items():
        if i in cur and cur[i]['handle'] != old['handle']:
            _write(_gone_path(root, old['handle']), {'handle': old['handle'], 'status': 'moved', 'to': cur[i]['handle'],
                                                     'title': old['title'], 'image': _img(root, old['handle'], old.get('image', ''), download),
                                                     'gone_at': now})
            result['moved'].append(old['handle'])

    # 2. Missing pairs: waiting since an earlier read → check with the store; new → wait one read.
    new_missing = {}
    for i, old in {**missing, **{k: v for k, v in prev.items() if k not in cur}}.items():
        h = old['handle']
        if i in cur or h in live_handles:
            continue
        if i not in missing:
            new_missing[i] = {**old, 'first_missed': now}
            result['pending'].append(h)
            continue
        if pause:
            time.sleep(pause)
        try:
            st = probe(h)
        except Exception:
            st = None
        if st == 404:
            settle(h, old)
        else:
            new_missing[i] = {**old, 'first_missed': old.get('first_missed', now), 'probe': 'error' if st is None else str(st)}
            result['pending'].append(h)

    # 3. Re-check every older record against this read.
    gdir = os.path.join(root, 'docs', 'gone')
    done = set(result['gone'] + result['twin'] + result['moved'])
    if os.path.isdir(gdir):
        for f in sorted(os.listdir(gdir)):
            if not f.endswith('.json'):
                continue
            h = f[:-5]
            if h in live_handles:
                _drop(root, h)
                result['back'].append(h)
                continue
            if h in done:
                continue
            rec = _rec(root, h)
            if not rec:
                continue
            st = rec.get('status')
            if st == 'sold':  # records written before 2026-12-17 A2 fix
                rec['status'] = st = 'gone'
                _write(_gone_path(root, h), rec)
            if st == 'gone':
                twin = by_title.get(_twin_key(rec.get('title', '')))
                if twin:
                    _write(_gone_path(root, h), {**rec, 'status': 'twin', 'to': twin})
                    result['twin'].append(h)
            elif st in ('twin', 'moved') and rec.get('to') not in live_handles:
                moved_to = next((v['handle'] for k, v in cur.items() if prev.get(k, {}).get('handle') == rec.get('to')), None)
                twin = by_title.get(_twin_key(rec.get('title', ''))) if st == 'twin' else None
                to_rec = _rec(root, rec.get('to', '')) if SAFE.match(rec.get('to', '')) else None
                if moved_to:
                    _write(_gone_path(root, h), {**rec, 'status': 'moved', 'to': moved_to})
                elif twin:
                    _write(_gone_path(root, h), {**rec, 'status': 'twin', 'to': twin})
                elif to_rec and to_rec.get('status') == 'gone':  # its target is confirmed gone (two reads + 404)
                    _mark_gone(root, h, rec.get('title', ''), rec.get('image', ''), now, download,
                               {k: rec[k] for k in ('backfilled',) if k in rec})
                    result['gone'].append(h)

    _write(live_path, cur)
    _write(miss_path, new_missing)
    os.makedirs(gdir, exist_ok=True)
    return result


def backfill(root, rows, now, download=_download):
    """Pairs that left before the job existed: rows of {handle, title, image}. Live handles are skipped."""
    cur = _load(os.path.join(root, 'data', 'live.json'), {}).values()
    live = {v['handle'] for v in cur}
    by_title = {}
    for v in cur:
        k = _twin_key(v['title'])
        if k:
            by_title.setdefault(k, v['handle'])
    n = 0
    for r in rows:
        h = r.get('handle', '')
        if not SAFE.match(h) or h in live or os.path.exists(_gone_path(root, h)):
            continue
        k = _twin_key(r.get('title', ''))
        twin = by_title.get(k) if k else None
        if twin:
            _write(_gone_path(root, h), {'handle': h, 'status': 'twin', 'to': twin, 'title': r.get('title', ''), 'image': r.get('image', ''), 'gone_at': now, 'backfilled': True})
            n += 1
            continue
        _mark_gone(root, h, r.get('title', ''), r.get('image', ''), now, download, {'backfilled': True})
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
    s = stuck(root, now)
    print(f'live {len(products)} · gone {len(r["gone"])} · moved {len(r["moved"])} · twin {len(r["twin"])} · back {len(r["back"])} · waiting {len(r["pending"])}')
    for k, v in r.items():
        for h in v:
            print(k, h)
    if s:
        print(f'STUCK: {len(s)} pair(s) waiting over {STUCK_H} h because the store check keeps failing:', ' '.join(s), file=sys.stderr)
        sys.exit(3)


if __name__ == '__main__':
    main()
