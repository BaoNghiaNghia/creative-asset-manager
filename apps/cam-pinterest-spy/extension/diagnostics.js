/* CAM Pinterest Spy Diagnostics & Archive Dashboard Controller.
 * Works identically inside Chrome Extension tab and at http://127.0.0.1:4337/.
 */
(() => {
  'use strict';

  const API_BASE = 'http://127.0.0.1:4337/api/pinterest-spy/';

  const esc = (s) =>
    String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');

  async function apiGet(path) {
    const res = await fetch(`${API_BASE}${path}`, { cache: 'no-store' });
    const json = await res.json();
    if (!res.ok || !json.ok) throw new Error(json.error || `HTTP ${res.status}`);
    return json;
  }

  async function apiPost(path, body) {
    const res = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CAM-Pinterest-Spy': 'extension'
      },
      body: JSON.stringify(body || {})
    });
    const json = await res.json();
    if (!res.ok || !json.ok) throw new Error(json.error || `HTTP ${res.status}`);
    return json;
  }

  function tmBadge(risk) {
    if (risk === 'potential_conflict') return '<span class="pill danger">⚠ Conflict</span>';
    if (risk === 'review') return '<span class="pill warn">Review</span>';
    if (risk === 'no_match_in_loaded_data') return '<span class="pill ok">No Match (Partial)</span>';
    return '<span class="pill">Chưa nạp DB</span>';
  }

  async function loadOverview() {
    const h = await apiGet('health');
    const st = h.stats || {};
    const cfg = h.config || {};
    document.querySelector('#sub-info').textContent =
      `Protocol: ${h.apiVersion} · Machine: ${cfg.machineLabel || '-'} · ` +
      `GatorHats: ${cfg.gatorhats?.paired ? 'PAIRED' : 'UNPAIRED'} · ` +
      `TikTokShop: ${cfg.tiktokshop?.paired ? 'PAIRED' : 'UNPAIRED'} · ` +
      `USPTO DB: ${h.trademark?.connected ? `${h.trademark.markCount.toLocaleString()} marks` : 'Chưa kết nối'}`;

    document.querySelector('#st-quotes').textContent = `${st.quotesVerified || 0} / ${st.quotesTotal || 0}`;
    document.querySelector('#st-opp').textContent = String(st.quotesMarketOpportunity || 0);
    document.querySelector('#st-tm').textContent = String(st.quotesTmConflict || 0);
    document.querySelector('#st-pins').textContent = `${st.observedPins || 0} (${st.pickedPins || 0} ⭐)`;
    document.querySelector('#st-tree').textContent = String(st.keywordTreeTotal || 0);
    document.querySelector('#st-deep').textContent = String(st.deepDiveQueued || 0);
  }

  async function loadQuotes() {
    const q = document.querySelector('#q-search').value.trim();
    const status = document.querySelector('#q-status').value;
    const tmRisk = document.querySelector('#q-tm').value;
    const minVolume = document.querySelector('#q-vol').value || '0';
    const qs = new URLSearchParams({ q, status, tmRisk, minVolume, pageSize: '100' });
    const data = await apiGet(`quotes?${qs}`);
    const tb = document.querySelector('#tb-quotes');
    if (!data.items?.length) {
      tb.innerHTML = '<tr><td colspan="8" style="color:#b88499">Chưa có dữ liệu Quote khớp bộ lọc.</td></tr>';
      return;
    }
    tb.innerHTML = data.items
      .map(
        (r) => `
      <tr>
        <td>${r.source_image_url ? `<img class="thumb" src="${esc(r.source_image_url)}" loading="lazy" />` : '-'}</td>
        <td><strong>${esc(r.quote)}</strong>${r.picked_keyword ? ' <span class="pill ok">Picked</span>' : ''}</td>
        <td><strong>${r.search_volume != null ? Number(r.search_volume).toLocaleString() : 'Chờ...'}</strong></td>
        <td>${esc(r.competition || '-')}</td>
        <td>${r.market_opportunity ? `<span class="pill ok">${r.market_score} ★</span>` : esc(r.market_score)}</td>
        <td>${tmBadge(r.tm_risk)}</td>
        <td>${r.source_pin_url ? `<a href="${esc(r.source_pin_url)}" target="_blank" rel="noopener">Mở Pin ↗</a>` : '-'}</td>
        <td style="font-size:11.5px;color:#c996ab">${esc((r.updated_at || '').slice(0, 19).replace('T', ' '))}</td>
      </tr>`
      )
      .join('');
  }

  async function loadKeywords() {
    const q = document.querySelector('#kw-search').value.trim();
    const sourceKind = document.querySelector('#kw-kind').value;
    const qs = new URLSearchParams({ q, sourceKind, pageSize: '100' });
    const data = await apiGet(`keywords?${qs}`);
    const tb = document.querySelector('#tb-keywords');
    if (!data.items?.length) {
      tb.innerHTML = '<tr><td colspan="6" style="color:#b88499">Chưa có từ khóa gợi ý nào. Hãy gõ tìm kiếm trên Pinterest hoặc chạy Auto Spy!</td></tr>';
      return;
    }
    tb.innerHTML = data.items
      .map(
        (r) => `
      <tr>
        <td><a href="https://www.pinterest.com/search/pins/?q=${encodeURIComponent(r.keyword)}" target="_blank" rel="noopener"><strong>${esc(r.keyword)}</strong> ↗</a></td>
        <td><span class="pill">${esc(r.source_kind)}</span></td>
        <td>${esc(r.parent_keyword || '-')}</td>
        <td>${tmBadge(r.tm_risk)}</td>
        <td>${r.synced_to_cam ? '<span class="pill ok">✓ Đã gửi CAM</span>' : '<span class="pill">Local</span>'}</td>
        <td style="font-size:11.5px;color:#c996ab">${esc((r.updated_at || '').slice(0, 19).replace('T', ' '))}</td>
      </tr>`
      )
      .join('');
  }

  async function loadPins() {
    const q = document.querySelector('#p-search').value.trim();
    const lane = document.querySelector('#p-lane').value;
    const picked = document.querySelector('#p-picked').checked ? '1' : '0';
    const qs = new URLSearchParams({ q, lane, picked, pageSize: '100' });
    const data = await apiGet(`pins?${qs}`);
    const tb = document.querySelector('#tb-pins');
    if (!data.items?.length) {
      tb.innerHTML = '<tr><td colspan="6" style="color:#b88499">Chưa có Pin quan sát nào khớp bộ lọc.</td></tr>';
      return;
    }
    tb.innerHTML = data.items
      .map(
        (r) => `
      <tr>
        <td>${r.image_url ? `<img class="thumb" src="${esc(r.image_url)}" loading="lazy" />` : '-'}</td>
        <td><span class="pill">${esc(r.lane)}</span> ${r.is_picked ? '⭐' : ''}</td>
        <td><a href="${esc(r.pin_key)}" target="_blank" rel="noopener">${esc(r.pin_id)} ↗</a></td>
        <td>
          ${r.source_query ? `<div style="color:#ff9ec2;font-size:11.5px">Query: ${esc(r.source_query)}</div>` : ''}
          <div style="color:#e8c7d5;font-size:12px">${esc((r.alt_text || '').slice(0, 110))}</div>
        </td>
        <td>${r.rendition_score >= 10000000 ? '<span class="pill ok">ORIGINALS</span>' : `${r.rendition_score}w`}</td>
        <td style="font-size:11.5px;color:#c996ab">${esc((r.updated_at || '').slice(0, 19).replace('T', ' '))}</td>
      </tr>`
      )
      .join('');
  }

  async function loadLogs() {
    const data = await apiGet('logs?limit=80');
    const tb = document.querySelector('#tb-logs');
    tb.innerHTML = (data.items || [])
      .map(
        (r) => `
      <tr>
        <td style="font-size:11.5px;color:#c996ab">${esc((r.at || '').slice(0, 19).replace('T', ' '))}</td>
        <td><span class="pill ${r.level === 'error' ? 'danger' : r.level === 'warning' ? 'warn' : 'ok'}">${esc(r.level)}</span></td>
        <td>${esc(r.lane)}</td>
        <td><code>${esc(r.action)}</code></td>
        <td>${esc(r.message)}</td>
      </tr>`
      )
      .join('');
  }

  async function refreshAll() {
    try {
      await Promise.all([loadOverview(), loadQuotes(), loadKeywords(), loadPins(), loadLogs()]);
    } catch (err) {
      document.querySelector('#sub-info').textContent = `Không kết nối được 127.0.0.1:4337: ${err.message}`;
    }
  }

  // Tab switching
  for (const btn of document.querySelectorAll('.tab-btn')) {
    btn.addEventListener('click', () => {
      for (const b of document.querySelectorAll('.tab-btn')) b.classList.remove('active');
      for (const p of document.querySelectorAll('.panel')) p.classList.remove('active');
      btn.classList.add('active');
      document.querySelector(`#tab-${btn.dataset.tab}`)?.classList.add('active');
    });
  }

  document.querySelector('#btn-refresh').addEventListener('click', () => void refreshAll());
  document.querySelector('#btn-filter-quotes').addEventListener('click', () => void loadQuotes());
  document.querySelector('#btn-filter-kw').addEventListener('click', () => void loadKeywords());
  document.querySelector('#btn-filter-pins').addEventListener('click', () => void loadPins());

  document.querySelector('#btn-import-legacy').addEventListener('click', async () => {
    const out = document.querySelector('#imp-result');
    out.textContent = 'Đang quét & import lịch sử từ scan_pinterest...';
    try {
      const sourceDir = document.querySelector('#imp-dir').value.trim();
      const res = await apiPost('import-legacy', { sourceDir });
      out.textContent = JSON.stringify(res, null, 2);
      void refreshAll();
    } catch (err) {
      out.textContent = `Lỗi: ${err.message}`;
    }
  });

  document.querySelector('#btn-tm-check').addEventListener('click', async () => {
    const kw = document.querySelector('#tm-input').value.trim();
    const out = document.querySelector('#tm-result');
    if (!kw) return;
    try {
      const res = await apiGet(`trademark-check?q=${encodeURIComponent(kw)}`);
      out.textContent = JSON.stringify(res, null, 2);
    } catch (err) {
      out.textContent = `Lỗi: ${err.message}`;
    }
  });

  void refreshAll();
})();
