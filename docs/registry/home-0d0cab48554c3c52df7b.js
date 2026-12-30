(() => {
  'use strict';
  const t = xray.t;
  const bootEl = document.getElementById('homeBootstrap');
  if (!bootEl) return;
  const boot = JSON.parse(bootEl.textContent);
  const SITE = 'https://unstone.github.io/dsh-xray';
  const HOT = new Set(['runtime_patch', 'prompt_surface', 'api_intercept', 'exec', 'eval', 'token_env', 'install_script']);
  const POWERFUL = new Set(['subprocess', 'apiProxy', 'systemPrompt', 'sandbox', 'webServer', 'approval']);

  const listEl = document.getElementById('homeList');
  const statusEl = document.getElementById('homeStatus');
  const inputEl = document.getElementById('homeQ');
  const browseLink = document.getElementById('browseAllLink');
  const tabsEl = document.getElementById('homeTabs');

  const detailCache = new Map();
  const shardRequests = new Map();
  let fullIndex = null;
  let indexPromise = null;
  let activeTab = 'popular';
  let query = '';
  let composing = false;
  let debounceTimer = null;
  let reqSeq = 0;

  const esc = v => String(v ?? '').replace(/[&<>"']/g,
    c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

  function unpackRow(raw) {
    const obj = Array.isArray(raw)
      ? {repo: raw[0], stars: raw[1], description: raw[2], type: raw[3], level: raw[4], injects: raw[5] || [], flags: raw[6] || []}
      : raw;
    obj._h = `${obj.repo} ${obj.description || ''} ${(obj.injects || []).join(' ')} ${(obj.flags || []).join(' ')}`.toLowerCase();
    return obj;
  }

  const featured = (boot.featured || []).map(unpackRow);
  const tabSlices = {
    popular: featured,
    low: (boot.tabs?.low || []).map(unpackRow),
    high: (boot.tabs?.high || []).map(unpackRow),
  };

  async function fetchJSON(path) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 30000);
    try {
      const res = await fetch(path, {signal: ctrl.signal});
      if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
      return await res.json();
    } finally {
      clearTimeout(timer);
    }
  }

  function loadIndex(showProgress) {
    if (fullIndex) return Promise.resolve(fullIndex);
    if (!indexPromise) {
      const paths = boot.indexes || [];
      const parts = new Array(paths.length);
      let cursor = 0, done = 0;
      const worker = async () => {
        while (cursor < paths.length) {
          const idx = cursor++;
          const path = paths[idx];
          if (!shardRequests.has(path)) {
            shardRequests.set(path, fetchJSON(path).then(payload => {
              const rows = Array.isArray(payload) ? payload : (payload && payload.v === 2 && Array.isArray(payload.rows) ? payload.rows : null);
              if (!rows) throw new Error(`Invalid shard: ${path}`);
              return rows.map(unpackRow);
            }).catch(err => { shardRequests.delete(path); throw err; }));
          }
          parts[idx] = await shardRequests.get(path);
          done++;
          if (showProgress && query) setStatus(t('reg.indexProgress', done, paths.length));
        }
      };
      const workers = Array.from({length: Math.min(4, paths.length)}, worker);
      indexPromise = Promise.allSettled(workers).then(results => {
        const fail = results.find(r => r.status === 'rejected');
        if (fail) throw fail.reason;
        fullIndex = parts.flat();
        return fullIndex;
      }).catch(err => { indexPromise = null; throw err; });
    }
    return indexPromise;
  }

  function setStatus(msg, retry) {
    statusEl.replaceChildren();
    if (!msg) return;
    statusEl.append(document.createTextNode(msg));
    if (retry) {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = t('reg.retry');
      b.addEventListener('click', retry);
      statusEl.append(' ', b);
    }
  }

  async function loadCard(repo) {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(repo));
    const key = (new Uint8Array(digest)[0] % 64).toString(16).padStart(2, '0');
    const path = boot.details[key];
    if (!path) throw new Error(`Missing shard for ${repo}`);
    if (!detailCache.has(path)) {
      detailCache.set(path, fetchJSON(path).catch(err => { detailCache.delete(path); throw err; }));
    }
    const shard = await detailCache.get(path);
    if (!shard || shard[repo]?.repo !== repo) throw new Error(`Missing card: ${repo}`);
    return shard[repo];
  }

  function renderLayeredDetail(card) {
    const slug = card.repo.replace('/', '__');
    const flags = card.flags || [];
    let summaryHtml = '';
    if (card.level < 0) {
      summaryHtml = `<div class="plain-ok">${esc(card.status || t('reg.unscanned'))}</div>`;
    } else if (!flags.length) {
      summaryHtml = `<div class="plain-ok">${esc(t('detail.noneBox'))}</div>`;
    } else {
      const seen = new Set();
      const cards = [];
      for (const f of flags) {
        const title = t('plain.' + f.id);
        if (seen.has(title)) continue;
        seen.add(title);
        const descKey = 'plainDesc.' + f.id;
        const desc = t(descKey) === descKey ? (f.evidence || '') : t(descKey);
        cards.push(`<div class="plain-item"><strong>${esc(title)}</strong><span>${esc(desc)}</span></div>`);
        if (cards.length >= 6) break;
      }
      summaryHtml = `<div class="plain-grid">${cards.join('')}</div>`;
    }

    const evRows = flags.map(f =>
      `<tr><td>${esc(t('plain.' + f.id))}</td>`
      + `<td><code class="flag-id ${HOT.has(f.id) ? '' : 'quiet'}">${esc(f.id)}</code></td>`
      + `<td class="ev-path">${esc(f.evidence || '')}</td></tr>`
    ).join('');
    const evTable = evRows
      ? `<div class="table-wrap"><table class="ev-table"><thead><tr><th>${esc(t('detail.colCapability'))}</th><th>${esc(t('detail.colFlag'))}</th><th>${esc(t('detail.colEvidence'))}</th></tr></thead><tbody>${evRows}</tbody></table></div>`
      : '';

    let kvHtml = '';
    for (const [k, labelKey] of [['injects', 'services'], ['hooks', 'hooks'], ['domains', 'domains'], ['env', 'env']]) {
      if (card[k]?.length) {
        kvHtml += `<div class="kv-group"><div class="kv-label">${esc(t('reg.' + labelKey))} (${card[k].length})</div><div class="kv">`
          + card[k].map(s => `<span class="${k === 'injects' && POWERFUL.has(s) ? 'pw' : ''}">${esc(s)}</span>`).join('')
          + '</div></div>';
      }
    }
    const partial = card.tool_reg_analysis?.status === 'partial';
    const toolsNote = card.level >= 0
      ? `<p class="row-note" style="margin-top:10px">${esc(partial ? t('reg.toolsPartial', card.tool_regs) : t('reg.tools', card.tool_regs || 0, card.files_scanned || 0))}</p>`
      : '';

    return `<div class="detail-inner">
      <div class="detail-top">
        <span class="detail-heading">${esc(t('detail.whatTitle'))}</span>
        <div class="detail-links">
          <a href="p/${esc(slug)}.html">${esc(t('detail.openCard'))}</a>
          <a href="https://github.com/${esc(card.repo)}" target="_blank" rel="nofollow ugc noopener">${esc(t('detail.openGithub'))}</a>
        </div>
      </div>
      ${card.refresh_status === 'deferred' ? `<p class="row-note">${esc(t('reg.deferred'))}</p>` : ''}
      ${summaryHtml}
      <details class="evidence-fold">
        <summary>${esc(t('detail.evidenceTitle'))} (${flags.length})</summary>
        ${evTable}${toolsNote}${kvHtml}
      </details>
      <div class="badge-bar" data-badge-slot></div>
    </div>`;
  }

  function renderRows(rows, totalCount) {
    if (!rows.length) {
      listEl.innerHTML = `<div class="empty">${esc(t('reg.empty'))}</div>`;
    } else {
      listEl.innerHTML = rows.map((p, i) => {
        const tier = xray.tierInfo(p.level);
        const summary = p.level < 0 ? '' : xray.summarizeFlags(p.flags);
        const nonPlug = p.type && p.type !== 'plugin' && p.type !== 'unknown'
          ? `<div class="row-note">${esc(t('reg.type.' + p.type))}</div>` : '';
        return `<div class="row" data-repo="${esc(p.repo)}">
          <div class="row-head" role="button" tabindex="0" aria-expanded="false" aria-controls="h-detail-${i}">
            <div class="row-main">
              <div class="row-title-line">
                <div class="row-name"><a href="p/${esc(p.repo.replace('/', '__'))}.html">${esc(p.repo)}</a></div>
                <span class="row-stars">★ ${esc(xray.formatStars(p.stars))}</span>
              </div>
              <div class="row-desc">${esc(p.description || '')}</div>
              ${nonPlug}
            </div>
            <div class="signal">
              <span class="dot ${tier.cls}"></span>
              <span class="sig-tier ${tier.cls}">${esc(tier.label)}</span>
              ${summary ? `<span class="sig-summary">${esc(summary)}</span>` : ''}
            </div>
            <div class="row-action">${esc(t('tier.view'))}</div>
          </div>
          <div class="detail" id="h-detail-${i}"></div>
        </div>`;
      }).join('');
    }
    if (query) {
      browseLink.href = `registry.html?q=${encodeURIComponent(query)}`;
      browseLink.textContent = t('hero.searchMore', totalCount);
    } else {
      const tierParam = activeTab === 'low' ? '?tier=low' : activeTab === 'high' ? '?tier=high' : '';
      browseLink.href = 'registry.html' + tierParam;
      browseLink.textContent = t('hero.browseAll', boot.scanned || boot.total);
    }
  }

  async function runQuery() {
    const seq = ++reqSeq;
    if (!query) {
      setStatus('');
      renderRows(tabSlices[activeTab] || featured, boot.scanned || boot.total);
      return;
    }
    const key = query.toLowerCase();
    // Show instant partial hits from preloaded pool while full index loads.
    if (!fullIndex) {
      const quickPool = [...featured, ...tabSlices.low, ...tabSlices.high];
      const seen = new Set();
      const quickHits = quickPool.filter(p => !seen.has(p.repo) && seen.add(p.repo) && p._h.includes(key));
      if (quickHits.length) renderRows(quickHits.slice(0, 12), quickHits.length);
      setStatus(t('reg.indexLoading'));
    }
    try {
      const all = await loadIndex(true);
      if (seq !== reqSeq) return;
      const hits = all.filter(p => p._h.includes(key));
      setStatus('');
      renderRows(hits.slice(0, 12), hits.length);
    } catch (err) {
      if (seq === reqSeq) setStatus(t('reg.indexError'), runQuery);
      console.error('Home search failed', err);
    }
  }

  async function expandRow(row) {
    row.classList.add('open');
    const head = row.querySelector('.row-head');
    head.setAttribute('aria-expanded', 'true');
    head.querySelector('.row-action').textContent = t('tier.close');
    const box = row.querySelector('.detail');
    if (box.dataset.loaded || box.dataset.loading) return;
    box.dataset.loading = 'true';
    box.innerHTML = `<div class="detail-inner"><p class="row-note">${esc(t('reg.loading'))}</p></div>`;
    try {
      const card = await loadCard(row.dataset.repo);
      if (!row.isConnected) return;
      box.innerHTML = renderLayeredDetail(card);
      const slot = box.querySelector('[data-badge-slot]');
      if (slot && card.level >= 0) {
        const slug = card.repo.replace('/', '__');
        const badgeUrl = `https://img.shields.io/endpoint?url=${encodeURIComponent(SITE + '/badge/' + slug + '.json')}`;
        const md = `[![dsh-xray](${badgeUrl})](${SITE}/registry.html#${slug})`;
        const meta = document.createElement('div');
        meta.className = 'badge-meta';
        const lbl = document.createElement('span');
        lbl.textContent = t('detail.badgePrompt');
        const code = document.createElement('code');
        code.className = 'mono';
        code.textContent = md;
        meta.append(lbl, code);
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn sec sm';
        btn.textContent = t('reg.copy');
        btn.addEventListener('click', async () => {
          try { await navigator.clipboard.writeText(md); btn.textContent = t('reg.copied'); }
          catch { btn.textContent = t('reg.copyError'); }
        });
        slot.append(meta, btn);
      } else if (slot) {
        slot.remove();
      }
      box.dataset.loaded = 'true';
    } catch (err) {
      if (!row.isConnected) return;
      box.innerHTML = `<div class="detail-inner"><p class="row-note">${esc(t('reg.detailError'))} <button type="button" class="retry-btn">${esc(t('reg.retry'))}</button></p></div>`;
      box.querySelector('.retry-btn')?.addEventListener('click', () => { delete box.dataset.loading; expandRow(row); });
      console.error('Home detail load failed', err);
    } finally {
      delete box.dataset.loading;
    }
  }

  function toggleRow(head) {
    const row = head.closest('.row');
    if (row.classList.contains('open')) {
      row.classList.remove('open');
      head.setAttribute('aria-expanded', 'false');
      head.querySelector('.row-action').textContent = t('tier.view');
    } else {
      expandRow(row);
    }
  }

  // Initialize UI
  xray.applyStatic();
  xray.mountSwitcher(document.getElementById('langSwitch'));
  document.title = t('hero.pageTitle');
  document.getElementById('liveStat').textContent = t('hero.stat', {
    scanned: boot.scanned, discovered: boot.discovered || boot.total,
    c3: boot.levels['3'], c2: boot.levels['2'],
    date: (boot.generated_at || '').slice(0, 16).replace('T', ' '),
  });
  renderRows(featured, boot.scanned || boot.total);

  // Events
  tabsEl.addEventListener('click', e => {
    const btn = e.target.closest('[data-tab]');
    if (!btn) return;
    activeTab = btn.dataset.tab;
    query = '';
    inputEl.value = '';
    tabsEl.querySelectorAll('.tab-btn').forEach(b => {
      const on = b === btn;
      b.classList.toggle('on', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    runQuery();
  });

  document.getElementById('quickTry').addEventListener('click', e => {
    const btn = e.target.closest('[data-try]');
    if (!btn) return;
    inputEl.value = btn.dataset.try;
    query = btn.dataset.try.trim();
    runQuery();
    inputEl.focus();
  });

  document.getElementById('homeSearchForm').addEventListener('submit', e => {
    e.preventDefault();
    clearTimeout(debounceTimer);
    query = inputEl.value.trim();
    runQuery();
  });

  inputEl.addEventListener('compositionstart', () => { composing = true; });
  inputEl.addEventListener('compositionend', () => {
    composing = false;
    query = inputEl.value.trim();
    runQuery();
  });
  inputEl.addEventListener('input', () => {
    if (composing) return;
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => {
      query = inputEl.value.trim();
      runQuery();
    }, 120);
  });

  listEl.addEventListener('click', e => {
    if (e.target.closest('a, button, summary, details')) return;
    const head = e.target.closest('.row-head');
    if (head) toggleRow(head);
  });
  listEl.addEventListener('keydown', e => {
    if (e.target.matches('.row-head') && ['Enter', ' '].includes(e.key)) {
      e.preventDefault();
      toggleRow(e.target);
    }
  });
  document.addEventListener('keydown', e => {
    if (e.key === '/' && !e.metaKey && !e.ctrlKey && !e.altKey
        && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) {
      e.preventDefault();
      inputEl.focus();
    }
  });

  // Quietly warm compact search index on idle so first keystroke is instant.
  const idle = window.requestIdleCallback || (fn => setTimeout(fn, 900));
  idle(() => { loadIndex(false).catch(() => {}); });
})();
