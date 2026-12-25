/* CAM_PINTEREST_RIGHT_DOCK_R1
 * Exact visual & interaction parity with CAM Gemini ImageGen Extension Right Dock (dock-r1):
 * - Fixed right edge clamp(152px, 12vw, 188px) teal-slate panel (#12374a -> #17556a)
 * - Fold button (›) collapsing to 32px vertical "CAM" tab with live status dot
 * - AUTO ON/OFF · V66 mode header + ▶ CHẠY / ■ DỪNG primary toggle
 * - 3-step phase track (Tìm | Tách Pin | Lưu CAM)
 * - 2-column CAM metrics grid + collapsible "▾ Hàng đợi" multi-lane drawer & quick tools
 */
(() => {
  'use strict';
  if (window.top !== window || !location.hostname.endsWith('pinterest.com')) return;

  const REV = 'pin-dock-r1';
  const STORAGE_KEY = 'camPinterestDockCollapsedV1';
  const ID = 'cam-pinterest-right-dock';

  const old = document.getElementById(ID);
  if (window.__camPinterestDockRevision === REV && old?.isConnected) return;
  try {
    window.__camPinterestDockCleanup?.();
  } catch {}
  old?.remove();

  let collapsed = false;
  try {
    collapsed = sessionStorage.getItem(STORAGE_KEY) === '1';
  } catch {}

  let latest = null;
  let latestHealth = null;
  let lastGood = null;
  let lastGoodAt = 0;
  let busy = false;
  let polling = false;
  let dead = false;
  let timer = null;
  let port = null;
  let requestSeq = 0;

  const host = document.createElement('div');
  host.id = ID;
  host.style.cssText =
    'all:initial!important;position:fixed!important;top:23vh!important;right:0!important;' +
    'width:clamp(152px,12vw,188px)!important;max-width:calc(100vw - 8px)!important;' +
    'min-width:0!important;height:auto!important;display:block!important;' +
    'z-index:2147483646!important;pointer-events:none!important';

  // Open shadow root allows UIAutomation accessibility verification while keeping full CSS isolation
  const shadow = host.attachShadow({ mode: 'open' });
  shadow.innerHTML =
    '<style>' +
    ':host{font-family:"Segoe UI",system-ui,sans-serif}*{box-sizing:border-box}[hidden]{display:none!important}' +
    'button{font:inherit;cursor:pointer}button:focus-visible{outline:2px solid #8bdaf0;outline-offset:2px}' +
    '#panel{pointer-events:auto;background:linear-gradient(150deg,#12374a,#17556a);color:#f6fcff;border:1px solid #477d8e;border-right:0;border-radius:11px 0 0 11px;padding:8px 7px;box-shadow:0 7px 22px #102f4750;width:100%;min-width:0;font-size:11px;line-height:1.35}' +
    '#head{display:flex;align-items:center;gap:4px;justify-content:space-between}' +
    '#title{font-weight:800;font-size:11px;letter-spacing:.035em;white-space:nowrap}' +
    '#fold{border:0;background:#ffffff16;color:#dff5fa;border-radius:4px;min-width:21px;height:22px;padding:0 4px;font-size:14px;line-height:1}' +
    '#fold:hover{background:#ffffff28}' +
    '#mode{font-size:9px;font-weight:800;letter-spacing:.035em;color:#a0ead3;margin:3px 0 6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}' +
    '#mode[data-tone=warn]{color:#ffdb9c}#mode[data-tone=off]{color:#d2dce5}' +
    '#toggle{width:100%;border:0;border-radius:6px;min-height:32px;background:#e7f6fa;color:#164b60;font-weight:800;font-size:11px;padding:5px;white-space:nowrap;box-shadow:inset 0 -2px 0 #a8d0db}' +
    '#toggle:hover:not(:disabled){background:#fff}#toggle:disabled{opacity:.62;cursor:default}' +
    '#job{min-width:0;margin-top:7px;display:flex;gap:5px;align-items:flex-start;color:#dbedf3;font-size:10px}' +
    '#dot{width:6px;height:6px;margin-top:4px;flex:none;border-radius:50%;background:#a5b6c5}' +
    '#dot[data-tone=on]{background:#47d8a4}#dot[data-tone=warn]{background:#f2bd65}' +
    '#detail{min-width:0;flex:1;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}' +
    '#phase{display:grid;grid-template-columns:repeat(3,1fr);gap:3px;margin:6px 0}' +
    '#phase span{font-size:9px;text-align:center;border-radius:3px;background:#ffffff12;color:#b8d0da;padding:2px 0;white-space:nowrap}' +
    '#phase span[data-state=done]{color:#a9eed5;background:#26765c}' +
    '#phase span[data-state=current]{color:#eafaff;background:#347d94}' +
    '#metrics{border-top:1px solid #ffffff24;margin-top:6px;padding-top:5px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:3px;text-align:center}' +
    '#metrics b{display:block;font-size:15px;font-weight:780;font-variant-numeric:tabular-nums;line-height:1.2;color:#e0fff5}' +
    '#metrics small{font-size:9px;color:#bad4df}' +
    '#missing{grid-column:1/-1;font-size:9px;color:#c1d9e1;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}' +
    '#more{display:block;width:100%;margin-top:5px;border:0;padding:3px 0;background:transparent;color:#bddbe6;font-size:9.5px;text-align:center}' +
    '#more:hover{color:#fff}' +
    '#lanes{margin-top:3px;border-top:1px solid #ffffff20;padding-top:4px}' +
    '.lane-hdr,.lane-row{display:grid;grid-template-columns:minmax(0,1fr) 28px 34px;align-items:center;gap:2px;font-size:9px;min-height:19px}' +
    '.lane-hdr{color:#9ec5d3;font-weight:700}' +
    '.lane-row span:not(:first-child),.lane-hdr span:not(:first-child){text-align:center;font-variant-numeric:tabular-nums}' +
    '.ln-pill{border:0;border-radius:3px;padding:1px 3px;font-size:8.5px;font-weight:800;background:#ffffff18;color:#c7dfe8}' +
    '.ln-pill[data-on=true]{background:#24745a;color:#bff7e1}' +
    '.dock-tools{display:grid;grid-template-columns:1fr 1fr;gap:3px;margin-top:5px;padding-top:4px;border-top:1px solid #ffffff18}' +
    '.tool-btn{border:1px solid #ffffff26;border-radius:5px;background:#ffffff10;color:#eaf8fc;font-size:9px;font-weight:700;padding:4px 2px;white-space:nowrap}' +
    '.tool-btn:hover:not(:disabled){background:#ffffff22}' +
    '.tool-btn.full{grid-column:1/-1}' +
    '#tab{pointer-events:auto;width:32px;border:1px solid #477d8e;border-right:0;border-radius:8px 0 0 8px;background:#16465b;color:#fff;padding:7px 0;min-height:78px;box-shadow:0 5px 14px #15344440;display:flex;flex-direction:column;align-items:center;gap:7px;margin-left:auto}' +
    '#tab:hover{background:#1c5670}' +
    '#tabName{writing-mode:vertical-rl;transform:rotate(180deg);font-size:10px;font-weight:800;letter-spacing:.07em}' +
    '#tabDot{width:6px;height:6px;border-radius:50%;background:#a5b6c5}' +
    '#tabDot[data-tone=on]{background:#47d8a4}#tabDot[data-tone=warn]{background:#f2bd65}' +
    '</style>' +
    '<section id="panel" aria-label="CAM Pinterest Right Dock">' +
    '  <div id="head">' +
    '    <span id="title">CAM PINTEREST</span>' +
    '    <button id="fold" type="button" title="Thu gọn" aria-label="Thu gọn">›</button>' +
    '  </div>' +
    '  <div id="mode" role="status" data-tone="off">ĐANG KẾT NỐI</div>' +
    '  <button id="toggle" type="button" disabled>CHỜ KẾT NỐI</button>' +
    '  <div id="job"><i id="dot"></i><span id="detail">Đang đọc trạng thái CAM…</span></div>' +
    '  <div id="phase">' +
    '    <span id="pSearch">Tìm</span>' +
    '    <span id="pDetail">Tách Pin</span>' +
    '    <span id="pSync">Lưu CAM</span>' +
    '  </div>' +
    '  <div id="metrics">' +
    '    <div><b id="mQuotes">—</b><small>Quotes CAM</small></div>' +
    '    <div><b id="mPins">—</b><small>Pins gửi</small></div>' +
    '    <span id="missing">Đang tải lịch sử…</span>' +
    '  </div>' +
    '  <button id="more" type="button" aria-expanded="false">▾ Hàng đợi</button>' +
    '  <div id="lanes" hidden>' +
    '    <div class="lane-hdr"><span>Luồng</span><span>Bật</span><span>TT</span></div>' +
    '    <div id="laneRows"></div>' +
    '    <div class="dock-tools">' +
    '      <button id="btnSpyPage" class="tool-btn" type="button" title="Quét gợi ý từ khóa trên trang này">🔍 Spy trang</button>' +
    '      <button id="btnTypo" class="tool-btn" type="button" title="Chạy Typography 1-Shot">⚡ Typo 1-Shot</button>' +
    '      <button id="btnDiag" class="tool-btn full" type="button" title="Mở kho dữ liệu & Xuất CSV">📊 Kho dữ liệu &amp; CSV</button>' +
    '    </div>' +
    '  </div>' +
    '</section>' +
    '<button id="tab" type="button" aria-label="Mở CAM Pinterest" title="Mở CAM Pinterest" hidden>' +
    '  <span id="tabDot"></span><span id="tabName">CAM</span>' +
    '</button>';

  const $ = (id) => shadow.getElementById(id);
  const text = (id, v) => {
    const node = $(id);
    if (node) node.textContent = String(v ?? '—');
  };

  function show(folded) {
    collapsed = Boolean(folded);
    $('panel').hidden = collapsed;
    $('tab').hidden = !collapsed;
    host.style.setProperty('width', collapsed ? '32px' : 'clamp(152px,12vw,188px)', 'important');
    try {
      sessionStorage.setItem(STORAGE_KEY, collapsed ? '1' : '0');
    } catch {}
  }

  const LANE_LABELS = [
    ['review', 'Review'],
    ['keyword', 'Keyword'],
    ['cap_stack', 'CapStack'],
    ['tiktokshop', 'TikTok']
  ];

  function sendReq(type, data = {}) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage({ kind: 'CAM_PINTEREST_REQ', data: { type, ...data } }, (res) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message));
          return;
        }
        if (!res?.ok) reject(new Error(res?.error || 'dock_request_failed'));
        else resolve(res);
      });
    });
  }

  function formatCompact(n) {
    const num = Number(n || 0);
    if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(2)}M`;
    if (num >= 10_000) return `${(num / 1_000).toFixed(1)}k`;
    return num.toLocaleString('en-US');
  }

  function computePhaseIndex(auto) {
    if (!auto || !['running'].includes(auto.status)) return -1;
    const ph = String(auto.phase || '');
    if (['claimed', 'search', 'keyword_search'].includes(ph)) return 0;
    if (['related_seed', 'deep_dive', 'detail'].includes(ph)) return 1;
    return 2;
  }

  function renderLanes(auto, health) {
    const cfg = health?.config || {};
    const enabled = cfg.enabledLanes || {};
    const container = $('laneRows');
    container.replaceChildren();

    for (const [key, label] of LANE_LABELS) {
      const row = document.createElement('div');
      row.className = 'lane-row';

      const nameSpan = document.createElement('span');
      nameSpan.textContent = label;

      const isOn = enabled[key] !== false;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ln-pill';
      btn.dataset.on = String(isOn);
      btn.textContent = isOn ? 'ON' : 'OFF';
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await sendReq('updateConfig', {
            patch: { enabledLanes: { ...enabled, [key]: !isOn } }
          });
          await pollStatus();
        } finally {
          btn.disabled = false;
        }
      };

      const stSpan = document.createElement('span');
      const isPaired =
        key === 'tiktokshop' ? Boolean(cfg.tiktokshop?.paired) : Boolean(cfg.gatorhats?.paired);
      stSpan.textContent = !isPaired
        ? '—'
        : auto?.activeLane === key
          ? 'Chạy'
          : isOn
            ? 'Chờ'
            : 'Tắt';

      row.append(nameSpan, btn, stSpan);
      container.append(row);
    }
  }

  function render(auto, health) {
    latest = auto;
    if (health) latestHealth = health;
    const h = latestHealth;
    const serverOnline = h?.ok === true;
    const pairedAny = Boolean(h?.config?.gatorhats?.paired || h?.config?.tiktokshop?.paired);
    const isRunning = ['running', 'waiting_work'].includes(auto?.status);
    const isGate = auto?.status === 'paused_verification';
    const isDbDown = !serverOnline || auto?.status === 'paused_database';

    const tone = isDbDown || isGate || !pairedAny ? 'warn' : isRunning ? 'on' : 'off';
    $('mode').dataset.tone = tone;
    $('dot').dataset.tone = tone;
    $('tabDot').dataset.tone = tone;

    if (isDbDown) {
      text('mode', 'CORE 4337 OFFLINE');
      text('toggle', 'CHỜ KẾT NỐI');
      $('toggle').disabled = true;
      text('detail', 'Chạy START_PINTEREST_SPY.cmd');
    } else if (!pairedAny) {
      text('mode', 'CHƯA PAIR CAM');
      text('toggle', 'CHỜ PAIRING');
      $('toggle').disabled = true;
      text('detail', 'Mở Kho dữ liệu để nạp scout.local.env');
    } else if (isGate) {
      text('mode', 'TẠM DỪNG · XÁC MINH');
      text('toggle', '▶ TIẾP TỤC');
      $('toggle').disabled = busy;
      text('detail', auto?.lastMessage || 'Xác minh Pinterest rồi bấm Tiếp tục');
    } else if (isRunning) {
      const laneTag = auto?.activeLane ? auto.activeLane.toUpperCase() : 'V66';
      text('mode', auto?.safePauseRequested ? 'AUTO · ĐANG DỪNG' : `AUTO ON · ${laneTag}`);
      text('toggle', auto?.safePauseRequested ? '⏳ ĐANG DỪNG' : '■ DỪNG');
      $('toggle').disabled = busy || Boolean(auto?.safePauseRequested);
      text('detail', auto?.lastMessage || 'Đợi job CAM');
    } else {
      text('mode', 'AUTO OFF · V66');
      text('toggle', '▶ CHẠY');
      $('toggle').disabled = busy;
      text('detail', auto?.lastMessage || 'Đã dừng tự động');
    }

    const phaseIdx = computePhaseIndex(auto);
    ['pSearch', 'pDetail', 'pSync'].forEach((id, idx) => {
      $(id).dataset.state = idx === phaseIdx ? 'current' : idx < phaseIdx ? 'done' : 'idle';
    });

    const totalQuotes =
      (Number(h?.stats?.quotesTotal || 0) + Number(auto?.stats?.quotesSaved || 0)) ||
      Number(h?.stats?.quotesTotal || 0);
    const sessionPins = Number(auto?.stats?.pinsSubmitted || 0) + Number(h?.stats?.observedPins || 0);
    text('mQuotes', serverOnline ? formatCompact(h?.stats?.quotesTotal || totalQuotes) : '—');
    text('mPins', serverOnline ? formatCompact(sessionPins) : '—');
    text(
      'missing',
      serverOnline
        ? `${formatCompact(h?.stats?.historyPins || 0)} lịch sử · ${h?.stats?.deepDiveQueued || 0} Deep-Dive`
        : 'Đang kết nối lại…'
    );

    if (serverOnline) {
      renderLanes(auto, h);
    }
  }

  async function pollStatus() {
    if (dead || polling || busy) return;
    polling = true;
    const seq = ++requestSeq;
    try {
      const res = await sendReq('getAutoSummary');
      if (!dead && seq === requestSeq && !busy) {
        lastGood = res;
        lastGoodAt = Date.now();
        render(res.auto, res.health);
      }
    } catch (err) {
      if (/context invalidated/i.test(String(err))) {
        stop();
        return;
      }
      if (!dead && seq === requestSeq && !busy) {
        if (lastGood && Date.now() - lastGoodAt <= 45000) {
          render(lastGood.auto, lastGood.health);
        } else {
          render({ status: 'paused_database' }, { ok: false });
        }
      }
    } finally {
      polling = false;
    }
  }

  function connectPort() {
    if (dead) return;
    try {
      port = chrome.runtime.connect({ name: 'CAM_PINTEREST_SPY_STATUS_V1' });
      port.onMessage.addListener((msg) => {
        if (msg?.ok && msg.auto) render(msg.auto, latestHealth);
      });
      port.onDisconnect.addListener(() => {
        port = null;
        if (!dead) setTimeout(connectPort, 2500);
      });
    } catch {
      if (!dead) setTimeout(connectPort, 3000);
    }
  }

  $('fold').onclick = () => show(true);
  $('tab').onclick = () => show(false);

  $('toggle').onclick = async (e) => {
    if (!e.isTrusted || dead || busy || !latest) return;
    busy = true;
    ++requestSeq;
    $('toggle').disabled = true;
    try {
      if (['running', 'waiting_work'].includes(latest.status)) {
        const r = await sendReq('requestSafePause');
        render(r.auto, latestHealth);
      } else if (latest.status === 'paused_verification') {
        const r = await sendReq('resumeVerified');
        render(r.auto, latestHealth);
      } else {
        const r = await sendReq('startAutoSpy');
        render(r.auto, latestHealth);
      }
    } catch (err) {
      text('detail', String(err?.message || err).slice(0, 100));
    } finally {
      busy = false;
      void pollStatus();
    }
  };

  $('more').onclick = () => {
    const expanded = $('lanes').hidden;
    $('lanes').hidden = !expanded;
    $('more').setAttribute('aria-expanded', String(expanded));
    text('more', expanded ? '▴ Hàng đợi' : '▾ Hàng đợi');
  };

  $('btnSpyPage').onclick = async () => {
    $('btnSpyPage').disabled = true;
    try {
      const r = await sendReq('spyCurrentPage');
      text('detail', `Spy: ${r.pinCount} Pin · +${r.savedKeywords} keyword`);
      void pollStatus();
    } catch (err) {
      text('detail', String(err?.message || err).slice(0, 90));
    } finally {
      $('btnSpyPage').disabled = false;
    }
  };

  $('btnTypo').onclick = async () => {
    $('btnTypo').disabled = true;
    text('detail', 'Đang chạy Typography 1-Shot…');
    try {
      const r = await sendReq('runTypographyOneShot', { browserMode: true });
      const c =
        Number(r.result?.seedCounts?.created || 0) + Number(r.result?.freshCounts?.created || 0);
      text('detail', `Typography xong: +${c} mẫu mới`);
      void pollStatus();
    } catch (err) {
      text('detail', String(err?.message || err).slice(0, 90));
    } finally {
      $('btnTypo').disabled = false;
    }
  };

  $('btnDiag').onclick = () => {
    sendReq('openDiagnostics').catch(() => {
      window.open('http://127.0.0.1:4337/', '_blank', 'noopener');
    });
  };

  function onMessage(m, _sender, reply) {
    if (
      m?.kind === 'CAM_TOGGLE_RIGHT_DOCK' ||
      m?.type === 'CAM_PINTEREST_DOCK_TOGGLE' ||
      m?.type === 'CAM_PINTEREST_DOCK_OPEN'
    ) {
      show(m?.type === 'CAM_PINTEREST_DOCK_OPEN' ? false : !collapsed);
      reply?.({ ok: true, revision: REV });
      return false;
    }
    return false;
  }

  function stop() {
    if (dead) return;
    dead = true;
    clearInterval(timer);
    try {
      port?.disconnect();
    } catch {}
    try {
      chrome.runtime.onMessage.removeListener(onMessage);
    } catch {}
  }

  function cleanup() {
    stop();
    host.remove();
  }

  chrome.runtime.onMessage.addListener(onMessage);
  document.documentElement.append(host);
  window.__camPinterestDockRevision = REV;
  window.__camPinterestDockCleanup = cleanup;

  show(collapsed);
  connectPort();
  void pollStatus();
  timer = setInterval(pollStatus, 8000);
})();
