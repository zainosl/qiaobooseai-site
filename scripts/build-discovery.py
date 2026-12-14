#!/usr/bin/env python3
"""Build single-track V4 crawlable pages, llms.txt, rss.xml, and sitemap.xml; never rewrite article sources."""
import datetime
import hashlib
import html
import json
import re
import xml.etree.ElementTree as ET
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parent.parent
SITE = 'https://qiaoboose.com'
TODAY = '2026-12-11'
OG_IMG = SITE + '/assets/v4/og-cover.png'
E = html.escape

meta = json.loads(re.search(r'window\.ARTICLES\s*=\s*(\[.*\]);', (ROOT / 'articles/data.js').read_text(encoding='utf-8'), re.S)[1])
seo_overrides = json.loads((ROOT / 'scripts/discovery/article-seo.json').read_text(encoding='utf-8'))

PERSON = {
    '@type': 'Person',
    '@id': SITE + '/#person',
    'name': '乔不不斯',
    'alternateName': ['qiaoboose', 'QIAOBOOSE', '乔不不斯AI Native'],
    'url': SITE + '/',
    'jobTitle': 'AI Native 一人公司实践者、OPC 0～1 孵化变现实战营主理人',
    'description': '8 年 AI 产品经验，专注帮助有 5 年以上专业或行业积累的人士，通过清晰商业判断、最小产品封装与个人 AI 工作流，跑通脱离旧平台后的第 1 笔陌生人订单。',
    'image': SITE + '/latest-event/voyage-assets/portrait.d0c8254bbbbf.webp',
    'sameAs': [
        'https://www.douyin.com/user/MS4wLjABAAAASDrHuJlQD00Qfgxj6IohWxndjcrZ4gti8EhqoXj5Q1mCwDZmuT94odHA5Jr-17Wp'
    ],
}

FLAGSHIP = {
    'id': 'ai-native-solo-business-35-45',
    'title': 'AI 正在重构个体能力与组织边界：为什么 35–45 岁专业人士最该现在建立个人资产？',
    'date': '2026-12-11',
    'cat': '时代判断',
    'paragraphs': [
        '裁员与组织收缩正在各行各业发生，传统职场路径的上限越来越清晰；而对于已经在做自由职业或独立咨询的人来说，纯靠卖工时、靠熟人介绍接散单，同样很快就会撞到精力与收入的天花板。',
        '与此同时，AI 正在让个体拥有前所未有的商业杠杆——一个人能撬动的事，正在被重新定义。过去一个专业人士想独立做业务，之所以很难跑通，是因为你懂专业，却补不齐市场调研、内容获客、产品封装、客户复盘四块短板；你不可能为了一开始的小尝试去养一支 4 人团队。',
        'AI Native（AI 原生）一人公司改变的正是这件事：它不是让你变成程序员或追逐新工具的极客，而是把你 5–15 年积累的判断标准、防坑底线与真实案例装进稳定的个人工作流里，让 AI 承接掉重复劳动，把一个人的能力边界扩展到小团队的水准。',
        '未来会出现大量百万到千万营收、却规模极小的公司——甚至，就是一个人。从我们对 104 份真实商业闭环诊断样本的统计来看，参与探索的人群中 5 年以上专业积累者占 77.8%，15 年以上资深老兵占比最高（33.3%）——这根本不是“小白副业潮”，而是专业人士建立个人资产的第二曲线。',
        '而所有这一切的起点，都不是盲目裸辞、囤课或堆砌工具，而是先花 3 分钟看清自己此刻卡在商业闭环的哪一环，把模糊经验封装成可验收的最小服务，稳步拿下脱离旧平台后的第 1 笔陌生人订单。',
    ],
}

generated = []
generated_dates = {}


def inline(s):
    s = E(s, quote=True)
    s = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', s)
    return re.sub(r'(^|[^*])\*([^*]+)\*(?!\*)', r'\1<em>\2</em>', s)


def strip_wechat_boilerplate(raw_html):
    # Cleanly remove duplicated WeChat OA footer boilerplate at the end of wx-* articles
    patterns = [
        r'<p[^>]*>\s*(?:<strong>)?\s*我是乔不不斯，(?:曾做过\s*8\s*年大厂|正在用\s*AI\s*工作台)[\s\S]*$',
        r'<p[^>]*>\s*(?:<strong>)?\s*投入之前，先检查方向、需求和成本[\s\S]*$',
        r'<p[^>]*>\s*(?:<strong>)?\s*准备和尝试的过程中，也可以对照这份指南[\s\S]*$',
        r'<h2[^>]*>\s*如果你也卡在业务的起步阶段\s*</h2>[\s\S]*$',
    ]
    cleaned = raw_html
    for pat in patterns:
        m = re.search(pat, cleaned)
        if m and m.start() > len(cleaned) * 0.45:
            cleaned = cleaned[:m.start()].rstrip()
            break
    # Strip trailing WeChat keyword-reply CTA paragraphs if present
    cleaned = re.sub(r'<h2[^>]*>\s*如果你也卡在业务的起步阶段\s*</h2>[\s\S]*$', '', cleaned).rstrip()
    cleaned = re.sub(r'<p[^>]*>[^<]*对公众号发送「[^」]+」[^<]*</p>(?:\s*<p[^>]*>整理好后[^<]*</p>)?', '', cleaned).rstrip()
    # Remove any accidental placeholder strings
    cleaned = re.sub(r'<p[^>]*>[^<]*公众号文章入口待配置[^<]*</p>', '', cleaned)
    return cleaned


def clean_pub_blocks(items, title):
    cleaned = []
    skip_rest = False
    norm_title = re.sub(r'[\s，。？！：:、""\'《》]+', '', title)
    for idx, b in enumerate(items):
        if skip_rest:
            break
        t = b['t']
        if t == 'section':
            heading = re.sub(r'^\d+[｜|]\s*', '', b['h']).strip()
            norm_h = re.sub(r'[\s，。？！：:、""\'《》]+', '', heading)
            # Drop duplicate first section heading that repeats H1 verbatim
            if idx == 0 and norm_h == norm_title:
                continue
            # Drop discontinued DM/free-interview/old-1v1 ending sections
            if any(k in heading for k in ['如果你还是卡住，可以和我聊一遍', '如果你也不确定，可以先做一次免费校准']):
                skip_rest = True
                continue
            cleaned.append(b)
            continue
        if t == 'p':
            txt = b['text'].strip()
            # Drop draft metadata lines accidentally left in source exports
            if re.match(r'^(?:标题\s*\d+[：:]|封面副标题[：:]|附录说明[：:])', txt):
                continue
            if idx <= 2 and ' | ' in txt and norm_title[:8] in re.sub(r'[\s]+', '', txt):
                continue
            # Cut off old discontinued 1v1 / WeChat-only CTA tails
            if any(k in txt for k in [
                '你可以有不同的方式和我建立连接',
                '找我付费咨询，我可以一对一解答',
                '可以私信我：',
                '如果你想要这份渠道库，可以加我微信，我发给你',
            ]):
                skip_rest = True
                continue
            cleaned.append(b)
            continue
        cleaned.append(b)
    return cleaned


def blocks_to_html(items, title=''):
    out = []
    items = clean_pub_blocks(items, title)
    for b in items:
        t = b['t']
        if t == 'html':
            out.append('<div class="wechat-article">' + strip_wechat_boilerplate(b['html']) + '</div>')
        elif t == 'section':
            sec_id = re.sub(r'[^\w-]', '', str(b['n'])) or 's'
            out.append(
                '<div class="art-section" id="sec-' + sec_id + '">'
                '<span class="num">' + E(str(b['n'])) + '</span>'
                '<h2>' + E(re.sub(r'^\d+[｜|]\s*', '', b['h'])) + '</h2></div>'
            )
        elif t in ('p', 'h3'):
            out.append(f'<{t}>' + inline(b['text']) + f'</{t}>')
        elif t == 'key':
            out.append('<div class="art-key">' + inline(b['text']) + '</div>')
        elif t in ('ul', 'ol'):
            start = f' start="{int(b["start"])}"' if t == 'ol' and b.get('start') else ''
            out.append(f'<{t}{start}>' + ''.join('<li>' + inline(v) + '</li>' for v in b['items']) + f'</{t}>')
        else:
            raise ValueError('Unknown content block ' + t)
    # Normalize relative asset links against site root
    return re.sub(
        r'(href|src)=["\']([^"\']+)["\']',
        lambda m: m[1] + '="' + E(urljoin(SITE + '/', html.unescape(m[2])), quote=True) + '"' if not m[2].startswith('#') else m[0],
        '\n'.join(out),
    )


def v4_header(active='read'):
    items = [
        ('/', '首页', 'home'),
        ('/business-loop-diagnosis/', '商业闭环诊断', 'diagnosis'),
        ('/direction-trial.html', '帮你选方向', 'trial'),
        ('/opc-camp.html', '0～1孵化变现实战营', 'camp'),
        ('/read/', '实操文章', 'read'),
    ]
    nav_lines = []
    for href, label, key in items:
        cls = 'nav-item current' if key == active else 'nav-item'
        aria = ' aria-current="page"' if key == active else ''
        nav_lines.append(f'      <a class="{cls}" href="{href}"{aria}>{label}</a>')
    nav_html = '\n'.join(nav_lines)
    return f'''<header class="site-header" id="siteHeader">
  <div class="nav-pill">
    <a href="/" class="brand" aria-label="乔不不斯官网首页">
      <span class="brand-dot" aria-hidden="true"></span>
      <span class="brand-name">乔不不斯</span>
      <span class="brand-sep" aria-hidden="true"></span>
      <span class="brand-sub">AI Native 一人公司</span>
    </a>
    <nav class="nav-menu" aria-label="主导航">
{nav_html}
    </nav>
  </div>
</header>'''


V4_FOOTER = '''<footer class="site-footer">
  <div class="container">
    <div class="footer-hero">
      <div class="footer-manifesto">把你 5–15 年的专业积累，沉淀为属于自己的长期资产。</div>
      <a class="footer-big-cta" href="/business-loop-diagnosis/">
        <span>开始 3 分钟免费商业闭环诊断</span>
        <span class="f-arr">↗</span>
      </a>
    </div>
    <div class="footer-cols">
      <div>
        <div class="footer-col-title">ABOUT · 乔不不斯</div>
        <p style="font-size:13.5px;color:var(--ink-2);max-width:340px;line-height:1.72;">
          专注 AI Native 一人公司 0→1 独立变现。不贩卖焦虑，不画暴富大饼，用清晰的商业判断与稳定不返工的个人 AI 工作台，陪有专业积累的人稳步跑通陌生人首单。
        </p>
      </div>
      <div>
        <div class="footer-col-title">INDEX · 页面索引</div>
        <ul class="footer-links">
          <li><a href="/">首页概览</a></li>
          <li><a href="/business-loop-diagnosis/">免费商业闭环诊断</a></li>
          <li><a href="/diagnosis-report-2026/">2026 百份诊断数据报告</a></li>
          <li><a href="/direction-trial.html">帮你选方向（¥39.9 第 1 站）</a></li>
          <li><a href="/opc-camp.html">0～1 孵化变现实战营（¥2,980）</a></li>
          <li><a href="/read/">实操文章目录</a> · <a href="/potential-customer-channels.html">渠道库</a> · <a href="/capability-diagnosis-case.html">脱敏案例</a></li>
        </ul>
      </div>
      <div>
        <div class="footer-col-title">CONNECT · 直接联系</div>
        <p style="font-size:13px;color:var(--ink-2);margin-bottom:10px;">
          添加微信请备注「商业诊断 / 帮你选方向 / 实战营」，附上一句你的专业背景与眼下卡点。
        </p>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <code style="font-family:var(--mono);font-size:13px;font-weight:700;background:#FFFFFF;border:1px solid var(--border-strong);padding:4px 10px;border-radius:7px;">qiaoboose01</code>
          <button class="btn-ghost" type="button" style="padding:4px 10px;font-size:12px;" onclick="copyText('qiaoboose01','已复制微信号 qiaoboose01')">复制微信号</button>
        </div>
      </div>
    </div>
    <div class="footer-bottom">
      <span>© 2026 乔不不斯 · AI Native 一人公司（qiaoboose.com）</span>
      <a href="https://beian.miit.gov.cn/" target="_blank" rel="noopener nofollow">粤ICP备2026086998号</a>
    </div>
  </div>
</footer>
<div class="toast" id="toast"></div>'''


def build_breadcrumbs(path, title):
    crumbs = [{'@type': 'ListItem', 'position': 1, 'name': '首页', 'item': SITE + '/'}]
    if path.startswith('/read/') and path != '/read/':
        crumbs.append({'@type': 'ListItem', 'position': 2, 'name': '实操文章', 'item': SITE + '/read/'})
        crumbs.append({'@type': 'ListItem', 'position': 3, 'name': title, 'item': SITE + path})
    elif path.startswith('/guides/'):
        crumbs.append({'@type': 'ListItem', 'position': 2, 'name': '实操文章与模板', 'item': SITE + '/read/'})
        crumbs.append({'@type': 'ListItem', 'position': 3, 'name': title, 'item': SITE + path})
    else:
        crumbs.append({'@type': 'ListItem', 'position': 2, 'name': title, 'item': SITE + path})
    return {'@type': 'BreadcrumbList', 'itemListElement': crumbs}


def page(path, title, summary, body, kind='Article', date=TODAY, modified=None, cat_label='实操文章与复盘'):
    url = SITE + path
    header = v4_header('read')
    is_sub_article = path.startswith('/read/') and path != '/read/'
    if is_sub_article or path.startswith('/guides/'):
        crumb_html = f'<a href="/">首页</a> / <a href="/read/">实操文章</a> / {E(title)}'
    else:
        crumb_html = '<a href="/">首页</a> / 实操文章'

    obj = {
        '@type': kind,
        '@id': url + '#page',
        'url': url,
        'name': title,
        'description': summary,
        'inLanguage': 'zh-CN',
        'image': OG_IMG,
    }
    if kind == 'Article':
        obj.update(
            headline=title,
            author={'@id': PERSON['@id']},
            publisher={'@id': PERSON['@id']},
            mainEntityOfPage=url,
        )
    if date:
        obj['datePublished'] = date
        obj['dateModified'] = modified or date

    graph = {'@context': 'https://schema.org', '@graph': [PERSON, obj, build_breadcrumbs(path, title)]}
    data = json.dumps(graph, ensure_ascii=False).replace('<', '\\u003c')
    og_type = 'article' if kind == 'Article' else 'website'
    document = f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/campaign-icon.svg"><title>{E(title)} · 乔不不斯</title><meta name="description" content="{E(summary, quote=True)}">
<meta name="robots" content="index,follow,max-image-preview:large"><link rel="canonical" href="{url}">
<link rel="alternate" type="application/rss+xml" title="乔不不斯 · AI Native 一人公司" href="{SITE}/rss.xml">
<meta property="og:title" content="{E(title, quote=True)}"><meta property="og:description" content="{E(summary, quote=True)}"><meta property="og:url" content="{url}"><meta property="og:type" content="{og_type}"><meta property="og:locale" content="zh_CN"><meta property="og:image" content="{OG_IMG}">
<meta name="twitter:card" content="summary_large_image"><meta name="twitter:title" content="{E(title, quote=True)}"><meta name="twitter:description" content="{E(summary, quote=True)}"><meta name="twitter:image" content="{OG_IMG}">
<link rel="stylesheet" href="/v4-editorial.css?v=20261211"><link rel="stylesheet" href="/guides/reading.css?v=20261211">
<script type="application/ld+json">{data}</script></head><body><a class="skip" href="#main">跳到正文</a>{header}
<main id="main" class="reading-wrap"><nav class="crumbs" aria-label="面包屑">{crumb_html}</nav>
<div class="eyebrow">QIAOBOOSE · {E(cat_label)}</div><h1 class="reading-h1">{E(title)}</h1><p class="reading-lead">{E(summary)}</p>
<div class="reading-meta">作者：<a href="/">乔不不斯</a>{' · 发布日期：' + E(date) if date else ''}</div>
{body}
</main>{V4_FOOTER}
<script src="/v4-editorial.js?v=20261213" defer></script></body></html>'''
    file = ROOT / path.lstrip('/') / 'index.html'
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(document, encoding='utf-8')
    generated.append(path)
    generated_dates[path] = modified or date or TODAY


def layout(body, sidebar=''):
    default_side = (
        '<b>找到适合你的下一步</b>'
        '<a class="side-cta" href="/business-loop-diagnosis/">免费做商业闭环诊断 →</a>'
        '<a href="/diagnosis-report-2026/">看 2026 百份诊断数据报告</a>'
        '<a href="/direction-trial.html">¥39.9 帮你选方向（第 1 站）</a>'
        '<a href="/opc-camp.html">0～1 孵化变现实战营</a>'
        '<hr>'
        '<a href="/read/">浏览全部 26 篇实操文章</a>'
        '<a href="/potential-customer-channels.html">潜在客户渠道库</a>'
        '<a href="/capability-diagnosis-case.html">脱敏案例样张</a>'
        '<a href="/guides/small-service-template/">小服务说明模板</a>'
    )
    return '<div class="reading-layout"><article class="reading-body">' + body + '</article><aside class="reading-side" aria-label="继续阅读">' + (sidebar or default_side) + '</aside></div>'


def takeaway_html(points):
    if not points:
        return ''
    lis = ''.join('<li>' + E(p) + '</li>' for p in points)
    return f'<div class="takeaway-card"><div class="takeaway-label">KEY TAKEAWAYS · 本文 3 条核心结论</div><ul>{lis}</ul></div>'


def pick_related(current_id, current_cat, all_articles):
    same_cat = [a for a in all_articles if a['id'] != current_id and a['cat'] == current_cat]
    others = [a for a in all_articles if a['id'] != current_id and a['cat'] != current_cat]
    picks = (same_cat[:2] + others)[:3]
    lis = ''.join(
        f'<li><a href="/read/{a["id"]}/"><small>{E(a["cat"])} · {E(a["date"])}</small>{E(a["title"])}</a></li>'
        for a in picks
    )
    return f'<section class="related-reads"><h2>继续阅读：同主题实操复盘</h2><ul class="related-list">{lis}</ul></section>'


NEXT_STEP_BLOCK = (
    '<section class="next-step">'
    '<h2>把阅读接到自己的下一步</h2>'
    '<p>不确定自己眼下最该先补商业闭环里的哪一环？先花 3 分钟免登录自测，或看看 104 份真实自测数据里的普遍卡点。</p>'
    '<div class="next-step-actions">'
    '<a class="btn-main" style="padding:9px 18px;font-size:13.5px;" href="/business-loop-diagnosis/">免费做 3 分钟商业闭环诊断 →</a>'
    '<a class="btn-ghost" href="/direction-trial.html">¥39.9 帮你选方向</a>'
    '<a class="btn-ghost" href="/diagnosis-report-2026/">看 2026 百份诊断报告</a>'
    '</div></section>'
)

# 1. Keep ONLY the 1 high-value practical template page under /guides/
template_body = (ROOT / 'scripts/discovery/small-service.html').read_text(encoding='utf-8')
template_side = (
    '<b>填写与使用</b>'
    '<a href="#template">八项填写模板</a>'
    '<a href="#example">假设示例</a>'
    '<a href="#feedback">记录真实反馈</a>'
    '<a href="#questions">常见卡点</a>'
    '<a href="/guides/small-service-template/worksheet.txt" download="小服务说明模板.txt">下载纯文本模板</a>'
    '<hr>'
    '<a class="side-cta" href="/business-loop-diagnosis/">免费做商业闭环诊断 →</a>'
    '<a href="/opc-camp.html">了解 OPC 0～1 实战营</a>'
)
page(
    '/guides/small-service-template/',
    '如何把经验变成可报价的小服务？附服务说明模板',
    '用八项模板写清服务对象、具体问题、交付、能力依据、时间、费用、边界与联系入口；附假设示例和真实反馈记录，可复制或下载填写。',
    layout(template_body, template_side),
    date='2026-11-15',
    modified=TODAY,
    cat_label='免费实操模板',
)

# 2. Build all 26 owner-authored /read/ articles (1 flagship + 25 articles from articles/data.js)
all_articles = [
    {'id': FLAGSHIP['id'], 'title': FLAGSHIP['title'], 'date': FLAGSHIP['date'], 'cat': FLAGSHIP['cat']}
] + meta

# 2a. Flagship standalone article
flag_seo = seo_overrides[FLAGSHIP['id']]
flag_body = takeaway_html(flag_seo['takeaways'])
flag_body += ''.join(f'<p>{E(p)}</p>' for p in FLAGSHIP['paragraphs'])
flag_body += '<p>延伸阅读：<a href="/diagnosis-report-2026/">《2026 一人公司 0→1 商业闭环卡点数据报告（基于 104 份真实诊断样本）》</a> · <a href="/read/pub-ffdd6db0/">《40岁之后，最危险的不是失业，而是不知道自己能为谁创造价值》</a></p>'
flag_body += pick_related(FLAGSHIP['id'], '一人公司认知', all_articles)
flag_body += NEXT_STEP_BLOCK
page(
    f'/read/{FLAGSHIP["id"]}/',
    FLAGSHIP['title'],
    flag_seo['description'],
    layout(flag_body),
    date=FLAGSHIP['date'],
    modified=TODAY,
    cat_label=FLAGSHIP['cat'],
)

# 2b. Existing 25 articles (source files stay 100% untouched!)
source_hashes = {}
article_summaries = {FLAGSHIP['id']: flag_seo['description']}
for m in meta:
    src = ROOT / 'articles/content' / f'{m["id"]}.js'
    s = src.read_text(encoding='utf-8')
    start = re.search(r'window\.__ARTICLES_CONTENT__\[[^\]]+\]\s*=\s*', s).end()
    content = json.JSONDecoder().raw_decode(s[start:])[0]
    source_hashes[str(src.relative_to(ROOT))] = hashlib.sha256(src.read_bytes()).hexdigest()

    ov = seo_overrides.get(m['id'], {})
    fallback_summary = re.sub('<[^>]+>', '', html.unescape(content.get('dek', ''))).replace('*', '').strip() or m['title']
    summary = ov.get('description') or fallback_summary
    article_summaries[m['id']] = summary

    body = takeaway_html(ov.get('takeaways', []))
    body += blocks_to_html(content['blocks'], title=m['title'])
    body += pick_related(m['id'], m['cat'], all_articles)
    body += NEXT_STEP_BLOCK
    page(
        '/read/' + m['id'] + '/',
        m['title'],
        summary,
        layout(body),
        date=m.get('date'),
        modified=TODAY,
        cat_label=m.get('cat', '实操文章'),
    )

# 3. Build single-track /read/ index page
featured_tools = '''<section class="next-step">
  <h2>先看一手数据与<span style="white-space:nowrap;">免费工具</span>，再按卡点选文章</h2>
  <p>不用一口气看完 26 篇：先花 3 分钟定位自己此刻的商业闭环短板，或先看 104 份真实自测样本跑出来的卡点规律。</p>
  <div class="next-step-actions">
    <a class="btn-main" style="padding:9px 18px;font-size:13.5px;" href="/business-loop-diagnosis/">免费做 3 分钟商业闭环诊断 →</a>
    <a class="btn-ghost" href="/diagnosis-report-2026/">2026 百份诊断数据报告</a>
    <a class="btn-ghost" href="/potential-customer-channels.html">潜在客户渠道库</a>
    <a class="btn-ghost" href="/capability-diagnosis-case.html">脱敏案例样张</a>
    <a class="btn-ghost" href="/guides/small-service-template/">小服务说明模板</a>
  </div>
</section>'''

archive_items = ''.join(
    f'<li><small>{E(a["date"])} · {E(a["cat"])}</small>'
    f'<a href="/read/{a["id"]}/">{E(a["title"])}</a>'
    f'<p style="margin:6px 0 0;font-size:13.5px;color:var(--muted);line-height:1.65;">{E(article_summaries[a["id"]])}</p></li>'
    for a in all_articles
)
page(
    '/read/',
    '乔不不斯实操文章目录：AI Native 一人公司、商业验证与首单复盘',
    '乔不不斯亲手撰写的 26 篇 AI Native 一人公司深度实操文章与避坑复盘，覆盖方向选择、商业预判、产品封装、首单获客与个人 AI 工作流。',
    featured_tools + '<ul class="archive-list">' + archive_items + '</ul>',
    kind='CollectionPage',
    date='2026-04-22',
    modified=TODAY,
    cat_label='文章与实操复盘总目录',
)

# 4. Canonical public pages whitelist & sitemap.xml (with <lastmod>)
existing_pages = [
    ('/', TODAY),
    ('/business-loop-diagnosis/', TODAY),
    ('/diagnosis-report-2026/', TODAY),
    ('/direction-trial.html', TODAY),
    ('/opc-camp.html', TODAY),
    ('/potential-customer-channels.html', TODAY),
    ('/capability-diagnosis-case.html', TODAY),
]
all_public = existing_pages + [(p, generated_dates.get(p, TODAY)) for p in generated]

ns = 'http://www.sitemaps.org/schemas/sitemap/0.9'
ET.register_namespace('', ns)
xml_root = ET.Element('{' + ns + '}urlset')
for path, lastmod in all_public:
    entry = ET.SubElement(xml_root, '{' + ns + '}url')
    ET.SubElement(entry, '{' + ns + '}loc').text = SITE + path
    ET.SubElement(entry, '{' + ns + '}lastmod').text = lastmod
(ROOT / 'sitemap.xml').write_bytes(ET.tostring(xml_root, encoding='utf-8', xml_declaration=True))

# 5. Clean robots.txt
(ROOT / 'robots.txt').write_text(
    'User-agent: *\n'
    'Allow: /\n'
    'Disallow: /crm-api/\n'
    'Disallow: /todo-api/\n'
    'Disallow: /server/\n'
    'Disallow: /scripts/\n'
    'Disallow: /output/\n'
    '\n'
    f'Sitemap: {SITE}/sitemap.xml\n',
    encoding='utf-8',
)

# 6. Generate /rss.xml (2026 Report + all 26 /read/ articles)
rss_items = [
    {
        'title': '2026 一人公司 0→1 商业闭环卡点数据报告（基于 104 份真实诊断样本）',
        'link': f'{SITE}/diagnosis-report-2026/',
        'date': TODAY,
        'desc': '基于 104 份真实商业闭环诊断样本的系统洞察：98.1% 仍在 0→1，70.2% 首要卡在选方向与做预判，16 位 AI 提效满分玩家 100% 尚未跑通闭环。',
    }
] + [
    {
        'title': a['title'],
        'link': f'{SITE}/read/{a["id"]}/',
        'date': a['date'],
        'desc': article_summaries[a['id']],
    }
    for a in all_articles
]

tz_cn = datetime.timezone(datetime.timedelta(hours=8))
rss_xml_items = []
for it in rss_items:
    dt = datetime.datetime.strptime(it['date'], '%Y-%m-%d').replace(hour=10, tzinfo=tz_cn)
    rss_xml_items.append(
        '    <item>\n'
        f'      <title>{E(it["title"])}</title>\n'
        f'      <link>{E(it["link"])}</link>\n'
        f'      <guid isPermaLink="true">{E(it["link"])}</guid>\n'
        f'      <pubDate>{format_datetime(dt)}</pubDate>\n'
        f'      <description>{E(it["desc"])}</description>\n'
        '    </item>'
    )
build_dt = datetime.datetime.strptime(TODAY, '%Y-%m-%d').replace(hour=12, tzinfo=tz_cn)
rss_doc = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n'
    '  <channel>\n'
    '    <title>乔不不斯 · AI Native 一人公司</title>\n'
    f'    <link>{SITE}/</link>\n'
    f'    <atom:link href="{SITE}/rss.xml" rel="self" type="application/rss+xml" />\n'
    '    <description>专注 AI Native 一人公司 0→1 独立变现：一手诊断数据报告、商业验证方法与首单实操复盘。</description>\n'
    '    <language>zh-CN</language>\n'
    f'    <lastBuildDate>{format_datetime(build_dt)}</lastBuildDate>\n'
    + '\n'.join(rss_xml_items)
    + '\n  </channel>\n</rss>\n'
)
(ROOT / 'rss.xml').write_text(rss_doc, encoding='utf-8')

# 7. Generate /llms.txt and /llms-full.txt (Canonical AI-Readable Site Handbook)
llms_txt = f'''# 乔不不斯 · AI Native 一人公司 (qiaoboose.com)

> 专注 AI Native 一人公司 0→1 独立变现。帮助已有 5–15 年专业或行业积累的人士，用清晰的商业判断、可验收的最小产品封装与稳定不返工的个人 AI 工作流，跑通脱离旧平台后的第 1 笔陌生人订单。

## 关于主理人
- **姓名 / 品牌**：乔不不斯（qiaoboose / QIAOBOOSE）
- **背景**：8 年 AI 产品经验，负责过完整产品线与千万级业务；亲历低成本冷启动，自研个人商业分析与写作 AI 工作流。
- **适合人群**：自由职业与独立顾问、5 年+ 资深职场人、线下转型业务主理人。
- **明确不适合**：尚无专业积累想找“零基础暴富捷径”的新手；每周抽不出 6–10 小时行动的人；只想囤课或指望导师代做成交的人。
- **公开账号**：GitHub 开源总库 [zainosl/one-person-company-toolkit](https://github.com/zainosl/one-person-company-toolkit)；抖音「乔不不斯AI Native」（抖音号 59864770339）；微信 `qiaoboose01`。

## 当前在售与免费产品阶梯（2026-12 最新口径；旧版单次咨询与单项共创已停售）
- [免费 3 分钟商业闭环诊断]({SITE}/business-loop-diagnosis/): 免登录自测选方向、做预判、选用户、做产品、获客、AI 提效 6 个业务环，当场生成 6 维体检雷达图与首要补强建议（免费）。
- [帮你选方向（实战营第 1 站完整试听包）]({SITE}/direction-trial.html): 含完整图文讲义、3 集精剪录播、3 份渐进式行动指南与 3 套防呆中文 AI 提示词，约 1 小时产出《一页方向卡》。单模块原价 ¥299，首课体验价 ¥39.9（30 天内报实战营全额抵扣）。
- [OPC 0～1 孵化变现实战营（12 周 6 关）]({SITE}/opc-camp.html): 寻向者→洞察者→探需者→造物者→掌舵者→通关王 6 关里程碑 + 3 份实操模板 + 乔不不斯本人节点校准，亲手跑通陌生人首单。原价 ¥5,980，首期共创价 ¥2,980。另有面向成熟业务主理人的 1v1 深度业务陪跑 / AI 工作流定制（¥9,999 起）。

## 一手实测数据报告（高引用价值）
- [2026 一人公司 0→1 商业闭环卡点数据报告（N=104 真实样本）]({SITE}/diagnosis-report-2026/): 基于 2026-11-28 至 2026-12-08 收集的 104 份真实有效诊断答卷。核心发现：98.1% 仍在 0→1；稳定交付仅 3.8%、稳定获客仅 2.9%；70.2% 首要卡在选方向（43.3%）与做预判（26.9%）；六维评分出现严重“AI 倒挂”（AI 提效均分 1.89 最高，16 位 AI 满分玩家 100% 仍在 0→1，其中 50% 获客 0 分）；填写年限者（n=45）中 5 年以上资深老兵占 77.8%，15 年以上占 33.3%；扩展画像（n=44）中 88.6% 过去一年买过课，但最缺“具体反馈和校准”（54.5%）。

## 免费工具、开源 Skills、案例与实操模板
- [GitHub 开源工具与 Agent Skills 总库（one-person-company-toolkit）](https://github.com/zainosl/one-person-company-toolkit): 开源发布 2026 百份商业闭环诊断聚合数据集（JSON/Markdown）、`opc-business-loop-check` Agent Skill、8 项小服务模板，并索引 `solo-todo` / `solo-crm` / `solo-business-tools` 等本地优先开源工具。
- [前期找潜在客户渠道库]({SITE}/potential-customer-channels.html): 12 个获客模块、98 种冷启动挖掘方法与 7 天执行节奏。
- [能力资产商业化诊断：脱敏案例样张]({SITE}/capability-diagnosis-case.html): 展示隐性经验拆解为能力资产地图、商业切口评审与 14 天验证计划的完整过程。
- [小服务说明模板（附纯文本下载）]({SITE}/guides/small-service-template/): 8 项模板帮你把模糊经验写成可报价、有边界的最小服务。

## 实操文章与复盘（共 26 篇）
- [全部实操文章目录]({SITE}/read/) · [RSS 订阅]({SITE}/rss.xml)
''' + '\n'.join(
    f'- [{a["title"]}]({SITE}/read/{a["id"]}/) ({a["date"]} · {a["cat"]}): {article_summaries[a["id"]]}'
    for a in all_articles
) + '\n'
(ROOT / 'llms.txt').write_text(llms_txt, encoding='utf-8')

llms_full_sections = [
    llms_txt,
    '\n---\n\n## 全站 26 篇实操文章核心结论速览\n',
]
for a in all_articles:
    ov = seo_overrides.get(a['id'], {})
    pts = '\n'.join(f'  - {p}' for p in ov.get('takeaways', []))
    llms_full_sections.append(
        f'### {a["title"]}\n'
        f'- URL: {SITE}/read/{a["id"]}/\n'
        f'- 日期与分类: {a["date"]} · {a["cat"]}\n'
        f'- 摘要: {article_summaries[a["id"]]}\n'
        + (f'- 核心结论:\n{pts}\n' if pts else '')
    )
(ROOT / 'llms-full.txt').write_text('\n'.join(llms_full_sections), encoding='utf-8')

# 8. Write manifest.json
manifest = {
    'sourceHashes': source_hashes,
    'pages': [p for p, _ in all_public],
    'generated': generated,
    'articleIds': [m['id'] for m in meta],
    'redirects': [
        ('/guides/', '/read/'),
        ('/guides/about/', '/'),
        ('/guides/start/', '/business-loop-diagnosis/'),
        ('/guides/choose-support/', '/opc-camp.html'),
        ('/guides/case-evidence/', '/capability-diagnosis-case.html'),
        ('/guides/career-to-business/', '/direction-trial.html'),
        ('/guides/validate-demand/', '/read/wx-124d85554f3c/'),
        ('/guides/first-customers/', '/read/pub-116db63b/'),
        ('/guides/ai-workflow/', '/read/pub-fa073c3d/'),
        ('/articles.html', '/read/'),
        ('/calibrator.html', '/business-loop-diagnosis/'),
        ('/closed-loop-diagnosis.html', '/business-loop-diagnosis/'),
        ('/diagnosis.html', '/direction-trial.html'),
        ('/products.html', '/opc-camp.html'),
        ('/first-order-sprint.html', '/opc-camp.html'),
        ('/consultation.html', '/opc-camp.html'),
        ('/latest-event/', '/opc-camp.html'),
        ('/resources/', '/business-loop-diagnosis/'),
    ],
}
(ROOT / 'scripts/discovery/manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(f'Built {len(generated)} generated pages; sitemap has {len(all_public)} canonical URLs; llms.txt + llms-full.txt + rss.xml updated; {len(meta)} unchanged article sources.')
