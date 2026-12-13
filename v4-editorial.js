(() => {
  'use strict';

  /* Zero-cookie first-touch SEO/GEO attribution & WeChat conversion helper */
  const ATTR_KEY = 'qb_first_touch_v1';
  const ATTR_TTL_MS = 14 * 24 * 60 * 60 * 1000;
  const IS_LIVE_SITE = location.protocol === 'https:' && (location.hostname === 'qiaoboose.com' || location.hostname === 'www.qiaoboose.com');

  function cleanSlug(val) {
    return String(val || '').toLowerCase().replace(/[^a-z0-9_-]/g, '').slice(0, 32);
  }

  function classifyUtm(raw) {
    const u = String(raw || '').trim().toLowerCase();
    if (!u) return null;
    if (/^(chatgpt|openai)/.test(u)) return { source: 'ai-chatgpt', tag: 'AI' };
    if (/^perplexity/.test(u)) return { source: 'ai-perplexity', tag: 'AI' };
    if (/^(claude|anthropic)/.test(u)) return { source: 'ai-claude', tag: 'AI' };
    if (/^gemini/.test(u)) return { source: 'ai-gemini', tag: 'AI' };
    if (/^doubao/.test(u)) return { source: 'ai-doubao', tag: 'AI' };
    if (/^deepseek/.test(u)) return { source: 'ai-deepseek', tag: 'AI' };
    if (/^kimi/.test(u)) return { source: 'ai-kimi', tag: 'AI' };
    if (/^yuanbao/.test(u)) return { source: 'ai-yuanbao', tag: 'AI' };
    if (/^(ai|geo)/.test(u)) return { source: 'ai-other', tag: 'AI' };
    if (/^google/.test(u)) return { source: 'search-google', tag: '搜索' };
    if (/^bing/.test(u)) return { source: 'search-bing', tag: '搜索' };
    if (/^baidu/.test(u)) return { source: 'search-baidu', tag: '搜索' };
    if (/^(search|seo|sogou|quark|so)$/.test(u)) return { source: 'search-other', tag: '搜索' };
    if (/^zhihu/.test(u)) return { source: 'offsite-zhihu', tag: '知乎' };
    if (/^sspai/.test(u)) return { source: 'offsite-sspai', tag: '少数派' };
    if (/^juejin/.test(u)) return { source: 'offsite-juejin', tag: '掘金' };
    if (/^github/.test(u)) return { source: 'offsite-github', tag: 'GitHub' };
    if (/^(xhs|xiaohongshu)/.test(u)) return { source: 'offsite-xhs', tag: '小红书' };
    if (/^douyin/.test(u)) return { source: 'offsite-douyin', tag: '抖音' };
    if (/^(wechat|wx|mp|gongzhonghao)/.test(u)) return { source: 'wechat-mp', tag: '公众号' };
    const slug = cleanSlug(u);
    return slug ? { source: 'utm-' + slug, tag: slug.slice(0, 8) } : null;
  }

  function classifyReferrer(ref) {
    if (!ref) return null;
    let host = '';
    try { host = new URL(ref).hostname.toLowerCase(); } catch { return null; }
    if (!host || host === 'qiaoboose.com' || host.endsWith('.qiaoboose.com') || host === 'localhost' || host === '127.0.0.1') {
      return null;
    }
    if (/(^|\.)(chatgpt\.com|chat\.openai\.com)$/.test(host)) return { source: 'ai-chatgpt', tag: 'AI', host };
    if (/(^|\.)perplexity\.ai$/.test(host)) return { source: 'ai-perplexity', tag: 'AI', host };
    if (/(^|\.)claude\.ai$/.test(host)) return { source: 'ai-claude', tag: 'AI', host };
    if (/(^|\.)gemini\.google\.com$/.test(host)) return { source: 'ai-gemini', tag: 'AI', host };
    if (/(^|\.)doubao\.com$/.test(host)) return { source: 'ai-doubao', tag: 'AI', host };
    if (/(^|\.)deepseek\.com$/.test(host)) return { source: 'ai-deepseek', tag: 'AI', host };
    if (/(^|\.)kimi\.(com|moonshot\.cn)$/.test(host)) return { source: 'ai-kimi', tag: 'AI', host };
    if (/(^|\.)yuanbao\.tencent\.com$/.test(host)) return { source: 'ai-yuanbao', tag: 'AI', host };
    if (/(^|\.)google\.[a-z.]+$/.test(host)) return { source: 'search-google', tag: '搜索', host };
    if (/(^|\.)bing\.com$/.test(host)) return { source: 'search-bing', tag: '搜索', host };
    if (/(^|\.)baidu\.com$/.test(host)) return { source: 'search-baidu', tag: '搜索', host };
    if (/(^|\.)(sogou\.com|so\.com|quark\.cn|duckduckgo\.com|yandex\.com)$/.test(host)) return { source: 'search-other', tag: '搜索', host };
    if (/(^|\.)zhihu\.com$/.test(host)) return { source: 'offsite-zhihu', tag: '知乎', host };
    if (/(^|\.)sspai\.com$/.test(host)) return { source: 'offsite-sspai', tag: '少数派', host };
    if (/(^|\.)juejin\.cn$/.test(host)) return { source: 'offsite-juejin', tag: '掘金', host };
    if (/(^|\.)github\.com$/.test(host)) return { source: 'offsite-github', tag: 'GitHub', host };
    if (/(^|\.)(xiaohongshu\.com|xhslink\.com)$/.test(host)) return { source: 'offsite-xhs', tag: '小红书', host };
    if (/(^|\.)douyin\.com$/.test(host)) return { source: 'offsite-douyin', tag: '抖音', host };
    if (/(^|\.)mp\.weixin\.qq\.com$/.test(host)) return { source: 'wechat-mp', tag: '公众号', host };
    const cleanHost = host.replace(/^www\./, '').replace(/[^a-z0-9.-]/g, '').slice(0, 32);
    return { source: 'ref-' + cleanHost, tag: '外链', host: cleanHost };
  }

  function directTagForPath(pathname) {
    if (pathname.startsWith('/diagnosis-report-2026')) return '数据报告';
    if (pathname.startsWith('/read/')) return '官网文章';
    return '官网';
  }

  function readStoredAttr() {
    const now = Date.now();
    for (const storeName of ['localStorage', 'sessionStorage']) {
      try {
        const raw = window[storeName] && window[storeName].getItem(ATTR_KEY);
        if (!raw) continue;
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed.source === 'string' && parsed.ts && (now - parsed.ts) < ATTR_TTL_MS) {
          return parsed;
        }
      } catch {}
    }
    return null;
  }

  function saveStoredAttr(record) {
    const json = JSON.stringify(record);
    for (const storeName of ['localStorage', 'sessionStorage']) {
      try {
        if (window[storeName]) window[storeName].setItem(ATTR_KEY, json);
      } catch {}
    }
  }

  function initAttribution() {
    const params = new URLSearchParams(location.search);
    const utmSource = (params.get('utm_source') || params.get('source') || '').trim();
    const utmCampaign = (params.get('utm_campaign') || '').trim();
    const landingPath = location.pathname || '/';
    const existing = readStoredAttr();
    const fromUtm = classifyUtm(utmSource);
    const fromRef = classifyReferrer(document.referrer);

    let record = existing;
    if (fromUtm) {
      record = {
        source: fromUtm.source,
        channel_tag: fromUtm.tag,
        landing_path: landingPath,
        referrer_host: fromRef ? fromRef.host : '',
        utm_source: utmSource.slice(0, 64),
        utm_campaign: utmCampaign.slice(0, 64),
        ts: Date.now()
      };
    } else if (!existing) {
      record = {
        source: fromRef ? fromRef.source : 'direct',
        channel_tag: fromRef ? fromRef.tag : directTagForPath(landingPath),
        landing_path: landingPath,
        referrer_host: fromRef ? fromRef.host : '',
        utm_source: '',
        utm_campaign: utmCampaign.slice(0, 64),
        ts: Date.now()
      };
    } else if (existing.source === 'direct' && fromRef) {
      record = {
        source: fromRef.source,
        channel_tag: fromRef.tag,
        landing_path: landingPath,
        referrer_host: fromRef.host,
        utm_source: '',
        utm_campaign: existing.utm_campaign || utmCampaign.slice(0, 64),
        ts: Date.now()
      };
    }

    if (record) saveStoredAttr(record);
    return record;
  }

  const currentAttr = initAttribution();

  function formatRemark(baseRemark) {
    const base = String(baseRemark || '官网咨询').trim();
    const attr = readStoredAttr() || currentAttr;
    const tag = attr && attr.channel_tag ? attr.channel_tag : '';
    if (!tag || base.includes('·' + tag) || base.includes(tag)) return base;
    return base + '·' + tag;
  }

  function trackEvent(eventName, detail) {
    if (!IS_LIVE_SITE || !eventName) return;
    const attr = readStoredAttr() || currentAttr || { source: 'direct', landing_path: location.pathname || '/' };
    const qs = new URLSearchParams({
      e: String(eventName).slice(0, 40),
      src: String(attr.source || 'direct').slice(0, 48),
      land: String(attr.landing_path || '/').slice(0, 96),
      page: String(location.pathname || '/').slice(0, 96),
      detail: String(detail || '').slice(0, 80)
    });
    const url = '/api/track-event?' + qs.toString();
    try {
      if (navigator.sendBeacon) {
        navigator.sendBeacon(url);
        return;
      }
    } catch {}
    try {
      fetch(url, { method: 'GET', keepalive: true, credentials: 'omit' }).catch(() => {});
    } catch {}
  }

  window.QiaobooseAttr = {
    get: () => readStoredAttr() || currentAttr,
    formatRemark,
    track: trackEvent
  };

  /* Floating glass navbar scroll depth */
  const header = document.getElementById('siteHeader');
  if (header) {
    const syncScroll = () => header.classList.toggle('scrolled', window.scrollY > 36);
    window.addEventListener('scroll', syncScroll, { passive: true });
    syncScroll();
  }

  /* Cursor-tracking spotlight on light-mode cards */
  document.addEventListener('pointermove', e => {
    const card = e.target.closest && e.target.closest('.spotlight-card');
    if (!card) return;
    const r = card.getBoundingClientRect();
    card.style.setProperty('--mx', (e.clientX - r.left) + 'px');
    card.style.setProperty('--my', (e.clientY - r.top) + 'px');
  }, { passive: true });

  /* Restrained scroll reveal with fallback */
  const revealEls = document.querySelectorAll('.reveal');
  if (revealEls.length) {
    if ('IntersectionObserver' in window) {
      const io = new IntersectionObserver((entries, obs) => {
        entries.forEach(entry => {
          if (entry.isIntersecting) {
            entry.target.classList.add('is-visible');
            obs.unobserve(entry.target);
          }
        });
      }, { threshold: 0.05, rootMargin: '0px 0px -20px 0px' });
      revealEls.forEach(el => io.observe(el));
    } else {
      revealEls.forEach(el => el.classList.add('is-visible'));
    }
  }

  /* Modal & Lightbox helpers */
  window.openModal = function (id) {
    const el = document.getElementById(id);
    if (el) el.classList.add('open');
  };
  window.closeModal = function (id) {
    const el = document.getElementById(id);
    if (el) el.classList.remove('open');
  };
  window.openWechat = function (remark, title) {
    const t = document.getElementById('wxTitle');
    const r = document.getElementById('wxRemark');
    const finalRemark = formatRemark(remark || '官网咨询');
    if (t) t.textContent = title || '添加乔不不斯微信';
    if (r) r.textContent = '「' + finalRemark + '」';
    trackEvent('open_wechat_modal', finalRemark);
    window.openModal('wxModal');
  };
  window.openLightbox = function (src, cap) {
    const img = document.getElementById('lbImg');
    const c = document.getElementById('lbCap');
    if (img) img.src = src;
    if (c) c.textContent = cap || '';
    window.openModal('lightboxModal');
  };

  let toastTimer = null;
  window.showToast = function (msg) {
    const el = document.getElementById('toast');
    if (!el) return;
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
  };
  window.copyText = function (text, msg) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).catch(() => {});
    }
    if (String(text || '').trim() === 'qiaoboose01') {
      trackEvent('copy_wechat_id', location.pathname || '/');
    }
    window.showToast(msg || ('已复制：' + text));
  };

  /* Track key funnel CTA clicks across pages */
  document.addEventListener('click', e => {
    const a = e.target.closest && e.target.closest('a[href]');
    if (!a) return;
    const href = a.getAttribute('href') || '';
    const here = location.pathname || '/';
    if (href.includes('/business-loop-diagnosis/') && !here.startsWith('/business-loop-diagnosis')) {
      trackEvent('click_diagnosis_cta', here);
    } else if (href.includes('/direction-trial.html') && here !== '/direction-trial.html') {
      trackEvent('click_trial_cta', here);
    } else if (href.includes('/opc-camp.html') && here !== '/opc-camp.html') {
      trackEvent('click_camp_cta', here);
    }
  }, { passive: true });

  document.querySelectorAll('.modal-bg').forEach(bg => {
    bg.addEventListener('click', e => {
      if (e.target === bg) bg.classList.remove('open');
    });
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      document.querySelectorAll('.modal-bg.open').forEach(bg => bg.classList.remove('open'));
    }
  });
})();
