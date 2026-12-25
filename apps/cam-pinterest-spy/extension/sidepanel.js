/* CAM Pinterest Spy Side Panel Controller (Unified Gemini Theme). */
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);

  const laneInputs = {
    review: $('ln-review'),
    keyword: $('ln-keyword'),
    cap_stack: $('ln-cap_stack'),
    tiktokshop: $('ln-tiktokshop')
  };

  let currentAuto = null;
  let configLoaded = false;
  let busy = false;

  function sendReq(type, data = {}) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage({ kind: 'CAM_PINTEREST_REQ', data: { type, ...data } }, (res) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message));
          return;
        }
        if (!res?.ok) reject(new Error(res?.error || 'Extension error'));
        else resolve(res);
      });
    });
  }

  function compact(n) {
    const num = Number(n || 0);
    if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(2)}M`;
    if (num >= 10_000) return `${(num / 1_000).toFixed(1)}k`;
    return String(num);
  }

  function render(auto, health) {
    currentAuto = auto;
    const online = health?.ok === true;
    const cfg = health?.config || {};
    const paired = Boolean(cfg.gatorhats?.paired || cfg.tiktokshop?.paired);
    const running = ['running', 'waiting_work'].includes(auto?.status);

    $('conn-dot').classList.toggle('ok', online && paired);
    $('conn-badge').textContent = !online
      ? '4337 Offline'
      : paired
        ? '127.0.0.1:4337 · CAM Paired'
        : 'Chưa Pair CAM';

    $('pill-auto').textContent = running ? 'Auto ON' : 'Auto OFF';
    $('pill-auto').setAttribute('aria-pressed', String(running));
    $('btn-run').disabled = busy || running || !online;
    $('btn-stop').disabled = busy || !running;

    $('hero-title').textContent = !online
      ? 'Mất kết nối 4337'
      : running
        ? auto?.activeLane
          ? `Đang chạy · ${auto.activeLane.toUpperCase()}`
          : 'Đợi job CAM'
        : auto?.status === 'paused_verification'
          ? 'Cần xác minh Pinterest'
          : 'Đã dừng tự động';
    $('hero-chip').textContent = running ? 'Chạy' : 'Dừng';
    $('status-line').textContent = auto?.lastMessage || 'Sẵn sàng';

    const ph = String(auto?.phase || '');
    const pIdx = !running
      ? -1
      : ['claimed', 'search', 'keyword_search'].includes(ph)
        ? 0
        : ['related_seed', 'deep_dive'].includes(ph)
          ? 1
          : 2;
    ['sp-search', 'sp-detail', 'sp-sync'].forEach((id, i) => {
      $(id).dataset.state = i === pIdx ? 'current' : i < pIdx ? 'done' : 'idle';
    });

    $('k-quotes').textContent = compact(health?.stats?.quotesTotal || 0);
    $('k-pins').textContent = compact(health?.stats?.historyPins || 0);
    $('k-tree').textContent = compact(health?.stats?.keywordTreeTotal || 0);

    if (!configLoaded && cfg.enabledLanes) {
      configLoaded = true;
      for (const [k, el] of Object.entries(laneInputs)) {
        if (el) el.checked = Boolean(cfg.enabledLanes[k]);
      }
      $('sel-scope').value = cfg.profileScope || 'all';
      $('sel-pace').value = cfg.pace || 'careful';
      $('chk-overlay').checked = cfg.pinOverlayEnabled !== false;
    }
  }

  async function refresh() {
    try {
      const res = await sendReq('getAutoSummary');
      render(res.auto, res.health);
    } catch (e) {
      $('status-line').textContent = String(e?.message || e);
    }
  }

  async function pushPatch(patch) {
    try {
      await sendReq('updateConfig', { patch });
      $('tool-msg').textContent = '✓ Đã lưu cấu hình';
    } catch (e) {
      $('tool-msg').textContent = `Lỗi: ${e.message}`;
    }
  }

  for (const el of Object.values(laneInputs)) {
    el.addEventListener('change', () => {
      const enabledLanes = Object.fromEntries(
        Object.entries(laneInputs).map(([k, inp]) => [k, inp.checked])
      );
      void pushPatch({ enabledLanes });
    });
  }
  $('sel-scope').onchange = () => void pushPatch({ profileScope: $('sel-scope').value });
  $('sel-pace').onchange = () => void pushPatch({ pace: $('sel-pace').value });
  $('chk-overlay').onchange = () => void pushPatch({ pinOverlayEnabled: $('chk-overlay').checked });

  async function startOrResume() {
    if (busy) return;
    busy = true;
    try {
      if (currentAuto?.status === 'paused_verification') {
        await sendReq('resumeVerified');
      } else {
        await sendReq('startAutoSpy', { profileScope: $('sel-scope').value });
      }
      await refresh();
    } finally {
      busy = false;
    }
  }

  async function stopRun() {
    if (busy) return;
    busy = true;
    try {
      await sendReq('requestSafePause');
      await refresh();
    } finally {
      busy = false;
    }
  }

  $('btn-run').onclick = startOrResume;
  $('btn-stop').onclick = stopRun;
  $('pill-auto').onclick = () =>
    ['running', 'waiting_work'].includes(currentAuto?.status) ? stopRun() : startOrResume();
  $('btn-refresh').onclick = refresh;
  $('btn-open-pin').onclick = () => chrome.tabs.create({ url: 'https://www.pinterest.com/' });
  $('btn-open-diag').onclick = () =>
    sendReq('openDiagnostics').catch(() => window.open('http://127.0.0.1:4337/', '_blank'));

  async function runTypo(browserMode) {
    $('btn-typo-seed').disabled = true;
    $('btn-typo-fresh').disabled = true;
    $('tool-msg').textContent = 'Đang chạy Typography 1-Shot…';
    try {
      const r = await sendReq('runTypographyOneShot', { browserMode });
      const c =
        Number(r.result?.seedCounts?.created || 0) + Number(r.result?.freshCounts?.created || 0);
      $('tool-msg').textContent = `Typography hoàn tất: +${c} mẫu mới`;
      void refresh();
    } catch (e) {
      $('tool-msg').textContent = `Lỗi: ${e.message}`;
    } finally {
      $('btn-typo-seed').disabled = false;
      $('btn-typo-fresh').disabled = false;
    }
  }

  $('btn-typo-seed').onclick = () => void runTypo(false);
  $('btn-typo-fresh').onclick = () => void runTypo(true);

  setInterval(() => {
    if (document.visibilityState === 'visible') void refresh();
  }, 2500);
  void refresh();
})();
