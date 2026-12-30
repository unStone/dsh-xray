(() => {
  'use strict';
  const t = xray.t;
  const boot = JSON.parse(document.getElementById('registryBootstrap').textContent);
  if (boot.version !== 1) throw new Error(`Unsupported registry version: ${boot.version}`);
  const HOT = new Set(['runtime_patch', 'prompt_surface', 'api_intercept', 'exec', 'eval', 'token_env', 'install_script']);
  const POWERFUL = new Set(['subprocess', 'apiProxy', 'systemPrompt', 'sandbox', 'webServer', 'approval']);
  const SITE = 'https://unstone.github.io/dsh-xray';

  const tbl = document.getElementById('tbl');
  const status = document.getElementById('loadStatus');
  const search = document.getElementById('q');
  const lvlChips = document.getElementById('lvlChips');
  const pluginBtn = document.getElementById('pluginOnly');

  const shardRequests = new Map();
  const searchRequests = new Map();
  let index = null, indexRequest = null;
  let page = 0, lv = 'all', pluginOnly = false, query = '';
  let navigation = 0;
  let composing = false;
  let debounceTimer = null;

  const esc = value => String(value ?? '').replace(/[&<>"']/g,
    c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

  function unpackRow(raw) {
    const obj = Array.isArray(raw)
      ? {repo: raw[0], stars: raw[1], description: raw[2], type: raw[3], level: raw[4], injects: raw[5] || [], flags: raw[6] || []}
      : raw;
    obj._h = `${obj.repo} ${obj.description || ''} ${(obj.injects || []).join(' ')} ${(obj.flags || []).join(' ')}`.toLowerCase();
    return obj;
  }

  // Decode deduplicated preloaded pool once for 0ms filter switching.
  const pool = (boot.pool || []).map(unpackRow);
  const initialRows = (boot.initial || []).map(unpackRow);

  function sliceKey(level, onlyPlugin) {
    if (onlyPlugin) return level === 'all' ? 'plugin' : `plugin:${level}`;
    return level;
  }

  function preloadedSlice(level, onlyPlugin) {
    const key = sliceKey(level, onlyPlugin);
    if (boot.slices && Array.isArray(boot.slices[key])) {
      return {
        rows: boot.slices[key].map(i => pool[i]),
        total: (boot.counts && typeof boot.counts[key] === 'number') ? boot.counts[key] : boot.total,
      };
    }
    if (level === 'all' && !onlyPlugin) {
      return {rows: initialRows, total: boot.total};
    }
    return null;
  }

  async function fetchJSON(path) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 30000);
    try {
      const response = await fetch(path, {signal: controller.signal});
      if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
      return await response.json();
    } finally {
      clearTimeout(timeout);
    }
  }

  function loadIndex(showProgress) {
    if (index) return Promise.resolve(index);
    if (!indexRequest) {
      const paths = boot.indexes || [boot.index];
      const parts = new Array(paths.length);
      let cursor = 0, completed = 0;
      const loadPart = async () => {
        while (cursor < paths.length) {
          const position = cursor++;
          const path = paths[position];
          if (!searchRequests.has(path)) {
            searchRequests.set(path, fetchJSON(path).then(payload => {
              const rows = Array.isArray(payload)
                ? payload
                : (payload && payload.v === 2 && Array.isArray(payload.rows) ? payload.rows : null);
              if (!rows) throw new Error(`Invalid search shard: ${path}`);
              return rows.map(unpackRow);
            }).catch(error => { searchRequests.delete(path); throw error; }));
          }
          parts[position] = await searchRequests.get(path);
          completed++;
          if (showProgress) setStatus(t('reg.indexProgress', completed, paths.length));
        }
      };
      const workers = Array.from({length: Math.min(4, paths.length)}, loadPart);
      indexRequest = Promise.allSettled(workers).then(results => {
        const failure = results.find(result => result.status === 'rejected');
        if (failure) throw failure.reason;
        const entries = parts.flat();
        if (!Array.isArray(entries) || entries.length !== boot.total) {
          throw new Error(`Invalid registry index: expected ${boot.total} entries`);
        }
        index = entries;
        return index;
      }).catch(error => { indexRequest = null; throw error; });
    }
    return indexRequest;
  }

  function setStatus(message, retry) {
    status.replaceChildren();
    if (!message) return;
    status.append(document.createTextNode(message));
    if (retry) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = t('reg.retry');
      button.addEventListener('click', retry);
      status.append(' ', button);
    }
  }

  function matchesLevel(p) {
    if (lv === 'all') return true;
    if (lv === 'low') return p.level === 0 || p.level === 1;
    return String(p.level) === lv;
  }

  function filtered() {
    if (!index && !query && page === 0) {
      const pre = preloadedSlice(lv, pluginOnly);
      if (pre) return pre;
    }
    let rows = index || initialRows;
    if (pluginOnly) rows = rows.filter(p => p.type === 'plugin');
    if (lv !== 'all') rows = rows.filter(matchesLevel);
    if (query) {
      const key = query.toLowerCase();
      rows = rows.filter(p => p._h.includes(key));
    }
    return {rows, total: index ? rows.length : boot.total};
  }

  function render() {
    const {rows, total} = filtered();
    const maxPage = Math.max(0, Math.ceil(total / boot.page_size) - 1);
    page = Math.max(0, Math.min(page, maxPage));
    const start = page * boot.page_size;
    const visible = (!index && !query && page === 0)
      ? rows.slice(0, boot.page_size)
      : rows.slice(start, start + boot.page_size);

    tbl.innerHTML = visible.map((p, i) => {
      const tier = xray.tierInfo(p.level);
      const summary = p.level < 0 ? '' : xray.summarizeFlags(p.flags);
      const nonPlug = p.type && p.type !== 'plugin' && p.type !== 'unknown'
        ? `<div class="row-note">${esc(t('reg.type.' + p.type))}</div>` : '';
      return `<div class="row" data-repo="${esc(p.repo)}">
        <div class="row-head" role="button" tabindex="0" aria-expanded="false" aria-controls="detail-${i}">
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
        <div class="detail" id="detail-${i}"></div>
      </div>`;
    }).join('') || `<div class="empty">${esc(t('reg.empty'))}</div>`;

    document.getElementById('pageSummary').textContent =
      t('reg.range', total ? start + 1 : 0, Math.min(start + visible.length, total), total);
    document.getElementById('prevPage').disabled = page === 0;
    document.getElementById('nextPage').disabled = start + visible.length >= total;
  }

  async function update() {
    const current = ++navigation;
    // Zero-millisecond path: preloaded slice answers page 0 of every filter without blocking!
    if (!index && !query && page === 0 && preloadedSlice(lv, pluginOnly)) {
      render();
      setStatus('');
      return;
    }
    if (index) {
      render();
      setStatus('');
      return;
    }
    tbl.setAttribute('aria-busy', 'true');
    setStatus(t('reg.indexLoading'));
    try {
      await loadIndex(true);
      if (current !== navigation) return;
      render();
      setStatus('');
    } catch (error) {
      if (current === navigation) setStatus(t('reg.indexError'), update);
      console.error('Registry search index failed', error);
    } finally {
      if (current === navigation) tbl.setAttribute('aria-busy', 'false');
    }
  }

  async function loadCard(repo) {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(repo));
    const key = (new Uint8Array(digest)[0] % 64).toString(16).padStart(2, '0');
    const path = boot.details[key];
    if (!path) throw new Error(`Missing detail shard for ${repo}`);
    if (!shardRequests.has(path)) {
      const request = fetchJSON(path).catch(error => { shardRequests.delete(path); throw error; });
      shardRequests.set(path, request);
    }
    const shard = await shardRequests.get(path);
    if (shard[repo]?.repo !== repo) throw new Error(`Missing capability card: ${repo}`);
    return shard[repo];
  }

  function detail(p) {
    const slug = p.repo.replace('/', '__');
    const flags = p.flags || [];
    let summaryHtml = '';
    if (p.level < 0) {
      summaryHtml = `<div class="plain-ok">${esc(p.status || t('reg.unscanned'))}</div>`;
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
    for (const [key, label] of [['injects', 'services'], ['hooks', 'hooks'], ['domains', 'domains'], ['env', 'env']]) {
      if (p[key]?.length) {
        kvHtml += `<div class="kv-group"><div class="kv-label">${esc(t('reg.' + label))} (${p[key].length})</div><div class="kv">`
          + p[key].map(s => `<span class="${key === 'injects' && POWERFUL.has(s) ? 'pw' : ''}">${esc(s)}</span>`).join('')
          + '</div></div>';
      }
    }
    const partial = p.tool_reg_analysis?.status === 'partial';
    let toolsHtml = p.level >= 0
      ? `<p class="row-note" style="margin-top:10px">${esc(partial ? t('reg.toolsPartial', p.tool_regs) : t('reg.tools', p.tool_regs || 0, p.files_scanned || 0))}</p>`
      : '';
    if (p.tool_reg_evidence?.length) {
      toolsHtml += p.tool_reg_evidence.map(e =>
        `<div class="ev-path">${esc(e.path)}:${e.line} · ${esc(e.reason)}</div>`).join('');
    }
    if (partial) {
      toolsHtml += (p.tool_reg_analysis.diagnostics || []).map(e =>
        `<div class="ev-path">${esc(e.path)}:${e.line} · ${esc(e.reason)}</div>`).join('');
      toolsHtml += (p.tool_reg_analysis.notes || []).map(n => `<p class="row-note">${esc(n)}</p>`).join('');
    }

    return `<div class="detail-inner">
      <div class="detail-top">
        <span class="detail-heading">${esc(t('detail.whatTitle'))}</span>
        <div class="detail-links">
          <a href="p/${esc(slug)}.html">${esc(t('detail.openCard'))}</a>
          <a href="https://github.com/${esc(p.repo)}" target="_blank" rel="nofollow ugc noopener">${esc(t('detail.openGithub'))}</a>
        </div>
      </div>
      ${p.refresh_status === 'deferred' ? `<p class="row-note">${esc(t('reg.deferred'))}</p>` : ''}
      ${summaryHtml}
      <details class="evidence-fold">
        <summary>${esc(t('detail.evidenceTitle'))} (${flags.length})</summary>
        ${evTable}${toolsHtml}${kvHtml}
      </details>
      <div class="badge-bar" data-badge-slot></div>
    </div>`;
  }

  async function expand(row) {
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
      box.innerHTML = detail(card);
      const slot = box.querySelector('[data-badge-slot]');
      if (slot && card.level >= 0) {
        const slug = card.repo.replace('/', '__');
        const badgeUrl = `https://img.shields.io/endpoint?url=${encodeURIComponent(SITE + '/badge/' + slug + '.json')}`;
        const markdown = `[![dsh-xray](${badgeUrl})](${SITE}/registry.html#${slug})`;
        const meta = document.createElement('div');
        meta.className = 'badge-meta';
        const image = document.createElement('img');
        image.src = badgeUrl;
        image.alt = 'badge';
        image.loading = 'lazy';
        const text = document.createElement('code');
        text.className = 'mono';
        text.textContent = markdown;
        meta.append(image, text);
        const copy = document.createElement('button');
        copy.type = 'button';
        copy.className = 'btn sec sm';
        copy.textContent = t('reg.copy');
        copy.addEventListener('click', async () => {
          try { await navigator.clipboard.writeText(markdown); copy.textContent = t('reg.copied'); }
          catch (error) { copy.textContent = t('reg.copyError'); console.error('Badge copy failed', error); }
        });
        slot.append(meta, copy);
      } else if (slot) {
        slot.remove();
      }
      box.dataset.loaded = 'true';
    } catch (error) {
      if (!row.isConnected) return;
      box.innerHTML = `<div class="detail-inner"><p class="row-note">${esc(t('reg.detailError'))} <button type="button" class="retry-btn">${esc(t('reg.retry'))}</button></p></div>`;
      box.querySelector('.retry-btn')?.addEventListener('click', () => { delete box.dataset.loading; expand(row); });
      console.error(`Registry detail failed: ${row.dataset.repo}`, error);
    } finally {
      delete box.dataset.loading;
    }
  }

  function toggle(head) {
    const row = head.closest('.row');
    if (row.classList.contains('open')) {
      row.classList.remove('open');
      head.setAttribute('aria-expanded', 'false');
      head.querySelector('.row-action').textContent = t('tier.view');
    } else {
      expand(row);
    }
  }

  tbl.addEventListener('click', event => {
    if (event.target.closest('a, button, summary, details')) return;
    const head = event.target.closest('.row-head');
    if (head) toggle(head);
  });
  tbl.addEventListener('keydown', event => {
    if (event.target.matches('.row-head') && ['Enter', ' '].includes(event.key)) {
      event.preventDefault();
      toggle(event.target);
    }
  });

  function setActiveTab(nextLv) {
    lv = nextLv;
    lvlChips.querySelectorAll('.tab-btn').forEach(btn => {
      const on = btn.dataset.lv === nextLv;
      btn.classList.toggle('on', on);
      btn.setAttribute('aria-selected', on ? 'true' : 'false');
    });
  }

  async function openHash() {
    const slug = location.hash.slice(1);
    if (!slug) return;
    let repo;
    try { repo = decodeURIComponent(slug).replace('__', '/'); }
    catch { setStatus(t('reg.notFound')); return; }
    const current = ++navigation;
    try {
      let rows = index || initialRows;
      if (!rows.some(p => p.repo === repo)) {
        setStatus(t('reg.indexLoading'));
        rows = await loadIndex(true);
      }
      if (current !== navigation) return;
      const position = rows.findIndex(p => p.repo === repo);
      if (position < 0) { setStatus(t('reg.notFound')); return; }
      query = ''; search.value = ''; pluginOnly = false;
      setActiveTab('all');
      pluginBtn.classList.remove('on');
      pluginBtn.setAttribute('aria-pressed', 'false');
      page = Math.floor(position / boot.page_size);
      render(); setStatus('');
      const row = [...tbl.querySelectorAll('.row')].find(el => el.dataset.repo === repo);
      if (row) {
        await expand(row);
        if (row.isConnected) row.scrollIntoView({block: 'start'});
      }
    } catch (error) {
      if (current === navigation) setStatus(t('reg.indexError'), openHash);
      console.error('Registry deep link failed', error);
    } finally {
      if (current === navigation) tbl.setAttribute('aria-busy', 'false');
    }
  }

  xray.applyStatic();
  xray.mountSwitcher(document.getElementById('langSwitch'));
  document.title = t('reg.title') + ' · dsh-xray';
  document.getElementById('stats').innerHTML = t('reg.stats', {
    ...boot, c3: boot.levels['3'], c2: boot.levels['2'], date: boot.generated_at.slice(0, 16).replace('T', ' ')
  });

  // Read URL params (?q=...&tier=low|warn|high) cleanly
  const params = new URLSearchParams(location.search);
  const initTier = params.get('tier');
  if (initTier === 'low') setActiveTab('low');
  else if (initTier === 'warn' || initTier === '2') setActiveTab('2');
  else if (initTier === 'high' || initTier === '3') setActiveTab('3');
  const initQ = (params.get('q') || '').trim();
  if (initQ) {
    query = initQ;
    search.value = initQ;
    update();
  } else {
    render();
  }

  openHash();
  window.addEventListener('hashchange', openHash);

  search.addEventListener('compositionstart', () => { composing = true; });
  search.addEventListener('compositionend', () => {
    composing = false;
    query = search.value.trim();
    page = 0;
    update();
  });
  search.addEventListener('input', () => {
    if (composing) return;
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => {
      query = search.value.trim();
      page = 0;
      update();
    }, 120);
  });

  lvlChips.addEventListener('click', event => {
    const btn = event.target.closest('[data-lv]');
    if (!btn) return;
    setActiveTab(btn.dataset.lv);
    page = 0;
    update();
  });

  pluginBtn.addEventListener('click', () => {
    pluginOnly = !pluginOnly;
    page = 0;
    pluginBtn.classList.toggle('on', pluginOnly);
    pluginBtn.setAttribute('aria-pressed', pluginOnly ? 'true' : 'false');
    update();
  });

  for (const [id, step] of [['prevPage', -1], ['nextPage', 1]]) {
    document.getElementById(id).addEventListener('click', async () => {
      page += step;
      await update();
      tbl.scrollIntoView({block: 'start'});
    });
  }

  document.addEventListener('keydown', e => {
    if (e.key === '/' && !e.metaKey && !e.ctrlKey && !e.altKey
        && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) {
      e.preventDefault();
      search.focus();
    }
  });

  // Warm the 9 compact search shards in background idle time so search & paging feel instant.
  const idle = window.requestIdleCallback || (fn => setTimeout(fn, 800));
  idle(() => { loadIndex(false).catch(() => {}); });
})();
