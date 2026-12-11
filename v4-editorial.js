(() => {
  'use strict';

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
    if (t) t.textContent = title || '添加乔不不斯微信';
    if (r) r.textContent = '「' + (remark || '官网咨询') + '」';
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
    window.showToast(msg || ('已复制：' + text));
  };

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
