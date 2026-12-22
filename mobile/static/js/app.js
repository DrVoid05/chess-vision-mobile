// Точка входа мобильного приложения: связывает разделы, настройки и PWA.
import {
  $, ApiError, api, appState, saveSettings, QUALITY, QUALITY_HINTS,
  themesList, toast, openDialog, closeDialog, selectSegmented, esc, hooks,
  WAKE_RETRIES, WAKE_RETRY_DELAY_MS,
} from './core.js';
import { GameController } from './game.js';
import { AnalysisController } from './analysis.js';
import { EditorController } from './editor.js';
import { ScannerController } from './scanner.js';

const TABS = ['game', 'analysis', 'settings'];

const game = new GameController();
const analysis = new AnalysisController({
  onOpenScanner: () => scanner.open(),
  onOpenEditor: (fen) => editor.open(fen, (newFen) => analysis.applyEditorFen(newFen)),
});
const editor = new EditorController();
const scanner = new ScannerController({
  onUseFen: (fen, orientation) => {
    switchTab('analysis', { updateHash: false });
    analysis.loadFen(fen, { orientation, source: 'scan' });
  },
  onEditFen: (fen) => {
    switchTab('analysis', { updateHash: false });
    window.setTimeout(() => {
      editor.open(fen, (newFen) => analysis.applyEditorFen(newFen));
    }, 40);
  },
});

hooks.refreshEngine = () => { refreshStatus(false); };
hooks.openAnalysisFen = (fen, orientation = null) => {
  switchTab('analysis');
  analysis.loadFen(fen, { orientation, source: 'game' });
};

// ------------------------------------------------------------------ вкладки
let activeTab = 'game';

function switchTab(name, { updateHash = true } = {}) {
  const tab = TABS.includes(name) ? name : 'game';
  activeTab = tab;
  document.querySelectorAll('.nav-btn').forEach((btn) => {
    const active = btn.dataset.nav === tab;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-current', active ? 'page' : 'false');
  });
  document.querySelectorAll('.tab-panel').forEach((panel) => {
    panel.classList.toggle('active', panel.dataset.tab === tab);
  });
  if (updateHash) {
    try {
      history.replaceState(null, '', `#${tab}`);
    } catch { /* ignore */ }
  }
  window.scrollTo(0, 0);
  if (tab === 'analysis') analysis.onShown();
}

function initNavigation() {
  document.querySelectorAll('.nav-btn').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.nav));
  });
  document.querySelectorAll('dialog').forEach((dialog) => {
    dialog.addEventListener('click', (ev) => {
      if (ev.target === dialog) closeDialog(dialog);
    });
  });
  document.addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-close-dialog]');
    if (!btn) return;
    const dialog = btn.closest('dialog');
    if (dialog) closeDialog(dialog);
  });
}

// ------------------------------------------------------------------ статус движка
function renderEngineUI() {
  const pill = $('enginePill');
  const pillText = $('enginePillText');
  const dot = $('settingsEngineDot');
  const nameEl = $('settingsEngineName');
  const errEl = $('settingsEngineError');
  const checkBtn = $('btnCheckEngine');
  const eng = appState.engine || {};
  const checking = !!appState.engineChecking;

  if (checkBtn) {
    checkBtn.disabled = checking;
    checkBtn.classList.toggle('loading', checking);
  }
  if (checking) {
    pill.className = 'engine-pill loading';
    dot.className = 'status-dot loading';
    if (appState.serverWaking) {
      pillText.textContent = 'Сервер просыпается…';
      nameEl.textContent = 'Сервер просыпается…';
      errEl.textContent = 'Облачный сервер запускается после простоя — это может занять до минуты.';
    } else {
      pillText.textContent = 'Движок…';
      nameEl.textContent = 'Проверяю Stockfish…';
      errEl.textContent = '';
    }
    return;
  }
  if (eng.ready) {
    const name = eng.name || 'Stockfish';
    pill.className = 'engine-pill ready';
    pillText.textContent = name;
    dot.className = 'status-dot ready';
    nameEl.textContent = name;
    errEl.textContent = 'Готов к работе';
  } else {
    const network = !!appState.networkDown;
    pill.className = 'engine-pill error';
    pillText.textContent = network ? 'Сервер недоступен' : 'Нет движка';
    dot.className = 'status-dot error';
    nameEl.textContent = network ? 'Сервер недоступен' : 'Stockfish недоступен';
    errEl.textContent = eng.error || 'Проверьте установку движка Stockfish.';
  }
}

let statusPromise = null;

async function refreshStatus(explicit = false) {
  if (statusPromise) return statusPromise;
  appState.engineChecking = true;
  appState.serverWaking = false;
  renderEngineUI();
  statusPromise = (async () => {
    try {
      const data = await api('/api/status', {
        retries: WAKE_RETRIES,
        retryDelayMs: WAKE_RETRY_DELAY_MS,
        onRetry: () => {
          appState.serverWaking = true;
          renderEngineUI();
        },
      });
      appState.serverWaking = false;
      appState.networkDown = false;
      appState.engine = data.engine || { ready: false, name: null, error: 'Нет данных о движке' };
      appState.engineChecking = false;
      appState.statusLoaded = true;
      applyStatus(data);
      if (explicit) {
        if (appState.engine.ready) toast(`Stockfish готов: ${appState.engine.name || 'движок'}`, 2000);
        else toast(`Stockfish недоступен: ${appState.engine.error || 'неизвестная ошибка'}`, 3600);
      }
      return data;
    } catch (err) {
      appState.serverWaking = false;
      appState.engineChecking = false;
      appState.statusLoaded = true;
      appState.networkDown = !(err instanceof ApiError) || err.code === 'network' || err.status === 0;
      appState.engine = { ready: false, name: null, error: err?.message || 'Нет связи с сервером' };
      renderEngineUI();
      if (explicit) toast(appState.engine.error, 3600);
      return null;
    } finally {
      statusPromise = null;
      appState.serverWaking = false;
      renderEngineUI();
    }
  })();
  return statusPromise;
}

function applyStatus(data) {
  appState.defaults = data.defaults || {};
  appState.fairPlay = data.fair_play || '';
  appState.version = data.version || '';
  appState.themes = Array.isArray(data.themes) ? data.themes : [];
  appState.themeById = {};
  for (const t of appState.themes) appState.themeById[t.id] = t;
  if (appState.themes.length && !appState.themeById[appState.settings.pieceTheme]) {
    saveSettings({ pieceTheme: appState.themes[0].id });
  }
  populateThemeSelect();
  scanner.refreshThemes();
  if ($('settingsFairPlay')) $('settingsFairPlay').textContent = appState.fairPlay || '';
  if ($('settingsVersion')) {
    $('settingsVersion').textContent = `Chess Vision AI · мобильная версия ${appState.version || ''}`.trim();
  }
  refreshAllAppearances();
  updateQualityUI();
  updateSwatches();
}

// ------------------------------------------------------------------ настройки
function refreshAllAppearances() {
  game.refreshAppearance();
  analysis.refreshAppearance();
  editor.refreshAppearance();
  scanner.refreshAppearance();
}

function populateThemeSelect() {
  const select = $('pieceThemeSelect');
  if (!select) return;
  const list = themesList();
  select.innerHTML = list.map((t) => `<option value="${esc(t.id)}">${esc(t.label)}</option>`).join('');
  const chosen = list.some((t) => t.id === appState.settings.pieceTheme)
    ? appState.settings.pieceTheme
    : (list[0]?.id || '');
  select.value = chosen;
  if (chosen && chosen !== appState.settings.pieceTheme) saveSettings({ pieceTheme: chosen });
}

function updateQualityUI() {
  selectSegmented($('qualitySeg'), appState.settings.quality);
  const hint = $('qualityHint');
  if (hint) hint.textContent = QUALITY_HINTS[appState.settings.quality] || '';
}

function updateSwatches() {
  document.querySelectorAll('#boardSwatches .swatch').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.boardTheme === appState.settings.boardTheme);
  });
}

function initSettings() {
  populateThemeSelect();
  updateQualityUI();
  updateSwatches();

  $('qualitySeg').addEventListener('click', (ev) => {
    const btn = ev.target.closest('button[data-value]');
    if (!btn) return;
    const value = btn.dataset.value;
    if (!QUALITY[value] || appState.settings.quality === value) return;
    saveSettings({ quality: value });
    updateQualityUI();
    analysis.refreshAppearance();
    toast(`Качество анализа: ${QUALITY[value].label}`, 1800);
  });

  $('pieceThemeSelect').addEventListener('change', (ev) => {
    saveSettings({ pieceTheme: ev.target.value });
    refreshAllAppearances();
  });

  $('boardSwatches').addEventListener('click', (ev) => {
    const btn = ev.target.closest('.swatch');
    if (!btn) return;
    const theme = btn.dataset.boardTheme;
    if (!theme) return;
    saveSettings({ boardTheme: theme });
    updateSwatches();
    refreshAllAppearances();
  });

  $('btnCheckEngine').addEventListener('click', () => refreshStatus(true));
  $('enginePill').addEventListener('click', () => {
    switchTab('settings');
    refreshStatus(true);
  });

  if ($('settingsUrl')) {
    $('settingsUrl').textContent = `${window.location.origin}${window.location.pathname}`;
  }
}

// ------------------------------------------------------------------ PWA
let deferredInstallPrompt = null;

function isStandalone() {
  return (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches)
    || window.navigator.standalone === true;
}

function updateInstallUI() {
  const btn = $('btnInstall');
  const hint = $('installHint');
  if (!btn || !hint) return;
  if (isStandalone()) {
    btn.hidden = true;
    hint.textContent = 'Приложение открыто как установленное — оно работает как обычная программа на телефоне.';
    return;
  }
  if (deferredInstallPrompt) {
    btn.hidden = false;
    hint.textContent = 'Нажмите кнопку — браузер предложит установить Chess Vision AI на главный экран.';
    return;
  }
  btn.hidden = true;
  const ua = navigator.userAgent || '';
  const isIOS = /iPad|iPhone|iPod/.test(ua)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const secure = !!window.isSecureContext;
  if (!secure) {
    hint.textContent = 'По локальному адресу без HTTPS установка как PWA недоступна. Добавьте страницу на главный экран вручную: Chrome (Android) — меню ⋮ → «Добавить на главный экран»; Safari (iPhone) — «Поделиться» → «На экран „Домой“». Полноценная установка работает по HTTPS-адресу (например, из облака).';
  } else if (isIOS) {
    hint.textContent = 'В Safari нажмите «Поделиться» → «На экран „Домой“» — приложение появится на главном экране как обычное.';
  } else {
    hint.textContent = 'Откройте меню браузера (⋮) и выберите «Установить приложение» или «Добавить на главный экран». В Chrome на компьютере можно нажать значок установки в адресной строке.';
  }
}

function initPwa() {
  updateInstallUI();
  window.addEventListener('beforeinstallprompt', (ev) => {
    ev.preventDefault();
    deferredInstallPrompt = ev;
    updateInstallUI();
  });
  window.addEventListener('appinstalled', () => {
    deferredInstallPrompt = null;
    updateInstallUI();
    toast('Приложение установлено на устройство', 2600);
  });
  if (window.matchMedia) {
    const mq = window.matchMedia('(display-mode: standalone)');
    if (typeof mq.addEventListener === 'function') mq.addEventListener('change', updateInstallUI);
  }
  const btn = $('btnInstall');
  if (btn) {
    btn.addEventListener('click', async () => {
      if (!deferredInstallPrompt) return;
      const promptEvent = deferredInstallPrompt;
      deferredInstallPrompt = null;
      try {
        promptEvent.prompt();
        await promptEvent.userChoice;
      } catch { /* пользователь отменил или браузер не поддержал */ }
      updateInstallUI();
    });
  }
  if ('serviceWorker' in navigator && window.isSecureContext) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js').catch((err) => {
        console.warn('Service worker не зарегистрирован:', err);
      });
    });
  }
}

// ------------------------------------------------------------------ запуск
function initApp() {
  initNavigation();
  initSettings();
  game.init();
  editor.init();
  scanner.init();
  analysis.init();
  initPwa();
  refreshStatus(false);

  const hashTab = window.location.hash.replace('#', '');
  const initialTab = TABS.includes(hashTab) ? hashTab : 'game';
  switchTab(initialTab, { updateHash: false });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initApp);
} else {
  initApp();
}
