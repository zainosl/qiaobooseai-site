#!/usr/bin/env python3
"""Verify crawlability, internal links, source fidelity, metadata, schema, llms.txt, rss.xml and generated pages."""
import hashlib
import json
import subprocess
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
SITE = 'https://qiaoboose.com'
manifest = json.loads((ROOT / 'scripts/discovery/manifest.json').read_text(encoding='utf-8'))


class Doc(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.ids = set()
        self.h1 = 0
        self.canonical = []
        self.jsonld = []
        self.injson = False
        self.cur_json = []
        self.has_desc = False
        self.has_og_img = False
        self.has_favicon = False
        self.empty_img_src = 0

    def handle_starttag(self, t, a):
        d = dict(a)
        if 'id' in d:
            self.ids.add(d['id'])
        if t == 'h1':
            self.h1 += 1
        if t == 'link':
            rel = (d.get('rel') or '').lower()
            if rel == 'canonical':
                self.canonical.append(d.get('href'))
            if 'icon' in rel:
                self.has_favicon = True
        if t == 'meta':
            if (d.get('name') or '').lower() == 'description' and (d.get('content') or '').strip():
                self.has_desc = True
            if (d.get('property') or '').lower() == 'og:image' and (d.get('content') or '').strip():
                self.has_og_img = True
        if t == 'img' and 'src' in d and d['src'] == '':
            self.empty_img_src += 1
        if t in ('a', 'img', 'script', 'link'):
            v = d.get('href') or d.get('src')
            if v:
                self.links.append(v)
        if t == 'script' and d.get('type') == 'application/ld+json':
            self.injson = True
            self.cur_json = []

    def handle_endtag(self, t):
        if t == 'script' and self.injson:
            self.jsonld.append(json.loads(''.join(self.cur_json)))
            self.injson = False

    def handle_data(self, d):
        if self.injson:
            self.cur_json.append(d)


errors = []
checked = 0

for path in manifest['pages']:
    file = ROOT / (path.lstrip('/') + 'index.html' if path.endswith('/') else path.lstrip('/'))
    if not file.exists():
        errors.append(f'{path}: file missing')
        continue
    s = file.read_text(encoding='utf-8')
    d = Doc()
    d.feed(s)
    if d.h1 != 1:
        errors.append(f'{path}: expected 1 h1, got {d.h1}')
    if d.canonical != [SITE + path]:
        errors.append(f'{path}: canonical mismatch ({d.canonical})')
    if len(d.jsonld) < 1:
        errors.append(f'{path}: missing JSON-LD')
    if not d.has_desc:
        errors.append(f'{path}: missing meta description')
    if not d.has_og_img:
        errors.append(f'{path}: missing og:image')
    if not d.has_favicon:
        errors.append(f'{path}: missing favicon')
    if d.empty_img_src:
        errors.append(f'{path}: has empty img src=""')
    if 'noindex' in s:
        errors.append(f'{path}: unexpectedly noindex')
    if 'fonts.googleapis.com' in s:
        errors.append(f'{path}: loads blocked fonts.googleapis.com')
    for link in d.links:
        u = urlparse(link)
        if u.scheme and u.scheme not in ('http', 'https'):
            continue
        if u.netloc and u.netloc != 'qiaoboose.com':
            continue
        if u.fragment and not u.path:
            if u.fragment not in d.ids:
                errors.append(f'{path}: missing fragment {link}')
            continue
        target = (ROOT / unquote(u.path).lstrip('/')) if u.path.startswith('/') else file.parent / unquote(u.path)
        if not target.exists():
            errors.append(f'{path}: missing target {link}')
    checked += 1

for file, wanted in manifest['sourceHashes'].items():
    if hashlib.sha256((ROOT / file).read_bytes()).hexdigest() != wanted:
        errors.append('source changed ' + file)
    original = subprocess.check_output(['git', 'show', 'HEAD:' + file], cwd=ROOT)
    if original != (ROOT / file).read_bytes():
        errors.append('original article modified ' + file)

root = ET.parse(ROOT / 'sitemap.xml').getroot()
urls = [n.text for n in root.iter('{http://www.sitemaps.org/schemas/sitemap/0.9}loc')]
lastmods = [n.text for n in root.iter('{http://www.sitemaps.org/schemas/sitemap/0.9}lastmod')]
expected = [SITE + p for p in manifest['pages']]
if len(urls) != len(set(urls)) or set(urls) != set(expected):
    errors.append('sitemap inconsistent')
if len(lastmods) != len(urls):
    errors.append('sitemap missing lastmod entries')
if any(x in ' '.join(urls) for x in ('crm.html', 'todo.html', 'article.html?', '/scripts/', 'closed-loop-diagnosis.html', 'consultation.html')):
    errors.append('nonpublic/retired URL included in sitemap')

for extra_file in ['llms.txt', 'llms-full.txt', 'rss.xml', '404.html', 'robots.txt']:
    if not (ROOT / extra_file).exists() or (ROOT / extra_file).stat().st_size < 50:
        errors.append(f'missing or empty {extra_file}')

# Validate RSS XML syntax
try:
    rss_root = ET.parse(ROOT / 'rss.xml').getroot()
    rss_items = list(rss_root.iter('item'))
    if len(rss_items) < 25:
        errors.append(f'rss.xml has too few items ({len(rss_items)})')
except Exception as ex:
    errors.append(f'rss.xml invalid XML: {ex}')

if errors:
    raise SystemExit('\n'.join(errors))

print(json.dumps({
    'checkedPublicPages': checked,
    'generatedPages': len(manifest['generated']),
    'sitemapURLs': len(urls),
    'rssItems': len(rss_items),
    'llmsTxtBytes': (ROOT / 'llms.txt').stat().st_size,
    'articleSourcesUnchanged': len(manifest['sourceHashes']),
    'internalLinks': 'pass',
    'metadataAndSchema': 'pass',
}, ensure_ascii=False))
