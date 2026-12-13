#!/usr/bin/env python3
"""Verify the deployed page bytes, 301 redirects, llms.txt, rss.xml, and HTTP behavior."""
import concurrent.futures
import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path

root = Path(__file__).resolve().parents[2]
base = 'https://qiaoboose.com'
m = json.loads((root / 'scripts/discovery/manifest.json').read_text(encoding='utf-8'))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get(path, ua='Qiaoboose-SEO-Check/1.0', follow=True, host_base=base):
    if 'Qiaoboose-SEO-Check/' not in ua:
        ua += ' Qiaoboose-SEO-Check/1.0'
    req = urllib.request.Request(host_base + path, headers={'User-Agent': ua})
    opener = urllib.request.build_opener() if follow else urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=30) as r:
            return r.status, r.url, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.url, dict(e.headers), e.read()


def verify(path):
    status, url, headers, data = get(path)
    file = root / (path.lstrip('/') + 'index.html' if path.endswith('/') else path.lstrip('/'))
    assert status == 200, (path, status)
    assert hashlib.sha256(file.read_bytes()).digest() == hashlib.sha256(data).digest(), ('deployed bytes differ', path)
    return {'path': path, 'status': status, 'sha256': hashlib.sha256(data).hexdigest()}


with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
    results = list(ex.map(verify, m['pages']))

for path, wanted in [
    ('/robots.txt', 'User-agent:'),
    ('/sitemap.xml', '<urlset'),
    ('/llms.txt', 'qiaoboose.com'),
    ('/llms-full.txt', 'qiaoboose.com'),
    ('/rss.xml', '<rss'),
]:
    status, _, headers, data = get(path)
    assert status == 200 and wanted.encode() in data, (path, status)
    assert 'text/html' not in headers.get('Content-Type', ''), ('wrong media type', path)
    assert data == (root / path.lstrip('/')).read_bytes(), ('config mismatch', path)

# Verify www -> apex 301 redirect and /index.html -> / 301 redirect
w_status, _, w_headers, _ = get('/', follow=False, host_base='https://www.qiaoboose.com')
assert w_status == 301 and w_headers.get('Location') == base + '/', ('www redirect', w_status, w_headers.get('Location'))
idx_status, _, idx_headers, _ = get('/index.html', follow=False)
assert idx_status == 301 and idx_headers.get('Location') == base + '/', ('index.html redirect', idx_status, idx_headers.get('Location'))

# Verify retired pages -> 301 redirects
for old_path, target_path in m.get('redirects', []):
    r_status, _, r_headers, _ = get(old_path, follow=False)
    assert r_status == 301 and r_headers.get('Location') == base + target_path, ('retired redirect', old_path, r_status, r_headers.get('Location'))

for aid in m['articleIds']:
    status, url, _, data = get('/article.html?id=' + aid)
    assert status == 200 and url == base + '/read/' + aid + '/', ('legacy redirect', aid, url)

for path in ['/seo-nonexistent-20261211', '/guides/not-a-page/', '/scripts/discovery/manifest.json', '/output/']:
    assert get(path)[0] == 404, ('expected real 404', path)

for path in ['/crm.html', '/todo.html']:
    status, _, headers, _ = get(path)
    assert status == 200 and 'noindex' in headers.get('X-Robots-Tag', ''), ('tool indexing guard', path)

ev_status, _, _, _ = get('/api/track-event?e=verify_ping&src=verification')
assert ev_status == 204, ('event tracking beacon', ev_status)

downloads = ['/guides/small-service-template/worksheet.txt']
for path in downloads:
    status, _, headers, data = get(path)
    assert status == 200 and 'text/plain' in headers.get('Content-Type', ''), ('download response', path, status)
    assert data == (root / path.lstrip('/')).read_bytes(), ('download mismatch', path)

for ua in [
    'Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)',
    'Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)',
    'OAI-SearchBot/1.3; +https://openai.com/searchbot',
    'ClaudeBot/1.0; +claudebot@anthropic.com',
    'Baiduspider',
]:
    status, _, _, data = get('/diagnosis-report-2026/', ua)
    assert status == 200 and '104 份真实诊断样本'.encode() in data, ('crawler access', ua)

print(json.dumps({
    'pages': len(results),
    'robotSitemapLlmsRss': 'pass',
    'wwwRedirect': 'pass',
    'retiredRedirects': len(m.get('redirects', [])),
    'legacyArticleRedirects': len(m['articleIds']),
    'real404': 'pass',
    'privateToolNoindex': 'pass',
    'downloads': downloads,
    'crawlerUserAgentAccess': 'pass',
}, ensure_ascii=False, indent=2))
