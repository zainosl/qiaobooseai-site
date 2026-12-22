(() => {
  'use strict';

  const API = '/opc-api';
  const EVIDENCE_ENDPOINT = '/opc/api/evidence-pack';

  const SOURCE_CN = {
    xiaohongshu: '小红书',
    douyin: '抖音',
    wechat: '微信',
    bocha: '博查网页',
    tavily: '全网深搜',
  };
  const CHANNEL_CN = {
    bocha: '博查网页',
    tavily: '全网深搜',
    tikhub_xhs: '小红书',
    tikhub_douyin: '抖音',
    tikhub_wechat: '微信',
  };
  const STAGE_TITLES = {
    1: '第 1 档（预期 1–2）调研证据包',
    2: '第 2 档（预期 3–4）调研证据包',
    3: '第 3 档（上限 5+）调研证据包',
  };

  const state = {
    config: null,
    authenticated: false,
    isAdmin: false,
    entitlements: null,
    activeTool: 'tool1',
    jobs: [],
    latestHandoffs: {},
    activeJob: null,
    pollTimer: null,
    elapsedTimer: null,
    viewMode: 'workspace', // 'workspace' | 'admin' | 'permalink'
    adminData: null,
    libsLoaded: false,
    epStage: 1,
    epStageLimit: 5,
    epResult: null,
    epShowRaw: false,
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');

  function toast(msg, ms = 2800) {
    const el = $('toast');
    el.textContent = msg;
    el.classList.remove('hidden');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add('hidden'), ms);
  }

  async function apiFetch(path, opts = {}) {
    const resp = await fetch(API + path, {
      credentials: 'include',
      headers: {
        ...(opts.body ? { 'Content-Type': 'application/json' } : {}),
        ...(opts.headers || {}),
      },
      ...opts,
    });
    const text = await resp.text();
    let data = {};
    try {
      data = JSON.parse(text);
    } catch {
      data = { ok: false, error: text || `HTTP ${resp.status}` };
    }
    if (!resp.ok && data.ok !== false) {
      data.ok = false;
      data.error = data.error || `请求失败 (${resp.status})`;
    }
    data._status = resp.status;
    return data;
  }

  // Dynamic script loader with China-friendly multi-CDN fallback
  function loadScriptFallback(urls, checkFn) {
    if (checkFn()) return Promise.resolve(true);
    return new Promise((resolve) => {
      let idx = 0;
      const next = () => {
        if (checkFn()) return resolve(true);
        if (idx >= urls.length) return resolve(false);
        const s = document.createElement('script');
        s.src = urls[idx++];
        s.async = true;
        s.onload = () => resolve(checkFn());
        s.onerror = next;
        document.head.appendChild(s);
      };
      next();
    });
  }

  async function ensureRenderLibs() {
    if (state.libsLoaded) return;
    await Promise.all([
      loadScriptFallback(
        [
          'https://cdn.bootcdn.net/ajax/libs/marked/12.0.2/marked.min.js',
          'https://cdn.jsdelivr.net/npm/marked@12.0.2/marked.min.js',
          'https://unpkg.com/marked@12.0.2/marked.min.js',
        ],
        () => typeof window.marked !== 'undefined'
      ),
      loadScriptFallback(
        [
          'https://cdn.bootcdn.net/ajax/libs/mermaid/10.9.1/mermaid.min.js',
          'https://cdn.jsdelivr.net/npm/mermaid@10.9.1/dist/mermaid.min.js',
          'https://unpkg.com/mermaid@10.9.1/dist/mermaid.min.js',
        ],
        () => typeof window.mermaid !== 'undefined'
      ),
      loadScriptFallback(
        [
          'https://cdn.jsdelivr.net/npm/html-to-image@1.11.11/dist/html-to-image.js',
          'https://unpkg.com/html-to-image@1.11.11/dist/html-to-image.js',
        ],
        () => typeof window.htmlToImage !== 'undefined'
      ),
    ]);
    if (window.mermaid) {
      window.mermaid.initialize({
        startOnLoad: false,
        theme: 'dark',
        securityLevel: 'loose',
        flowchart: { htmlLabels: true, curve: 'basis' },
      });
    }
    state.libsLoaded = true;
  }

  // Lightweight fallback Markdown parser if external CDN is blocked
  function fallbackMarkdownToHtml(md) {
    return esc(md)
      .replace(/^### (.+)$/gm, '<h3>$1</h3>')
      .replace(/^## (.+)$/gm, '<h2>$1</h2>')
      .replace(/^# (.+)$/gm, '<h1>$1</h1>')
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
      .replace(/\n\n/g, '</p><p>')
      .replace(/^/, '<p>')
      .replace(/$/, '</p>');
  }

  function renderMarkdownHtml(md) {
    if (window.marked && typeof window.marked.parse === 'function') {
      const html = window.marked.parse(md || '', { gfm: true, breaks: true });
      // Wrap tables for horizontal scrolling and open links in new tab
      const div = document.createElement('div');
      div.innerHTML = html;
      div.querySelectorAll('a').forEach((a) => {
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
      });
      div.querySelectorAll('table').forEach((tbl) => {
        const wrap = document.createElement('div');
        wrap.className = 'tbl-wrap';
        tbl.parentNode.insertBefore(wrap, tbl);
        wrap.appendChild(tbl);
      });
      return div.innerHTML;
    }
    return fallbackMarkdownToHtml(md || '');
  }

  async function renderMermaidInContainer(container) {
    const codeBlocks = container.querySelectorAll('pre > code.language-mermaid');
    if (!codeBlocks.length) return;
    if (!window.mermaid) return;
    let idx = 0;
    for (const codeEl of codeBlocks) {
      const pre = codeEl.parentElement;
      const def = codeEl.textContent || '';
      const box = document.createElement('div');
      box.className = 'mermaid-box';
      const id = `mmd_${Date.now()}_${idx++}`;
      try {
        const { svg } = await window.mermaid.render(id, def);
        box.innerHTML = svg;
      } catch {
        box.innerHTML = `<pre><code>${esc(def)}</code></pre>`;
      }
      pre.replaceWith(box);
    }
  }

  // Convert rendered Mermaid SVGs inside report container into 2x PNG data URLs
  async function collectMermaidPngs(container) {
    const svgs = container.querySelectorAll('.mermaid-box svg');
    const results = [];
    for (const svg of svgs) {
      try {
        const png = await svgElementToPngDataUrl(svg, '#0F1319');
        results.push(png || '');
      } catch {
        results.push('');
      }
    }
    return results;
  }

  function svgElementToPngDataUrl(svgEl, bgColor) {
    return new Promise((resolve) => {
      try {
        const clone = svgEl.cloneNode(true);
        const rect = svgEl.getBoundingClientRect();
        let w = Math.ceil(rect.width || 900);
        let h = Math.ceil(rect.height || 520);
        const vb = svgEl.getAttribute('viewBox');
        if (vb) {
          const parts = vb.split(/[\s,]+/).map(Number);
          if (parts.length === 4 && parts[2] > 0 && parts[3] > 0) {
            w = Math.ceil(parts[2]);
            h = Math.ceil(parts[3]);
          }
        }
        clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
        clone.setAttribute('width', String(w));
        clone.setAttribute('height', String(h));
        const svgStr = new XMLSerializer().serializeToString(clone);
        const dataUri = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svgStr);
        const img = new Image();
        img.onload = () => {
          const scale = 2;
          const canvas = document.createElement('canvas');
          canvas.width = Math.min(3600, w * scale);
          canvas.height = Math.min(4800, h * scale);
          const ctx = canvas.getContext('2d');
          if (bgColor) {
            ctx.fillStyle = bgColor;
            ctx.fillRect(0, 0, canvas.width, canvas.height);
          }
          ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
          resolve(canvas.toDataURL('image/png'));
        };
        img.onerror = () => resolve('');
        img.src = dataUri;
      } catch {
        resolve('');
      }
    });
  }

  // Trigger browser file download from Blob / DataURL
  function triggerDownload(url, filename) {
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  async function copyText(text, okMsg) {
    try {
      await navigator.clipboard.writeText(text);
      toast(okMsg);
    } catch {
      const ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      toast(okMsg);
    }
  }

  // ---- Export Handlers ----
  async function exportWordDocx(job, reportContentEl, btn) {
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = '⏳ 正在合成 Word…';
    try {
      const mermaidPngs = await collectMermaidPngs(reportContentEl);
      const resp = await fetch(`${API}/reports/${job.job_id}/docx`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mermaid_pngs: mermaidPngs }),
      });
      if (!resp.ok) throw new Error('Word 生成失败');
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      triggerDownload(url, `${job.nickname}_${job.tool_short_name}_${job.job_id}.docx`);
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      toast('✅ Word (.docx) 已开始下载（含流程图与可点击原链接）');
    } catch (e) {
      toast('❌ Word 导出失败：' + e.message, 4000);
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }

  async function exportDarkLongPng(job, reportContentEl, btn, fiveStepOnly = false) {
    await ensureRenderLibs();
    if (!window.htmlToImage) {
      toast('❌ 图片渲染库加载失败，请检查网络或改用下载 Word / Markdown', 4000);
      return;
    }
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = fiveStepOnly ? '⏳ 生成五步法图中…' : '⏳ 渲染高清长图中…';
    const stage = $('export-stage');
    stage.innerHTML = '';

    try {
      let bodyHtml = '';
      if (fiveStepOnly) {
        // Locate the core 5-step table inside rendered report
        const tables = Array.from(reportContentEl.querySelectorAll('table'));
        let targetTable = tables.find((t) => /五步法|精准人群|商业模式|流量|成交|交付/.test(t.textContent || ''));
        if (!targetTable && tables.length) targetTable = tables[tables.length - 1];
        if (!targetTable) {
          toast('未检测到五步法表格，已改为导出完整长图');
          fiveStepOnly = false;
        } else {
          const summ = job.summary || {};
          bodyHtml = `
            <h2>商业模式五步法 · 第 2 站交作业核心卡片</h2>
            ${summ.verdict ? `<blockquote><strong>核心判定：</strong>${esc(summ.light || '')}｜${esc(summ.verdict)}</blockquote>` : ''}
            ${targetTable.outerHTML}
          `;
        }
      }

      if (!fiveStepOnly) {
        // Clone report HTML and replace Mermaid SVGs with crisp PNG <img> tags so html-to-image captures 100% cleanly
        const clone = reportContentEl.cloneNode(true);
        const origSvgs = reportContentEl.querySelectorAll('.mermaid-box svg');
        const cloneBoxes = clone.querySelectorAll('.mermaid-box');
        for (let i = 0; i < cloneBoxes.length; i++) {
          const png = origSvgs[i] ? await svgElementToPngDataUrl(origSvgs[i], '#0F1319') : '';
          if (png) {
            cloneBoxes[i].innerHTML = `<img src="${png}" style="max-width:100%;height:auto;border-radius:8px;" />`;
          }
        }
        bodyHtml = clone.innerHTML;
      }

      const card = document.createElement('div');
      card.className = 'dark-export-card';
      card.innerHTML = `
        <div class="dark-export-hero">
          <div class="dark-export-eyebrow">QIAOBOOSE OPC · 第 2 站「做预判」${fiveStepOnly ? '作业核心图' : '完整排查报告'}</div>
          <h1>${esc(job.tool_title)}</h1>
          <div class="dark-export-meta">
            <span>👤 船员：${esc(job.nickname)}</span>
            <span>🕒 生成时间：${esc(job.finished_at || job.created_at)}</span>
            <span>🔖 编号：${esc(job.job_id)}</span>
          </div>
        </div>
        <div class="dark-export-body">${bodyHtml}</div>
        <div class="dark-export-footer">QIAOBOOSE.COM/OPC · 乔不不斯 AI Native 一人公司 0→1 孵化实战营</div>
      `;
      stage.appendChild(card);

      // Guard canvas height limit for super-tall reports (auto-adjust pixelRatio so browser never clips)
      const h = card.scrollHeight;
      const ratio = h > 9000 ? 1.25 : (h > 6000 ? 1.5 : 2);
      const dataUrl = await window.htmlToImage.toPng(card, {
        pixelRatio: ratio,
        backgroundColor: '#090B0E',
        cacheBust: true,
      });
      const suffix = fiveStepOnly ? '五步法作业图' : '黑金完整长图';
      triggerDownload(dataUrl, `${job.nickname}_${job.tool_short_name}_${suffix}.png`);
      toast(`✅ ${suffix} (.png) 已下载`);
    } catch (e) {
      toast('❌ 长图生成失败（若报告极长建议使用 Word 导出）：' + e.message, 4200);
    } finally {
      stage.innerHTML = '';
      btn.disabled = false;
      btn.textContent = orig;
    }
  }

  // ---- Shared Report Renderer ----
  async function renderReportInto(slotEl, job, allowChaining = true) {
    await ensureRenderLibs();
    const summ = job.summary || {};
    const spec = state.config?.tools?.find((t) => t.key === job.tool_key);
    const nextToolKey = spec?.next_tool;
    const nextToolSpec = nextToolKey ? state.config?.tools?.find((t) => t.key === nextToolKey) : null;
    const nextUnlocked = nextToolKey ? state.entitlements?.tools?.[nextToolKey]?.unlocked : false;

    const card = document.createElement('div');
    card.className = 'card report-card';
    card.innerHTML = `
      <div class="report-toolbar">
        <div class="toolbar-group">
          <button class="btn btn-primary btn-sm" data-act="docx" type="button">📄 下载 Word (.docx)</button>
          <button class="btn btn-secondary btn-sm" data-act="longpng" type="button">🖼️ 黑金完整长图 (.png)</button>
          <button class="btn btn-secondary btn-sm" data-act="fivestep" type="button">📸 五步法作业图 (.png)</button>
        </div>
        <div class="toolbar-group">
          <button class="btn btn-ghost btn-sm" data-act="copy-md" type="button">📋 复制飞书版</button>
          <button class="btn btn-ghost btn-sm" data-act="down-md" type="button">⬇️ .md</button>
          <button class="btn btn-ghost btn-sm" data-act="copy-summary" type="button">💬 复制1句话总结</button>
          <button class="btn btn-ghost btn-sm" data-act="copy-link" type="button">🔗 复制永久链接</button>
        </div>
      </div>
      <div class="report-summary-bar">
        <div>
          <strong>${esc(job.tool_short_name)}</strong> · ${esc(job.nickname)}
          ${summ.light ? ` · <strong>${esc(summ.light)}</strong>` : ''}
          · 耗时 ${esc(job.elapsed_seconds)}s · ${job.feishu_synced ? '✅ 已同步总表' : '📌 已云端永久存档'}
        </div>
        <span class="muted-text">${esc(job.finished_at || job.created_at)}</span>
      </div>
      <div class="report-content"></div>
      ${allowChaining && nextToolSpec ? `
        <div class="next-chain-bar">
          <div>
            <strong>${nextUnlocked ? '🚀 下一关已解锁：无缝串联进入 ' + esc(nextToolSpec.short_name) : '📌 下一步：发群交作业，解锁工具 2 & 工具 3'}</strong>
            <div class="muted-text">${
              nextUnlocked
                ? (job.handoff_pack ? '系统已自动提取第六章交接底料包，点击右侧按钮直接预填开跑。' : '点击右侧按钮前往下一关工具。')
                : '点上方「📸 五步法作业图」+「💬 复制1句话总结」发进微信实战群，助教核对解锁后即可一键带入底料包跑下一关。'
            }</div>
          </div>
          ${nextUnlocked
            ? `<button class="btn btn-primary" data-act="chain-next" type="button">一键带入底料 → ${esc(nextToolSpec.short_name)}</button>`
            : `<button class="btn btn-secondary" data-act="refresh-unlock" type="button">🔄 我已交作业，刷新解锁状态</button>`
          }
        </div>
      ` : ''}
    `;

    const contentEl = card.querySelector('.report-content');
    contentEl.innerHTML = renderMarkdownHtml(job.report_md || '');
    slotEl.innerHTML = '';
    slotEl.appendChild(card);

    await renderMermaidInContainer(contentEl);

    card.querySelector('[data-act="docx"]').addEventListener('click', (e) => exportWordDocx(job, contentEl, e.currentTarget));
    card.querySelector('[data-act="longpng"]').addEventListener('click', (e) => exportDarkLongPng(job, contentEl, e.currentTarget, false));
    card.querySelector('[data-act="fivestep"]').addEventListener('click', (e) => exportDarkLongPng(job, contentEl, e.currentTarget, true));
    card.querySelector('[data-act="copy-md"]').addEventListener('click', () => copyText(job.report_md || '', '✅ 已复制完整 Markdown，去飞书文档直接粘贴即可！'));
    card.querySelector('[data-act="down-md"]').addEventListener('click', () => {
      window.location.href = `${API}/reports/${job.job_id}/markdown`;
    });
    card.querySelector('[data-act="copy-summary"]').addEventListener('click', () => {
      const summaryText = summ.one_line_summary || summ.verdict || `【第 2 站 · 1 句话总结】${job.nickname}`;
      copyText(summaryText, '✅ 已复制 1 句话总结，可直接粘贴或微调后发群！');
    });
    card.querySelector('[data-act="copy-link"]').addEventListener('click', () => {
      const link = `${window.location.origin}/opc/r/${job.job_id}`;
      copyText(link, '✅ 已复制永久报告链接');
    });

    const chainBtn = card.querySelector('[data-act="chain-next"]');
    if (chainBtn) {
      chainBtn.addEventListener('click', () => {
        selectTool(nextToolKey, job.handoff_pack || '');
        window.scrollTo({ top: 0, behavior: 'smooth' });
      });
    }
    const refBtn = card.querySelector('[data-act="refresh-unlock"]');
    if (refBtn) {
      refBtn.addEventListener('click', () => refreshSessionState(true));
    }
  }

  // ---- Workspace UI ----
  function renderTopbar() {
    const bar = $('topbar-user');
    if (!state.authenticated || !state.entitlements) {
      bar.classList.add('hidden');
      return;
    }
    bar.classList.remove('hidden');
    const ent = state.entitlements;
    $('user-badge').textContent = state.isAdmin
      ? `👑 ${ent.nickname}（老板/讲师）`
      : `👤 ${ent.nickname}${ent.batch_label ? ' · ' + ent.batch_label : ''}`;

    $('btn-owner-cockpit').classList.toggle('hidden', !state.isAdmin || state.viewMode === 'admin');
    $('btn-back-workspace').classList.toggle('hidden', state.viewMode !== 'admin');
  }

  function renderStepper() {
    const wrap = $('tool-stepper');
    if (!state.config || !state.entitlements) return;
    wrap.innerHTML = '';
    for (const spec of state.config.tools) {
      const ts = state.entitlements.tools[spec.key];
      const isAct = state.activeTool === spec.key;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `step-card${isAct ? ' active' : ''}${!ts.unlocked ? ' locked' : ''}`;

      let statusText = '';
      let statusCls = 'ok';
      if (!ts.unlocked) {
        statusText = '🔒 交工具1作业解锁';
        statusCls = 'locked';
      } else if (ts.active > 0) {
        statusText = '⏳ 运行中…';
        statusCls = 'warn';
      } else if (ts.unlimited) {
        statusText = `无限次 · 已跑 ${ts.used}`;
      } else if (ts.remaining > 0) {
        statusText = `剩余 ${ts.remaining}/${ts.limit} 次`;
      } else {
        statusText = `已用完 (${ts.used}/${ts.limit})`;
        statusCls = 'warn';
      }

      btn.innerHTML = `
        <div class="step-top">
          <span class="step-tag">${esc(spec.badge)}</span>
          <span class="step-status ${statusCls}">${esc(statusText)}</span>
        </div>
        <div class="step-name">${esc(spec.short_name)}</div>
        <div class="step-meta">${esc(spec.eta_text)}</div>
      `;
      btn.addEventListener('click', () => selectTool(spec.key));
      wrap.appendChild(btn);
    }
  }

  function selectTool(toolKey, prefillPrimary = null) {
    state.activeTool = toolKey;
    renderStepper();
    const spec = state.config.tools.find((t) => t.key === toolKey);
    const ts = state.entitlements.tools[toolKey];

    // Check if user currently has an active running job for this tool
    const runningJob = state.jobs.find((j) => j.tool_key === toolKey && (j.status === 'queued' || j.status === 'running'));
    if (runningJob) {
      showRunningJob(runningJob);
      return;
    }

    stopPolling();
    $('panel-running').classList.add('hidden');

    if (!ts.unlocked) {
      $('panel-input').classList.add('hidden');
      $('panel-locked').classList.remove('hidden');
      $('lock-title').textContent = `${spec.short_name} · 暂未解锁`;
      $('workspace-report-slot').innerHTML = '';
      return;
    }

    $('panel-locked').classList.add('hidden');
    $('panel-input').classList.remove('hidden');
    $('tool-badge').textContent = spec.badge;
    $('tool-title').textContent = spec.title;
    $('tool-subtitle').textContent = spec.subtitle;
    $('tool-eta').textContent = spec.eta_text;
    $('tool-guide-link').href = spec.guide_url;

    const pill = $('tool-quota-pill');
    if (ts.unlimited) {
      pill.textContent = `无限额度 · 已跑 ${ts.used} 次`;
      pill.className = 'quota-pill';
    } else if (ts.remaining > 0) {
      pill.textContent = `剩余额度：${ts.remaining} / ${ts.limit} 次`;
      pill.className = 'quota-pill';
    } else {
      pill.textContent = `额度已用完（${ts.used}/${ts.limit} 次）`;
      pill.className = 'quota-pill exhausted';
    }

    const pField = spec.primary_field;
    const sField = spec.secondary_field;
    $('label-primary').textContent = pField.label;
    $('input-primary').placeholder = pField.placeholder;
    $('input-primary').maxLength = pField.max_length;
    $('input-primary').rows = pField.rows || 8;
    $('label-secondary').textContent = sField.label;
    $('input-secondary').placeholder = sField.placeholder;
    $('input-secondary').maxLength = sField.max_length;
    $('input-secondary').rows = sField.rows || 3;

    if (prefillPrimary !== null) {
      $('input-primary').value = prefillPrimary;
      $('input-secondary').value = '';
    } else {
      $('input-primary').value = '';
      $('input-secondary').value = '';
    }
    updateCharCounts();
    $('run-error').classList.add('hidden');

    // Handoff shortcut banner for Tool 2 (from Tool 1) or Tool 3 (from Tool 2)
    const prevKey = toolKey === 'tool2' ? 'tool1' : (toolKey === 'tool3' ? 'tool2' : null);
    const prevHandoff = prevKey ? state.latestHandoffs[prevKey] : null;
    const hb = $('handoff-shortcut');
    if (prevHandoff && prevHandoff.handoff_pack) {
      hb.classList.remove('hidden');
      $('handoff-shortcut-meta').textContent = `来自 ${prevHandoff.created_at} 生成的报告，点击一键填入。`;
      $('btn-autofill-handoff').onclick = () => {
        $('input-primary').value = prevHandoff.handoff_pack;
        updateCharCounts();
        toast('✅ 已自动填入上一关第六章交接底料包');
      };
      if (prefillPrimary === null && !$('input-primary').value) {
        // Keep ready for 1-click fill or auto-fill directly!
        $('input-primary').value = prevHandoff.handoff_pack;
        updateCharCounts();
      }
    } else {
      hb.classList.add('hidden');
    }

    const submitBtn = $('btn-submit-run');
    submitBtn.disabled = !ts.can_run;
    submitBtn.textContent = ts.can_run ? '▷ 开始云端推演' : '额度已用完（联系助教加次）';

    // If user already has a succeeded report for this tool, show it right below!
    const latestDone = state.jobs.find((j) => j.tool_key === toolKey && j.status === 'succeeded');
    if (latestDone) {
      loadAndShowReport(latestDone.job_id);
    } else {
      $('workspace-report-slot').innerHTML = '';
    }
  }

  function updateCharCounts() {
    const spec = state.config?.tools?.find((t) => t.key === state.activeTool);
    if (!spec) return;
    $('count-primary').textContent = `${$('input-primary').value.length} / ${spec.primary_field.max_length}`;
    $('count-secondary').textContent = `${$('input-secondary').value.length} / ${spec.secondary_field.max_length}`;
  }

  function renderHistory() {
    const list = $('history-list');
    $('history-count').textContent = `${state.jobs.length} 份`;
    if (!state.jobs.length) {
      list.innerHTML = '<div class="empty-state">暂无运行记录，跑完后将永久保存在这里。</div>';
      return;
    }
    list.innerHTML = '';
    for (const j of state.jobs) {
      const btn = document.createElement('button');
      btn.type = 'button';
      const isAct = state.activeJob && state.activeJob.job_id === j.job_id;
      btn.className = `hist-item${isAct ? ' active' : ''}`;
      const stIcon = j.status === 'succeeded' ? '✅' : (j.status === 'failed' ? '❌' : '⏳');
      btn.innerHTML = `
        <div class="hist-top">
          <span>${stIcon} ${esc(j.tool_short_name)}</span>
          <span>${j.status === 'succeeded' ? `${esc(j.elapsed_seconds)}s` : esc(j.status)}</span>
        </div>
        <div class="hist-sub">${esc(j.created_at)}${j.summary?.light ? ' · ' + esc(j.summary.light) : ''}</div>
      `;
      btn.addEventListener('click', () => {
        if (j.status === 'queued' || j.status === 'running') {
          state.activeTool = j.tool_key;
          renderStepper();
          showRunningJob(j);
        } else if (j.status === 'succeeded') {
          loadAndShowReport(j.job_id);
        } else {
          toast(`该次运行失败（不扣额度）：${j.error_message || '请重试'}`, 4500);
        }
      });
      list.appendChild(btn);
    }
  }

  async function loadAndShowReport(jobId) {
    const data = await apiFetch(`/jobs/${jobId}`);
    if (!data.ok || !data.job) {
      toast('加载报告失败：' + (data.error || ''));
      return;
    }
    state.activeJob = data.job;
    renderHistory();
    await renderReportInto($('workspace-report-slot'), data.job, true);
  }

  function stopPolling() {
    clearInterval(state.pollTimer);
    clearInterval(state.elapsedTimer);
    state.pollTimer = null;
    state.elapsedTimer = null;
  }

  function showRunningJob(job) {
    stopPolling();
    state.activeJob = job;
    $('panel-locked').classList.add('hidden');
    $('panel-input').classList.add('hidden');
    $('panel-running').classList.remove('hidden');
    $('workspace-report-slot').innerHTML = '';

    $('run-title').textContent = job.tool_title || job.tool_short_name;
    updateRunningUI(job);

    const startTime = Date.now();
    state.elapsedTimer = setInterval(() => {
      const sec = Math.floor((Date.now() - startTime) / 1000);
      const m = Math.floor(sec / 60);
      const s = sec % 60;
      $('run-timer').textContent = m > 0 ? `已等待 ${m}分${s}秒` : `已等待 ${s}秒`;
    }, 1000);

    state.pollTimer = setInterval(async () => {
      const res = await apiFetch(`/jobs/${job.job_id}`);
      if (!res.ok || !res.job) return;
      const cur = res.job;
      updateRunningUI(cur);
      if (cur.status === 'succeeded') {
        stopPolling();
        $('panel-running').classList.add('hidden');
        toast('🎉 报告已生成并永久存档！');
        await refreshSessionState(false);
        await loadAndShowReport(cur.job_id);
      } else if (cur.status === 'failed') {
        stopPolling();
        $('panel-running').classList.add('hidden');
        toast(`❌ 本次推演未成功（未扣除额度）：${cur.error_message || '请重试'}`, 5500);
        await refreshSessionState(false);
        selectTool(cur.tool_key);
      }
    }, 2200);
  }

  function updateRunningUI(job) {
    const pct = Math.max(4, Math.min(100, Number(job.progress_pct || 6)));
    $('run-progress-bar').style.width = `${pct}%`;
    $('run-pct').textContent = `${pct}%`;
    $('run-stage').textContent = job.progress_stage || '正在云端运行…';
    const nodes = job.nodes || [];
    const wrap = $('run-nodes');
    wrap.innerHTML = nodes
      .slice(-8)
      .reverse()
      .map((n) => `<div class="node-item"><span>✅ ${esc(n.title)}</span><span>${esc(n.elapsed)}s</span></div>`)
      .join('');
  }

  // ---- Owner-Only Cost & Ops Cockpit ----
  async function loadAdminDashboard(forceRefresh = false) {
    state.viewMode = 'admin';
    $('view-workspace').classList.add('hidden');
    $('view-admin').classList.remove('hidden');
    renderTopbar();

    const data = await apiFetch(`/admin/overview${forceRefresh ? '?refresh=1' : ''}`);
    if (!data.ok) {
      toast('❌ 加载驾驶舱失败：' + (data.error || ''), 4000);
      return;
    }
    state.adminData = data;
    renderAdminDashboard();
  }

  function renderBalanceCards() {
    const b = state.adminData?.balances;
    const grid = $('admin-balance-grid');
    if (!b || !grid) return;
    $('admin-bal-time').textContent = b.checked_at ? `最近查询：${b.checked_at}` : '';
    const badgeLabel = { ok: '充足', warn: '偏低建议充值', danger: '急需充值', unknown: '待校准' };

    grid.innerHTML = (b.cards || []).map((c) => `
      <div class="bal-card ${esc(c.level || 'unknown')}">
        <div>
          <div class="bal-top">
            <span class="bal-name">${esc(c.name)}</span>
            <span class="bal-dot ${esc(c.level || 'unknown')}">${esc(badgeLabel[c.level] || '待校准')}</span>
          </div>
          <div class="bal-val" style="margin-top:8px;">${esc(c.balance_display)}</div>
          <div class="bal-sub" style="margin-top:5px;">${esc(c.sub_text)}</div>
        </div>
        <div class="bal-actions">
          <a class="btn btn-ghost btn-sm" href="${esc(c.topup_url)}" target="_blank" rel="noopener">去充值/看后台 ↗</a>
          ${c.provider === 'llm' ? `<button class="btn btn-secondary btn-sm" id="btn-set-llm-budget" type="button">⚙️ 校准余额</button>` : ''}
        </div>
      </div>
    `).join('');

    const setBtn = $('btn-set-llm-budget');
    if (setBtn) {
      setBtn.addEventListener('click', async () => {
        const cur = (b.cards || []).find((x) => x.provider === 'llm');
        const valStr = window.prompt('请输入你当前 Gemini / Dify 账户的剩余美元余额（USD，例如 50）：', cur?.remaining_num != null ? String(cur.remaining_num) : '50');
        if (valStr === null) return;
        const num = Number(valStr.trim());
        if (Number.isNaN(num) || num < 0) {
          toast('❌ 请输入有效的数字');
          return;
        }
        const note = window.prompt('备注（可选，例如：12月充值）：', '') || '';
        const r = await apiFetch('/admin/llm-budget', {
          method: 'POST',
          body: JSON.stringify({ balance_usd: num, note }),
        });
        if (r.ok) {
          toast('✅ 已更新大模型余额水位，后续运行将自动扣减');
          loadAdminDashboard(false);
        } else {
          toast('❌ 设置失败：' + (r.error || ''));
        }
      });
    }
  }

  function renderAdminDashboard() {
    const d = state.adminData;
    if (!d) return;
    const t = d.analytics.totals;
    const puc = d.config_summary.provider_unit_cost || { tikhub_usd: 0.008, bocha_cny: 0.036 };
    $('admin-rate-note').textContent = `汇率 1 USD = ¥${t.usd_cny_rate} · 参考单价：TikHub ~$${puc.tikhub_usd}/次 · 博查 ~¥${puc.bocha_cny}/次 · Tavily 1 credit/次（精准余额见上方实时卡）`;

    renderBalanceCards();

    $('admin-kpis').innerHTML = `
      <div class="kpi-card highlight">
        <div class="kpi-lbl">累计总花费（人民币）</div>
        <div class="kpi-val">¥${t.total_cost_cny.toFixed(2)}</div>
        <div class="kpi-sub">Gemini LLM 实耗 ¥${t.llm_cost_cny.toFixed(2)} ($${t.llm_cost_usd.toFixed(3)}) + 采数接口 ¥${t.search_cost_cny.toFixed(2)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-lbl">总运行次数</div>
        <div class="kpi-val">${t.total_runs} 次</div>
        <div class="kpi-sub">成功 ${t.succeeded_runs} · 失败 ${t.failed_runs} · 运行中 ${t.running_runs}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-lbl">今日消耗（今天）</div>
        <div class="kpi-val">¥${t.today_cost_cny.toFixed(2)}</div>
        <div class="kpi-sub">今日运行 ${t.today_runs} 次 · 总 Token ${(t.total_tokens / 1000).toFixed(1)}k</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-lbl">单次平均花费</div>
        <div class="kpi-val">¥${t.avg_cost_per_run_cny.toFixed(2)}</div>
        <div class="kpi-sub">总表名单 ${d.roster_count} 人${d.config_summary.mock_mode ? ' · 模拟模式' : ''}</div>
      </div>
    `;

    // Table 1: By Tool × By Upstream Provider Breakdown
    const sumRow = d.analytics.by_tool.reduce((acc, bt) => {
      acc.runs += bt.total_runs;
      acc.ok += bt.succeeded_runs;
      acc.tok += bt.total_tokens;
      acc.llmCalls += (bt.llm_calls || 0);
      acc.llmUsd += bt.llm_cost_usd;
      acc.llmCny += bt.llm_cost_cny;
      acc.tikCalls += (bt.tikhub_calls || 0);
      acc.tikCny += (bt.tikhub_cost_cny || 0);
      acc.bocCalls += (bt.bocha_calls || 0);
      acc.bocCny += (bt.bocha_cost_cny || 0);
      acc.tavCalls += (bt.tavily_calls || 0);
      acc.totCny += bt.total_cost_cny;
      return acc;
    }, { runs: 0, ok: 0, tok: 0, llmCalls: 0, llmUsd: 0, llmCny: 0, tikCalls: 0, tikCny: 0, bocCalls: 0, bocCny: 0, tavCalls: 0, totCny: 0 });

    $('admin-tool-table').innerHTML = `
      <thead>
        <tr>
          <th>工具名称（单次含接口路数）</th>
          <th>运行次数</th>
          <th>Gemini 大模型</th>
          <th>TikHub（红/抖/微/知）</th>
          <th>博查 Bocha</th>
          <th>Tavily 海外</th>
          <th>工具合计花费</th>
          <th>单次均价 / 耗时</th>
        </tr>
      </thead>
      <tbody>
        ${d.analytics.by_tool.map((bt) => {
          const bp = bt.blueprint || { llm: 0, tikhub: 0, bocha: 0, tavily: 0 };
          return `
            <tr>
              <td>
                <strong>${esc(bt.name)}</strong>
                <div class="muted-text" style="font-size:11px;">每次：LLM×${bp.llm} · TikHub×${bp.tikhub} · 博查×${bp.bocha} · Tavily×${bp.tavily}</div>
              </td>
              <td>
                <strong>${bt.total_runs} 次</strong>
                <div><span class="pill pill-green">${bt.succeeded_runs} 成</span> ${bt.failed_runs ? `<span class="pill pill-rose">${bt.failed_runs} 败</span>` : ''}</div>
              </td>
              <td>
                <strong>$${bt.llm_cost_usd.toFixed(3)}</strong> <span class="muted-text">(¥${bt.llm_cost_cny.toFixed(2)})</span>
                <div class="muted-text">${bt.llm_calls || 0} 次 · ${(bt.total_tokens / 1000).toFixed(1)}k tok</div>
              </td>
              <td>
                <strong>${bt.tikhub_calls || 0} 次</strong>
                <div class="muted-text">估 ¥${(bt.tikhub_cost_cny || 0).toFixed(2)}</div>
              </td>
              <td>
                <strong>${bt.bocha_calls || 0} 次</strong>
                <div class="muted-text">估 ¥${(bt.bocha_cost_cny || 0).toFixed(2)}</div>
              </td>
              <td>
                <strong>${bt.tavily_calls || 0} 次</strong>
                <div class="muted-text">${bt.tavily_calls || 0} credits</div>
              </td>
              <td><strong style="color:var(--gold);font-size:14px;">¥${bt.total_cost_cny.toFixed(2)}</strong></td>
              <td>¥${bt.avg_cost_cny.toFixed(2)}/次<div class="muted-text">${bt.avg_elapsed_seconds}s</div></td>
            </tr>
          `;
        }).join('')}
        <tr style="background:var(--surface-2);font-weight:700;">
          <td><strong>全部工具合计</strong></td>
          <td><strong>${sumRow.runs} 次</strong></td>
          <td><strong>$${sumRow.llmUsd.toFixed(3)} (¥${sumRow.llmCny.toFixed(2)})</strong><div class="muted-text">${sumRow.llmCalls} 次 · ${(sumRow.tok / 1000).toFixed(1)}k tok</div></td>
          <td><strong>${sumRow.tikCalls} 次</strong><div class="muted-text">估 ¥${sumRow.tikCny.toFixed(2)}</div></td>
          <td><strong>${sumRow.bocCalls} 次</strong><div class="muted-text">估 ¥${sumRow.bocCny.toFixed(2)}</div></td>
          <td><strong>${sumRow.tavCalls} 次</strong><div class="muted-text">${sumRow.tavCalls} credits</div></td>
          <td><strong style="color:var(--gold);font-size:15px;">¥${sumRow.totCny.toFixed(2)}</strong></td>
          <td>—</td>
        </tr>
      </tbody>
    `;

    // Table 2: By Day
    $('admin-day-table').innerHTML = `
      <thead>
        <tr><th>日期</th><th>运行次数</th><th>成功次数</th><th>Token 消耗</th><th>LLM 实耗 (USD)</th><th>当日合计花费 (CNY)</th></tr>
      </thead>
      <tbody>
        ${d.analytics.by_day.length ? d.analytics.by_day.map((day) => `
          <tr>
            <td><strong>${esc(day.date)}</strong></td>
            <td>${day.runs}</td>
            <td>${day.succeeded}</td>
            <td>${(day.tokens / 1000).toFixed(1)}k</td>
            <td>$${day.llm_usd.toFixed(4)}</td>
            <td><strong style="color:var(--gold)">¥${day.total_cny.toFixed(2)}</strong></td>
          </tr>
        `).join('') : '<tr><td colspan="6" class="empty-state">暂无运行数据</td></tr>'}
      </tbody>
    `;

    renderAdminStudentsTable();

    // Table 4: Recent Jobs Ledger
    $('admin-jobs-table').innerHTML = `
      <thead>
        <tr>
          <th>时间</th>
          <th>船员</th>
          <th>工具</th>
          <th>状态</th>
          <th>耗时</th>
          <th>Token</th>
          <th>单次花费</th>
          <th>飞书回传</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        ${d.recent_jobs.length ? d.recent_jobs.map((j) => `
          <tr>
            <td>${esc(j.created_at)}</td>
            <td><strong>${esc(j.nickname)}</strong></td>
            <td>${esc(j.tool_short_name)}</td>
            <td><span class="pill ${j.status === 'succeeded' ? 'pill-green' : (j.status === 'failed' ? 'pill-rose' : 'pill-gold')}">${esc(j.status)}</span></td>
            <td>${esc(j.elapsed_seconds)}s</td>
            <td>${(j.total_tokens / 1000).toFixed(1)}k</td>
            <td><strong>¥${j.total_cost_cny.toFixed(2)}</strong> <span class="muted-text">($${j.llm_cost_usd.toFixed(3)})</span></td>
            <td>${j.feishu_synced ? '<span class="pill pill-green">已同步</span>' : `<span class="pill pill-gray" title="${esc(j.feishu_sync_error)}">未同步</span>`}</td>
            <td class="action-btns">
              ${j.status === 'succeeded' ? `<a class="btn btn-ghost btn-sm" href="/opc/r/${esc(j.job_id)}" target="_blank">看报告</a>` : ''}
              ${j.status === 'succeeded' && !j.feishu_synced ? `<button class="btn btn-secondary btn-sm" data-retry-fs="${esc(j.job_id)}" type="button">重试飞书</button>` : ''}
            </td>
          </tr>
        `).join('') : '<tr><td colspan="9" class="empty-state">暂无运行流水</td></tr>'}
      </tbody>
    `;

    $('admin-jobs-table').querySelectorAll('[data-retry-fs]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const jid = btn.dataset.retryFs;
        btn.disabled = true;
        const r = await apiFetch(`/admin/retry-feishu/${jid}`, { method: 'POST', body: '{}' });
        toast(r.ok ? '✅ 飞书回传成功' : `❌ 回传失败：${r.error}`);
        loadAdminDashboard(false);
      });
    });
  }

  function renderAdminStudentsTable() {
    const d = state.adminData;
    if (!d) return;
    const kw = ($('admin-student-search').value || '').trim().toLowerCase();
    const list = d.students.filter((s) => !kw || s.nickname.toLowerCase().includes(kw));

    $('admin-student-table').innerHTML = `
      <thead>
        <tr>
          <th>船员群昵称</th>
          <th>总表 W02</th>
          <th>工具 2/3 状态</th>
          <th>已用 / 额度（工具1·工具2·工具3）</th>
          <th>累计花费</th>
          <th>快捷管理（同步飞书总表）</th>
        </tr>
      </thead>
      <tbody>
        ${list.length ? list.map((s) => {
          const t1 = s.tools.tool1, t2 = s.tools.tool2, t3 = s.tools.tool3;
          const fmtQ = (x) => x.unlimited ? `${x.used}/∞` : `${x.used}/${x.limit}`;
          return `
            <tr>
              <td><strong>${esc(s.nickname)}</strong> <span class="muted-text">${esc(s.batch_label)}</span></td>
              <td>${esc(s.w02_status || '未交')}</td>
              <td>
                ${s.t2_t3_unlocked
                  ? `<span class="pill pill-green">已解锁</span> <span class="muted-text">${esc(s.unlock_reason)}</span>`
                  : `<span class="pill pill-gray">🔒 未解锁</span>`}
              </td>
              <td style="font-family:var(--mono);font-size:12px;">工具1:${fmtQ(t1)} · 工具2:${fmtQ(t2)} · 工具3:${fmtQ(t3)}</td>
              <td><strong>¥${Number(s.total_cny || 0).toFixed(2)}</strong> <span class="muted-text">(${s.total_runs}次)</span></td>
              <td class="action-btns">
                ${!s.t2_t3_unlocked
                  ? `<button class="btn btn-primary btn-sm" data-ov="unlock_t2_t3" data-nick="${esc(s.nickname)}" type="button">✅ 解锁工具2+3</button>`
                  : `<button class="btn btn-ghost btn-sm" data-ov="lock_t2_t3" data-nick="${esc(s.nickname)}" type="button">恢复锁定</button>`}
                <button class="btn btn-secondary btn-sm" data-ov="add_tool1" data-nick="${esc(s.nickname)}" type="button">+工具1</button>
                <button class="btn btn-secondary btn-sm" data-ov="add_tool2" data-nick="${esc(s.nickname)}" type="button">+工具2</button>
                <button class="btn btn-secondary btn-sm" data-ov="add_tool3" data-nick="${esc(s.nickname)}" type="button">+工具3</button>
              </td>
            </tr>
          `;
        }).join('') : '<tr><td colspan="6" class="empty-state">无匹配船员</td></tr>'}
      </tbody>
    `;

    $('admin-student-table').querySelectorAll('[data-ov]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const nick = btn.dataset.nick;
        const action = btn.dataset.ov;
        btn.disabled = true;
        const r = await apiFetch('/admin/override', {
          method: 'POST',
          body: JSON.stringify({ nickname: nick, action }),
        });
        if (r.ok) {
          toast(`✅ 已更新「${nick}」权限${r.feishu_warning ? '（飞书同步提醒：' + r.feishu_warning + '）' : ''}`);
          loadAdminDashboard(false);
        } else {
          toast('❌ 操作失败：' + (r.error || ''));
          btn.disabled = false;
        }
      });
    });
  }

  // ---- Primary Minimalist Evidence Pack UI ----
  function parseTagList(raw) {
    return String(raw || '')
      .split(/[，,、\n\r;；]+/)
      .map((s) => s.trim())
      .filter(Boolean)
      .filter((v, i, arr) => arr.indexOf(v) === i);
  }

  function updateEpKeywordCount() {
    const kws = parseTagList($('ep-keywords')?.value || '');
    const el = $('ep-kw-count');
    if (el) {
      el.textContent = `${kws.length} / 6 个`;
      el.style.color = kws.length > 6 ? 'var(--rose)' : '';
    }
  }

  function updateEpStage1Count() {
    const len = ($('ep-stage1-text')?.value || '').length;
    const el = $('ep-stage1-count');
    if (el) {
      el.textContent = `${len} / 12000`;
    }
  }

  function selectEpStage(stageNum) {
    state.epStage = stageNum;
    document.querySelectorAll('#ep-stage-picker .ep-stage-card').forEach((card) => {
      const active = Number(card.dataset.stage) === stageNum;
      card.classList.toggle('active', active);
      card.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function updateEpQuotaBadge(quota) {
    if (!quota || !quota.stage) return;
    const tag = $(`ep-stage-q-${quota.stage}`);
    if (tag) {
      tag.textContent = quota.unlimited
        ? '不限次（白名单）'
        : `剩 ${quota.remaining ?? 0}/${quota.limit ?? state.epStageLimit} 次`;
    }
  }

  function renderEvidenceResult(data) {
    state.epResult = data;
    state.epShowRaw = false;

    const card = $('ep-result');
    card.classList.remove('hidden');

    const st = data.stage || state.epStage;
    const stats = data.stats || {};
    const quota = data.quota || {};
    const items = data.items || [];

    $('ep-res-eyebrow').textContent = `调研证据包已生成 · 编号 ${data.request_id || ''}`;
    $('ep-res-title').textContent = STAGE_TITLES[st] || `第 ${st} 档调研证据包`;

    const okList = (stats.channels_ok || []).map((c) => CHANNEL_CN[c] || c).join('、') || '无';
    const failList = (stats.channels_failed || []).map((c) => CHANNEL_CN[c] || c).join('、');
    $('ep-res-stats').textContent =
      `原始 ${stats.total_raw || 0} 条 → 有效 ${stats.total_kept || items.length} 条 · 去重 ${stats.deduped || 0} · 去广告 ${stats.ad_filtered || 0} · 覆盖通道：${okList}` +
      (failList ? `（降级跳过：${failList}）` : '');

    const qPill = $('ep-res-quota');
    if (quota.unlimited) {
      const displayText = quota.display_text || `不限次（白名单，累计已用 ${quota.used ?? 0} 次）`;
      qPill.textContent = `第 ${quota.stage || st} 档 · ${displayText}`;
      qPill.className = 'quota-pill';
    } else {
      qPill.textContent = `第 ${quota.stage || st} 档剩余 ${quota.remaining ?? 0} / ${quota.limit ?? state.epStageLimit} 次`;
      qPill.className = `quota-pill${Number(quota.remaining) <= 0 ? ' exhausted' : ''}`;
    }
    updateEpQuotaBadge(quota);

    // Render auto-extracted query summary bar + 1-click refine button
    const eq = data.extracted_query || null;
    const eqBar = $('ep-extracted-bar');
    if (eqBar && eq && Array.isArray(eq.keywords) && eq.keywords.length) {
      eqBar.classList.remove('hidden');
      const srcLabelMap = {
        auto_split: '🔍 系统已从你的 3 段话自动拆出以下检索词',
        hybrid: '🔍 已按你手动填写的检索词搜索（并用 3 段话补全背景）',
        manual: '🔍 本次使用的手动检索词',
      };
      $('ep-extracted-label').textContent = srcLabelMap[eq.source] || '🔍 本次实际检索词';
      $('ep-extracted-chips').innerHTML = eq.keywords
        .map((k) => `<span class="ep-kw-chip">${esc(k)}</span>`)
        .join('');
      const metaParts = [];
      if (eq.region) metaParts.push(`地域：${eq.region}`);
      if (Array.isArray(eq.competitors) && eq.competitors.length) metaParts.push(`指定竞品：${eq.competitors.join('、')}`);
      if (eq.focus) metaParts.push(`聚焦：${eq.focus}`);
      const metaEl = $('ep-extracted-meta');
      if (metaParts.length) {
        metaEl.textContent = metaParts.join(' ｜ ');
        metaEl.classList.remove('hidden');
      } else {
        metaEl.classList.add('hidden');
      }
    } else if (eqBar) {
      eqBar.classList.add('hidden');
    }

    $('ep-raw-md').value = data.evidence_md || '';
    $('ep-raw-wrap').classList.add('hidden');
    $('ep-items-preview').classList.remove('hidden');
    $('btn-ep-toggle-view').textContent = '查看原始 Markdown';

    const listEl = $('ep-items-preview');
    listEl.innerHTML = items.map((it) => {
      const srcName = SOURCE_CN[it.source] || it.source || '网页';
      const safeUrl = (it.url && /^https?:\/\//i.test(it.url)) ? it.url : '';
      return `
        <article class="ep-item-card">
          <div class="ep-item-top">
            <span class="ep-item-id">[${esc(it.id)}]</span>
            <span class="ep-item-src">${esc(srcName)}</span>
            ${it.published_at ? `<span class="ep-item-date">${esc(it.published_at)}</span>` : ''}
          </div>
          <div class="ep-item-title">${esc(it.title)}</div>
          <div class="ep-item-snippet">${esc(it.snippet)}</div>
          ${safeUrl ? `<a class="ep-item-link" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">原文链接：${esc(safeUrl)} ↗</a>` : ''}
        </article>
      `;
    }).join('');

    card.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function downloadEvidenceMarkdown() {
    if (!state.epResult || !state.epResult.evidence_md) {
      toast('请先获取调研证据包');
      return;
    }
    try {
      const blob = new Blob([state.epResult.evidence_md], { type: 'text/markdown;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      triggerDownload(url, 'evidence_pack.md');
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      toast('✅ 已开始下载 evidence_pack.md（微信内如不支持下载，可点「一键复制 Markdown」）', 3600);
    } catch {
      toast('当前浏览器不支持直接下载，请点「一键复制 Markdown」', 3600);
    }
  }

  function openLegacyDrawer() {
    const drawer = $('legacy-dify-drawer');
    if (drawer && !drawer.open) {
      drawer.open = true;
    }
  }

  function bindEvidenceEvents() {
    // Restore saved nickname for convenience
    try {
      const savedNick = localStorage.getItem('qb_opc_ep_nick') || '';
      if (savedNick && $('ep-nickname') && !$('ep-nickname').value) {
        $('ep-nickname').value = savedNick;
      }
    } catch {}

    document.querySelectorAll('#ep-stage-picker .ep-stage-card').forEach((card) => {
      card.addEventListener('click', () => selectEpStage(Number(card.dataset.stage) || 1));
    });

    $('ep-keywords').addEventListener('input', updateEpKeywordCount);
    if ($('ep-stage1-text')) {
      $('ep-stage1-text').addEventListener('input', updateEpStage1Count);
    }

    if ($('btn-ep-fill-refine')) {
      $('btn-ep-fill-refine').addEventListener('click', () => {
        const eq = state.epResult?.extracted_query;
        if (!eq) return;
        $('ep-keywords').value = (eq.keywords || []).join('，');
        $('ep-competitors').value = (eq.competitors || []).join('，');
        $('ep-region').value = eq.region || '';
        $('ep-focus').value = eq.focus || '';
        updateEpKeywordCount();
        const adv = $('ep-advanced-drawer');
        if (adv) {
          adv.open = true;
          adv.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
        $('ep-keywords').focus();
        toast('✅ 已把拆出的检索词填入微调区，可修改后直接重拉');
      });
    }

    $('btn-ep-copy').addEventListener('click', () => {
      if (!state.epResult || !state.epResult.evidence_md) return;
      copyText(state.epResult.evidence_md, '✅ 已复制完整证据包 Markdown，直接去网页 AI 粘贴即可！');
    });

    $('btn-ep-download').addEventListener('click', downloadEvidenceMarkdown);

    $('btn-ep-toggle-view').addEventListener('click', () => {
      state.epShowRaw = !state.epShowRaw;
      $('ep-raw-wrap').classList.toggle('hidden', !state.epShowRaw);
      $('ep-items-preview').classList.toggle('hidden', state.epShowRaw);
      $('btn-ep-toggle-view').textContent = state.epShowRaw ? '切换卡片预览' : '查看原始 Markdown';
    });

    $('form-evidence-pack').addEventListener('submit', async (e) => {
      e.preventDefault();
      const errEl = $('ep-error');
      errEl.classList.add('hidden');

      const nickname = $('ep-nickname').value.trim();
      const accessCode = $('ep-access-code').value.trim();
      const stage1Text = ($('ep-stage1-text')?.value || '').trim();
      const keywords = parseTagList($('ep-keywords').value);
      const competitors = parseTagList($('ep-competitors').value).slice(0, 5);
      const region = $('ep-region').value.trim();
      const focus = $('ep-focus').value.trim();

      if (!nickname) {
        errEl.textContent = '请先填写你的微信群昵称。';
        errEl.classList.remove('hidden');
        return;
      }
      if (!accessCode) {
        errEl.textContent = '请先填写营期口令。';
        errEl.classList.remove('hidden');
        return;
      }
      if (!stage1Text && keywords.length < 1) {
        errEl.textContent = '请粘贴第 1 课《找方向》产出的 3 段话完整版，或展开下方高级区手动填写 1–6 个关键词。';
        errEl.classList.remove('hidden');
        return;
      }
      if (keywords.length > 6) {
        errEl.textContent = '手动检索关键词最多支持 6 个，请精简后再试。';
        errEl.classList.remove('hidden');
        return;
      }

      try {
        localStorage.setItem('qb_opc_ep_nick', nickname);
      } catch {}

      const btn = $('btn-ep-submit');
      const origText = btn.textContent;
      btn.disabled = true;
      btn.textContent = '⏳ 正在自动拆词并多通道实时采数…';

      try {
        const reqBody = {
          nickname,
          access_code: accessCode,
          stage: state.epStage,
          competitors,
          region,
          focus,
        };
        if (stage1Text) reqBody.stage1_text = stage1Text;
        if (keywords.length) reqBody.keywords = keywords;

        const resp = await fetch(EVIDENCE_ENDPOINT, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(reqBody),
        });
        const text = await resp.text();
        let data = {};
        try {
          data = JSON.parse(text);
        } catch {
          data = { ok: false, error_code: 'INTERNAL_ERROR', message: `服务端返回异常 (${resp.status})，本次未扣次。` };
        }

        if (data.quota) {
          updateEpQuotaBadge(data.quota);
        }

        if (!resp.ok || !data.ok) {
          const msg = data.message || data.error || `请求失败 (${resp.status})`;
          let extra = '';
          if (data.quota && data.quota.charged === false) {
            if (data.quota.unlimited) {
              const displayText = data.quota.display_text || `不限次（白名单，累计已用 ${data.quota.used ?? 0} 次）`;
              extra = `（本次未扣次；第 ${data.quota.stage} 档 · ${displayText}）`;
            } else {
              extra = `（本次未扣次；第 ${data.quota.stage} 档剩余 ${data.quota.remaining ?? 0}/${data.quota.limit ?? state.epStageLimit} 次）`;
            }
          }
          errEl.textContent = msg.includes('不扣次') || msg.includes('未扣次') ? msg : `${msg}${extra}`;
          errEl.classList.remove('hidden');
          return;
        }

        renderEvidenceResult(data);
        toast(`✅ 已生成 ${data.stats?.total_kept || 0} 条高信噪比证据！`);
      } catch {
        errEl.textContent = '网络连接异常，请检查网络后重试（本次未扣次）。';
        errEl.classList.remove('hidden');
      } finally {
        btn.disabled = false;
        btn.textContent = origText;
      }
    });
  }

  // ---- Session & Bootstrap ----
  async function refreshSessionState(forceFeishu = false) {
    const me = await apiFetch(`/me${forceFeishu ? '?refresh=1' : ''}`);
    if (!me.ok || !me.authenticated) {
      state.authenticated = false;
      state.isAdmin = false;
      state.entitlements = null;
      showLoginView();
      return;
    }
    state.authenticated = true;
    state.isAdmin = Boolean(me.is_admin);
    state.entitlements = me.entitlements;

    // Pre-fill evidence nickname from authenticated student if blank
    if ($('ep-nickname') && !$('ep-nickname').value && state.entitlements?.nickname) {
      $('ep-nickname').value = state.entitlements.nickname;
    }

    const jobsRes = await apiFetch('/jobs');
    if (jobsRes.ok) {
      state.jobs = jobsRes.jobs || [];
      state.latestHandoffs = jobsRes.latest_handoffs || {};
    }

    renderTopbar();
    if (state.viewMode === 'admin' && state.isAdmin) {
      openLegacyDrawer();
      await loadAdminDashboard(false);
    } else {
      state.viewMode = 'workspace';
      $('view-login').classList.add('hidden');
      $('view-admin').classList.add('hidden');
      $('view-workspace').classList.remove('hidden');
      renderHistory();
      selectTool(state.activeTool);
      if (forceFeishu) toast('✅ 已实时同步飞书总表最新解锁与额度状态');
    }
  }

  function showLoginView() {
    state.viewMode = 'login';
    renderTopbar();
    $('view-workspace').classList.add('hidden');
    $('view-admin').classList.add('hidden');
    $('view-permalink').classList.add('hidden');
    $('view-login').classList.remove('hidden');
  }

  async function initPermalinkView(jobId) {
    state.viewMode = 'permalink';
    $('view-evidence').classList.add('hidden');
    $('legacy-dify-drawer').classList.add('hidden');
    $('view-login').classList.add('hidden');
    $('view-workspace').classList.add('hidden');
    $('view-admin').classList.add('hidden');
    $('view-permalink').classList.remove('hidden');

    const res = await apiFetch(`/reports/${jobId}`);
    if (!res.ok || !res.job) {
      $('pl-title').textContent = '未找到该报告';
      $('pl-meta').textContent = res.error || '链接可能无效，请确认报告编号。';
      return;
    }
    const j = res.job;
    $('pl-title').textContent = `${j.tool_title} · ${j.nickname}`;
    $('pl-meta').textContent = `生成时间：${j.finished_at || j.created_at} ｜ 编号：${j.job_id} ｜ 状态：${j.status}`;
    if (j.status === 'succeeded') {
      await renderReportInto($('pl-report-slot'), j, false);
    } else {
      $('pl-report-slot').innerHTML = `<div class="card" style="padding:24px;">该任务当前状态为：<strong>${esc(j.status)}</strong>（${esc(j.progress_stage)}）</div>`;
    }
  }

  function bindEvents() {
    // Login mode switch
    document.querySelectorAll('.login-tab').forEach((tab) => {
      tab.addEventListener('click', () => {
        document.querySelectorAll('.login-tab').forEach((t) => t.classList.remove('active'));
        tab.classList.add('active');
        const mode = tab.dataset.mode;
        $('form-login-student').classList.toggle('hidden', mode !== 'student');
        $('form-login-admin').classList.toggle('hidden', mode !== 'admin');
        $('login-error').classList.add('hidden');
      });
    });

    $('form-login-student').addEventListener('submit', async (e) => {
      e.preventDefault();
      const btn = $('btn-login-student');
      const errEl = $('login-error');
      errEl.classList.add('hidden');
      btn.disabled = true;
      btn.textContent = '验证中…';
      try {
        const res = await apiFetch('/auth/login', {
          method: 'POST',
          body: JSON.stringify({
            mode: 'student',
            nickname: $('input-nickname').value.trim(),
            access_code: $('input-access-code').value.trim(),
          }),
        });
        if (!res.ok) {
          errEl.textContent = res.error || '登录失败';
          errEl.classList.remove('hidden');
        } else {
          toast('✅ 欢迎回来！');
          await refreshSessionState(false);
        }
      } finally {
        btn.disabled = false;
        btn.textContent = '验证身份并进入工作台';
      }
    });

    $('form-login-admin').addEventListener('submit', async (e) => {
      e.preventDefault();
      const btn = $('btn-login-admin');
      const errEl = $('login-error');
      errEl.classList.add('hidden');
      btn.disabled = true;
      btn.textContent = '验证中…';
      try {
        const res = await apiFetch('/auth/login', {
          method: 'POST',
          body: JSON.stringify({
            mode: 'admin',
            nickname: $('input-admin-nick').value.trim() || '乔不不斯',
            admin_secret: $('input-admin-secret').value.trim(),
          }),
        });
        if (!res.ok) {
          errEl.textContent = res.error || '管理口令错误';
          errEl.classList.remove('hidden');
        } else {
          toast('👑 已进入老板管理模式');
          await refreshSessionState(false);
          await loadAdminDashboard(true);
        }
      } finally {
        btn.disabled = false;
        btn.textContent = '进入工作台 & 成本驾驶舱';
      }
    });

    $('input-primary').addEventListener('input', updateCharCounts);
    $('input-secondary').addEventListener('input', updateCharCounts);

    $('form-run-tool').addEventListener('submit', async (e) => {
      e.preventDefault();
      const spec = state.config.tools.find((t) => t.key === state.activeTool);
      const errEl = $('run-error');
      errEl.classList.add('hidden');
      const btn = $('btn-submit-run');
      btn.disabled = true;
      btn.textContent = '正在提交任务…';
      try {
        const inputs = {
          [spec.primary_field.name]: $('input-primary').value.trim(),
          [spec.secondary_field.name]: $('input-secondary').value.trim(),
        };
        const res = await apiFetch('/jobs', {
          method: 'POST',
          body: JSON.stringify({ tool_key: spec.key, inputs }),
        });
        if (!res.ok) {
          errEl.textContent = res.error || '提交失败';
          errEl.classList.remove('hidden');
          btn.disabled = false;
          btn.textContent = '▷ 开始云端推演';
          return;
        }
        state.entitlements = res.entitlements;
        state.jobs.unshift(res.job);
        renderStepper();
        renderHistory();
        showRunningJob(res.job);
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove('hidden');
        btn.disabled = false;
        btn.textContent = '▷ 开始云端推演';
      }
    });

    $('btn-refresh-me').addEventListener('click', () => refreshSessionState(true));
    $('btn-lock-refresh').addEventListener('click', () => refreshSessionState(true));
    $('btn-lock-goto-t1').addEventListener('click', () => selectTool('tool1'));
    $('btn-owner-cockpit').addEventListener('click', () => {
      openLegacyDrawer();
      loadAdminDashboard(false);
    });
    $('btn-back-workspace').addEventListener('click', () => {
      openLegacyDrawer();
      state.viewMode = 'workspace';
      $('view-admin').classList.add('hidden');
      $('view-workspace').classList.remove('hidden');
      renderTopbar();
      selectTool(state.activeTool);
    });
    $('btn-logout').addEventListener('click', async () => {
      stopPolling();
      await apiFetch('/auth/logout', { method: 'POST', body: '{}' });
      state.authenticated = false;
      state.isAdmin = false;
      state.entitlements = null;
      showLoginView();
      toast('已退出登录');
    });

    $('btn-admin-refresh').addEventListener('click', () => loadAdminDashboard(true));
    $('btn-admin-refresh-bal').addEventListener('click', async () => {
      const btn = $('btn-admin-refresh-bal');
      btn.disabled = true;
      btn.textContent = '⏳ 查询中…';
      try {
        const r = await apiFetch('/admin/balances?refresh=1');
        if (r.ok && state.adminData) {
          state.adminData.balances = r.balances;
          renderBalanceCards();
          toast('✅ 已刷新四大上游接口实时余额');
        }
      } finally {
        btn.disabled = false;
        btn.textContent = '🔄 实时查余额';
      }
    });
    $('btn-admin-sync-roster').addEventListener('click', async () => {
      const r = await apiFetch('/admin/sync-roster', { method: 'POST', body: '{}' });
      toast(r.ok ? `✅ 已同步 ${r.roster_count} 位船员` : `❌ 同步失败：${r.error}`);
      loadAdminDashboard(false);
    });
    $('btn-admin-test-net').addEventListener('click', async () => {
      const b = $('admin-net-banner');
      b.classList.remove('hidden');
      b.textContent = '⏳ 正在从阿里云 ECS 实测连通 Dify API 与飞书 Open API…';
      const r = await apiFetch('/admin/test-connectivity');
      if (r.ok) {
        b.innerHTML = `
          <strong>🌐 服务器实时连通探测：</strong>
          Dify API：${r.dify.ok ? '✅' : '❌'} ${esc(r.dify.detail)}（${r.dify.ms}ms）
          &nbsp;｜&nbsp;
          飞书 API：${r.feishu.ok ? '✅' : '❌'} ${esc(r.feishu.detail)}（${r.feishu.ms}ms）
        `;
      }
    });
    $('admin-student-search').addEventListener('input', renderAdminStudentsTable);
  }

  async function boot() {
    bindEvidenceEvents();
    bindEvents();
    const cfg = await apiFetch('/config');
    if (cfg.ok) {
      state.config = cfg;
      if (cfg.evidence_stage_limit) {
        state.epStageLimit = Number(cfg.evidence_stage_limit) || 5;
        if ($('ep-limit-pill')) {
          $('ep-limit-pill').textContent = `每档独立 ${state.epStageLimit} 次`;
        }
        [1, 2, 3].forEach((s) => {
          const el = $(`ep-stage-q-${s}`);
          if (el) el.textContent = `上限 ${state.epStageLimit} 次`;
        });
      }
    }

    // Check URL permalink (/opc/r/r_xxxx)
    const mPerm = window.location.pathname.match(/\/opc\/r\/(r_[a-f0-9]+)\/?$/);
    if (mPerm) {
      await initPermalinkView(mPerm[1]);
      return;
    }

    // Check query params (?stage=1|2|3, ?tool=1|2|3, ?legacy=1)
    const params = new URLSearchParams(window.location.search);
    const sParam = Number(params.get('stage'));
    if (sParam === 1 || sParam === 2 || sParam === 3) {
      selectEpStage(sParam);
    }
    const tParam = params.get('tool');
    if (tParam === '1' || tParam === 'tool1') { state.activeTool = 'tool1'; openLegacyDrawer(); }
    if (tParam === '2' || tParam === 'tool2') { state.activeTool = 'tool2'; openLegacyDrawer(); }
    if (tParam === '3' || tParam === 'tool3') { state.activeTool = 'tool3'; openLegacyDrawer(); }
    if (params.get('legacy') === '1') openLegacyDrawer();

    await refreshSessionState(false);
  }

  boot();
})();
