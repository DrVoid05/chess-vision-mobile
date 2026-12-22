// Ядро мобильного клиента: настройки, API, доска, оценка ходов, вспомогательные функции.

export const START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';

// Колбэки, которые устанавливает app.js (чтобы контроллеры не зависели друг от друга).
export const hooks = {
  refreshEngine: null,
  switchTab: null,
  openAnalysisFen: null,
};

export const QUALITY = {
  fast: { label: 'Быстро', depth: 10, movetime_ms: 450 },
  balanced: { label: 'Баланс', depth: 14, movetime_ms: 800 },
  deep: { label: 'Глубоко', depth: 18, movetime_ms: 1300 },
};

export const QUALITY_HINTS = {
  fast: 'Быстро: глубина 10, ~0.45 с на позицию. Подходит для слабого телефона или когда важна скорость.',
  balanced: 'Баланс: глубина 14, ~0.8 с на позицию. Оптимально для игры и разбора.',
  deep: 'Глубоко: глубина 18, ~1.3 с на позицию. Точнее, но оценка хода идёт дольше.',
};

export const BOARD_THEMES = ['green', 'brown', 'blue', 'slate'];

const DEFAULT_SETTINGS = {
  quality: 'balanced',
  pieceTheme: 'chesscom:neo',
  boardTheme: 'green',
  skill: 10,
  playerColor: 'w',
  autoAnalyze: true,
};

const FALLBACK_THEMES = [
  { id: 'chesscom:neo', label: 'Chess.com · Neo', piece_path: '/pieces/chesscom/neo' },
  { id: 'lichess:cburnett', label: 'Lichess · Cburnett', piece_path: '/pieces/lichess/cburnett' },
];

function storageGet(key, fallback = null) {
  try {
    const raw = localStorage.getItem(key);
    return raw === null ? fallback : JSON.parse(raw);
  } catch {
    return fallback;
  }
}

function storageSet(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* приватный режим / переполнение — просто работаем без сохранения */
  }
}

function storageRemove(key) {
  try {
    localStorage.removeItem(key);
  } catch {
    /* ignore */
  }
}

function loadSettings() {
  const raw = storageGet('cv_settings_v1', {});
  const s = { ...DEFAULT_SETTINGS, ...(raw && typeof raw === 'object' ? raw : {}) };
  if (!QUALITY[s.quality]) s.quality = DEFAULT_SETTINGS.quality;
  if (!BOARD_THEMES.includes(s.boardTheme)) s.boardTheme = DEFAULT_SETTINGS.boardTheme;
  if (!['w', 'b'].includes(s.playerColor)) s.playerColor = 'w';
  s.skill = Math.max(0, Math.min(20, Number.isFinite(+s.skill) ? Math.round(+s.skill) : 10));
  s.autoAnalyze = s.autoAnalyze !== false;
  if (typeof s.pieceTheme !== 'string') s.pieceTheme = DEFAULT_SETTINGS.pieceTheme;
  return s;
}

export const appState = {
  themes: [],
  themeById: {},
  engine: { ready: false, name: null, error: null },
  statusLoaded: false,
  serverWaking: false,
  defaults: {},
  settings: loadSettings(),
};

export function saveSettings(patch = {}) {
  Object.assign(appState.settings, patch);
  storageSet('cv_settings_v1', appState.settings);
}

export function themesList() {
  return appState.themes.length ? appState.themes : FALLBACK_THEMES;
}

function themeFor(themeId) {
  return appState.themeById[themeId] || themesList().find((t) => t.id === themeId) || themesList()[0];
}

export function pieceUrl(char, themeId = null) {
  const theme = themeFor(themeId || appState.settings.pieceTheme);
  const code = (char === char.toUpperCase() ? 'w' : 'b') + char.toUpperCase();
  return `${theme.piece_path}/${code}.png`;
}

export function qualityParams() {
  const q = QUALITY[appState.settings.quality] || QUALITY.balanced;
  return { depth: q.depth, movetime_ms: q.movetime_ms, multipv: 3 };
}

export { storageGet, storageSet, storageRemove };

// ------------------------------------------------------------------ API
export class ApiError extends Error {
  constructor(message, status = 0, code = 'http') {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

export function notifyApiError(err) {
  if (err instanceof ApiError && (err.code === 'engine_unavailable' || err.code === 'network')) {
    hooks.refreshEngine?.();
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

const GATEWAY_STATUSES = new Set([502, 503, 504]);

// Облачный хостинг (Render) засыпает при простое и отвечает ошибкой шлюза, пока
// контейнер поднимается. На HTTPS-адресе ждём дольше; локальный сервер должен
// отвечать сразу, поэтому там повторов мало.
const IS_HOSTED_HTTPS = typeof location !== 'undefined'
  && location.protocol === 'https:'
  && !['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);

export const WAKE_RETRIES = IS_HOSTED_HTTPS ? 14 : 2;
export const WAKE_RETRY_DELAY_MS = IS_HOSTED_HTTPS ? 4000 : 1500;

export async function api(path, {
  method = 'GET',
  body = undefined,
  formData = undefined,
  signal = undefined,
  retries = 0,
  retryDelayMs = 4000,
  onRetry = null,
} = {}) {
  const options = { method, headers: {} };
  if (formData) {
    options.body = formData;
  } else if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  if (signal) options.signal = signal;

  const notifyRetry = (attempt) => {
    if (typeof onRetry !== 'function') return;
    try {
      onRetry(attempt, retries);
    } catch {
      /* колбэк прогресса не должен ломать запрос */
    }
  };

  let data = null;
  for (let attempt = 0; ; attempt += 1) {
    let response;
    let failedNetwork = false;
    try {
      response = await fetch(path, options);
    } catch (err) {
      if (err && err.name === 'AbortError') throw err;
      failedNetwork = true;
    }
    if (failedNetwork) {
      if (attempt < retries) {
        notifyRetry(attempt + 1);
        await sleep(retryDelayMs);
        continue;
      }
      throw new ApiError(
        'Нет связи с сервером. Проверьте интернет (или Wi‑Fi, если сервер на компьютере) и повторите.',
        0,
        'network',
      );
    }
    data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    // Облачный хостинг может ответить 502/503/504, пока сервер просыпается.
    if (!response.ok && data === null && GATEWAY_STATUSES.has(response.status) && attempt < retries) {
      notifyRetry(attempt + 1);
      await sleep(retryDelayMs);
      continue;
    }
    if (!response.ok) {
      throw new ApiError(data?.error || `Ошибка сервера (${response.status})`, response.status, data?.code || 'http');
    }
    return data;
  }
}

// ------------------------------------------------------------------ DOM и форматирование
export function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

export function $(id) {
  return document.getElementById(id);
}

let toastTimer = null;
export function toast(message, duration = 2800) {
  const el = $('toast');
  if (!el) return;
  el.textContent = message;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), duration);
}

export async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fallback ниже */
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

export function levelInfo(level) {
  const n = Math.max(0, Math.min(20, Math.round(Number(level) || 0)));
  if (n <= 3) return { name: 'Новичок', desc: 'Часто ошибается, отлично для первых партий.' };
  if (n <= 7) return { name: 'Любитель', desc: 'Знает основы, но даёт шансы на победу.' };
  if (n <= 11) return { name: 'Средний', desc: 'Уверенно играет и наказывает за грубые ошибки.' };
  if (n <= 15) return { name: 'Сильный', desc: 'Плотная игра, тактические удары.' };
  if (n <= 18) return { name: 'Эксперт', desc: 'Очень сильный соперник.' };
  return { name: 'Максимум', desc: 'Полная сила Stockfish — почти непобедим.' };
}

export function evalClass(evalText) {
  const t = String(evalText || '').trim();
  if (!t || t === '0.00' || t === '½–½' || t === '—') return 'neutral';
  if (t.startsWith('−') || t.startsWith('-')) return 'neg';
  if (t.startsWith('+')) return 'pos';
  if (t.startsWith('M') || t.startsWith('#')) return 'pos';
  if (t.includes('M')) return 'neg';
  return 'neutral';
}

export function renderEval({ textEl, fillEl, depthEl }, { text = '0.00', winWhite = 50, depth = 0 } = {}) {
  if (textEl) textEl.textContent = text || '0.00';
  if (fillEl) fillEl.style.width = `${Math.max(0, Math.min(100, Number(winWhite ?? 50)))}%`;
  if (depthEl) depthEl.textContent = depth ? `d${depth}` : '';
}

// ------------------------------------------------------------------ FEN и координаты
export function parseFen(fen) {
  const parts = String(fen || START_FEN).trim().split(/\s+/);
  const rows = parts[0].split('/');
  const board = new Array(64).fill(null);
  for (let r = 0; r < 8 && r < rows.length; r += 1) {
    let file = 0;
    for (const ch of rows[r]) {
      if (ch >= '1' && ch <= '8') {
        file += Number(ch);
      } else {
        if (file < 8) board[(7 - r) * 8 + file] = ch;
        file += 1;
      }
    }
  }
  return {
    board,
    turn: parts[1] === 'b' ? 'b' : 'w',
    castling: parts[2] || '-',
    ep: parts[3] || '-',
    halfmove: Number(parts[4] || 0),
    fullmove: Math.max(1, Number(parts[5] || 1)),
    placement: parts[0],
  };
}

export function boardToPlacement(board) {
  const rows = [];
  for (let r = 7; r >= 0; r -= 1) {
    let row = '';
    let empty = 0;
    for (let f = 0; f < 8; f += 1) {
      const piece = board[r * 8 + f];
      if (!piece) {
        empty += 1;
      } else {
        if (empty) {
          row += String(empty);
          empty = 0;
        }
        row += piece;
      }
    }
    if (empty) row += String(empty);
    rows.push(row);
  }
  return rows.join('/');
}

export function inferCastling(board) {
  let rights = '';
  if (board[4] === 'K') {
    if (board[7] === 'R') rights += 'K';
    if (board[0] === 'R') rights += 'Q';
  }
  if (board[60] === 'k') {
    if (board[63] === 'r') rights += 'k';
    if (board[56] === 'r') rights += 'q';
  }
  return rights || '-';
}

export function buildFenFromBoard(board, turn = 'w') {
  return `${boardToPlacement(board)} ${turn === 'b' ? 'b' : 'w'} ${inferCastling(board)} - 0 1`;
}

export function sqFromName(name) {
  const file = 'abcdefgh'.indexOf(name[0]);
  const rank = Number(name[1]) - 1;
  if (file < 0 || rank < 0 || rank > 7) return -1;
  return rank * 8 + file;
}

export function sqName(sq) {
  return 'abcdefgh'[sq % 8] + String(Math.floor(sq / 8) + 1);
}

export function uciToMove(uci) {
  if (!uci || uci.length < 4) return null;
  const from = sqFromName(uci.slice(0, 2));
  const to = sqFromName(uci.slice(2, 4));
  if (from < 0 || to < 0) return null;
  return { from, to, promotion: uci[4] || null, uci };
}

export function coordsForSquare(sq, orientation) {
  const file = sq % 8;
  const rank = Math.floor(sq / 8);
  if (orientation === 'black') return { row: rank, col: 7 - file };
  return { row: 7 - rank, col: file };
}

const PIECE_NAMES_RU = {
  K: 'белый король', Q: 'белый ферзь', R: 'белая ладья', B: 'белый слон', N: 'белый конь', P: 'белая пешка',
  k: 'чёрный король', q: 'чёрный ферзь', r: 'чёрная ладья', b: 'чёрный слон', n: 'чёрный конь', p: 'чёрная пешка',
};

export function squareLabel(sq, piece) {
  const name = sqName(sq);
  if (!piece) return `${name}, пусто`;
  return `${name}, ${PIECE_NAMES_RU[piece] || 'фигура'}`;
}

export function handleMoveTap(ctx, sq) {
  const { board, turn, legal, selected } = ctx;
  const piece = board[sq];
  const isOwn = piece && ((piece === piece.toUpperCase()) === (turn === 'w'));
  if (selected !== null && selected !== undefined) {
    const candidates = legal.filter((m) => m.from === selected && m.to === sq);
    if (candidates.length) {
      ctx.setSelected(null);
      const chosen = candidates.find((m) => m.promotion === 'q') || candidates[0];
      ctx.onMove(chosen);
      return;
    }
  }
  if (isOwn) {
    const hasMoves = legal.some((m) => m.from === sq);
    if (hasMoves) {
      ctx.setSelected(selected === sq ? null : sq);
      return;
    }
  }
  if (selected !== null && selected !== undefined) ctx.setSelected(null);
}

// ------------------------------------------------------------------ доска
let boardUid = 0;

export class BoardView {
  constructor(el, { onSquareClick = null } = {}) {
    this.el = el;
    this.uid = `bd${(boardUid += 1)}`;
    this.onSquareClick = onSquareClick;
    this.state = {
      board: new Array(64).fill(null),
      orientation: 'white',
      selected: null,
      legalMoves: [],
      lastMove: null,
      hintMove: null,
      checkSquare: null,
      interactive: false,
      editMode: false,
      showCoords: true,
      theme: appState.settings.boardTheme,
    };
    this.el.addEventListener('click', (ev) => {
      const sqEl = ev.target.closest('.sq');
      if (!sqEl || !this.onSquareClick) return;
      const sq = Number(sqEl.dataset.square);
      if (!Number.isNaN(sq)) this.onSquareClick(sq);
    });
    this.render();
  }

  update(patch) {
    Object.assign(this.state, patch);
    this.render();
  }

  setTheme(theme) {
    this.state.theme = theme;
    this.render();
  }

  render() {
    const s = this.state;
    const targetTo = new Set(s.legalMoves.map((m) => m.to));
    const capturedTo = new Set(s.legalMoves.filter((m) => s.board[m.to]).map((m) => m.to));
    const cells = [];
    for (let row = 0; row < 8; row += 1) {
      for (let col = 0; col < 8; col += 1) {
        let file;
        let rank;
        if (s.orientation === 'black') {
          file = 7 - col;
          rank = row;
        } else {
          file = col;
          rank = 7 - row;
        }
        const sq = rank * 8 + file;
        const piece = s.board[sq];
        const isLight = (file + rank) % 2 === 1;
        const cls = ['sq', isLight ? 'light' : 'dark'];
        if (s.selected === sq) cls.push('sel');
        if (s.lastMove && (s.lastMove.from === sq || s.lastMove.to === sq)) cls.push('last');
        if (s.hintMove && (s.hintMove.from === sq || s.hintMove.to === sq)) cls.push(s.hintMove.to === sq ? 'hint-to' : 'hint-from');
        if (s.checkSquare === sq) cls.push('check');
        if (s.interactive && !s.editMode && targetTo.has(sq)) {
          cls.push('legal');
          if (capturedTo.has(sq)) cls.push('capture');
        }
        let inner = '';
        if (piece) {
          inner += `<img class="pc" src="${esc(pieceUrl(piece))}" alt="" draggable="false">`;
        }
        if (s.showCoords) {
          if (row === 7) inner += `<span class="coord file">${'abcdefgh'[file]}</span>`;
          if (col === 0) inner += `<span class="coord rank">${rank + 1}</span>`;
        }
        const label = squareLabel(sq, piece);
        const tip = s.interactive ? ` tabindex="-1" role="gridcell" aria-label="${esc(label)}"` : ' role="gridcell"';
        cells.push(`<div class="${cls.join(' ')}" data-square="${sq}"${tip}>${inner}</div>`);
      }
    }

    let arrow = '';
    if (s.hintMove && s.hintMove.from !== undefined && s.hintMove.to !== undefined) {
      const a = coordsForSquare(s.hintMove.from, s.orientation);
      const b = coordsForSquare(s.hintMove.to, s.orientation);
      const x1 = a.col + 0.5;
      const y1 = a.row + 0.5;
      const x2 = b.col + 0.5;
      const y2 = b.row + 0.5;
      const sx = x1 + (x2 - x1) * 0.12;
      const sy = y1 + (y2 - y1) * 0.12;
      const ex = x1 + (x2 - x1) * 0.72;
      const ey = y1 + (y2 - y1) * 0.72;
      arrow = `<svg class="board-arrow" viewBox="0 0 8 8" aria-hidden="true">
        <defs><marker id="${this.uid}-ah" markerWidth="3" markerHeight="3" refX="2.2" refY="1.5" orient="auto" markerUnits="strokeWidth"><path d="M0,0 L3,1.5 L0,3 z" fill="#6eabff"/></marker></defs>
        <line x1="${sx}" y1="${sy}" x2="${ex}" y2="${ey}" stroke="rgba(0,0,0,.35)" stroke-width="0.23" stroke-linecap="round"/>
        <line x1="${sx}" y1="${sy}" x2="${ex}" y2="${ey}" stroke="#6eabff" stroke-width="0.14" stroke-linecap="round" marker-end="url(#${this.uid}-ah)"/>
      </svg>`;
    }

    const wrapCls = ['board-wrap', `theme-${s.theme}`];
    if (s.editMode) wrapCls.push('edit-mode');
    if (!s.interactive && !s.editMode) wrapCls.push('static');
    if (!s.showCoords) wrapCls.push('no-coords');
    this.el.className = wrapCls.join(' ');
    this.el.innerHTML = `<div class="board-grid" role="grid" aria-label="Шахматная доска">${cells.join('')}</div>${arrow}`;
  }
}

// ------------------------------------------------------------------ карточки оценки и ходов
export function gradeCardHTML(grade, fallbackSan = '') {
  if (!grade) return '';
  const color = /^#[0-9a-fA-F]{3,8}$/.test(String(grade.color || '')) ? grade.color : '#58c58a';
  const san = grade.played_san || fallbackSan;
  const extras = [];
  if (grade.best_san && grade.best_san !== grade.played_san && !['book', 'forced'].includes(grade.key)) {
    extras.push(`<span>Лучше: <b>${esc(grade.best_san)}</b></span>`);
  }
  if (['inaccuracy', 'mistake', 'miss', 'blunder'].includes(grade.key) && grade.cp_loss > 0) {
    extras.push(`<span>Потеря: <b>${esc(grade.cp_loss)} cp</b></span>`);
  }
  return `<div class="grade-card" style="--grade-color:${color}">
    <div class="grade-badge">${esc(grade.symbol)}</div>
    <div class="grade-body">
      <div class="grade-title-row">
        <span class="grade-title">${esc(grade.label_ru)}</span>
        ${san ? `<span class="grade-move">${esc(san)}</span>` : ''}
        <span class="grade-acc">Точность ${Math.round(Number(grade.accuracy) || 0)}%</span>
      </div>
      <p class="grade-expl">${esc(grade.explanation || grade.short || '')}</p>
      ${extras.length ? `<div class="grade-extra">${extras.join('')}</div>` : ''}
    </div>
  </div>`;
}

export function gradeLoadingHTML(text = 'Оцениваю ход…') {
  return `<div class="grade-loading"><span class="spinner"></span><span>${esc(text)}</span></div>`;
}

export function gradeErrorHTML(text = 'Не удалось оценить ход') {
  return `<div class="grade-loading grade-error"><span>${esc(text)}</span></div>`;
}

export function renderMovesList(container, entries, opts = {}) {
  if (!container) return;
  const { startTurn = 'w', startFullmove = 1, highlightLatest = true, emptyText = 'Ходов пока нет' } = opts;
  if (!entries || !entries.length) {
    container.innerHTML = `<div class="empty-state">${esc(emptyText)}</div>`;
    return;
  }
  const rows = [];
  let current = null;
  let moveNo = startFullmove;
  let turn = startTurn;
  for (let i = 0; i < entries.length; i += 1) {
    const entry = entries[i];
    if (turn === 'w') {
      current = { num: moveNo, w: entry, wIndex: i, b: null, bIndex: -1 };
      rows.push(current);
      turn = 'b';
    } else {
      if (!current || current.b !== null) {
        current = { num: moveNo, w: null, wIndex: -1, b: entry, bIndex: i };
        rows.push(current);
      } else {
        current.b = entry;
        current.bIndex = i;
      }
      turn = 'w';
      moveNo += 1;
      current = null;
    }
  }
  const cell = (entry, idx) => {
    if (!entry) return '<div class="move-cell empty">…</div>';
    const latest = highlightLatest && idx === entries.length - 1;
    let badge = '';
    if (entry.grade) {
      const color = /^#[0-9a-fA-F]{3,8}$/.test(String(entry.grade.color || '')) ? entry.grade.color : '#58c58a';
      badge = `<span class="move-badge" style="--badge-color:${color}" title="${esc(entry.grade.label_ru)}">${esc(entry.grade.symbol)}</span>`;
    }
    return `<div class="move-cell ${latest ? 'latest' : ''}">${badge}<span>${esc(entry.san)}</span></div>`;
  };
  container.innerHTML = rows
    .map((r) => `<div class="move-row"><div class="move-num">${r.num}.</div>${cell(r.w, r.wIndex)}${cell(r.b, r.bIndex)}</div>`)
    .join('');
  // Прокручиваем к последнему ходу.
  container.scrollTop = container.scrollHeight;
}

export function accuracyFor(entries, color = null) {
  const vals = [];
  for (const e of entries || []) {
    if (!e.grade) continue;
    if (color && e.color && e.color !== color) continue;
    vals.push(Number(e.grade.accuracy));
  }
  if (!vals.length) return null;
  return vals.reduce((a, b) => a + b, 0) / vals.length;
}

export function renderLines(container, lines, placeholder = 'Нажмите «Подсказка», чтобы увидеть лучшие ходы.') {
  if (!container) return;
  if (!lines || !lines.length) {
    container.innerHTML = `<div class="lines-placeholder">${esc(placeholder)}</div>`;
    return;
  }
  container.innerHTML = lines
    .map((line, i) => {
      const pv = (line.pv_san || []).join(' ');
      const evalText = line.eval_text || '0.00';
      return `<div class="line-item ${i === 0 ? 'top' : ''}">
        <div class="line-top">
          <span class="line-eval ${evalClass(evalText)}">${esc(evalText)}</span>
          <span class="line-move">${esc(line.san || '—')}</span>
          <span class="line-rank">${i === 0 ? 'лучший' : `#${i + 1}`}</span>
        </div>
        <div class="line-pv">${esc(pv || '—')}</div>
      </div>`;
    })
    .join('');
}

export function hintBoxHTML(hint) {
  const best = hint.best_san || '—';
  const pv = (hint.lines && hint.lines[0] && hint.lines[0].pv_san) || [];
  return `<span class="hint-label">Лучший ход:</span><span class="hint-move">${esc(best)}</span>
    <span class="hint-label">оценка ${esc(hint.eval_text || '0.00')}</span>
    ${pv.length > 1 ? `<span class="hint-pv">Вариант: ${esc(pv.slice(0, 7).join(' '))}</span>` : ''}`;
}

// ------------------------------------------------------------------ диалоги
export function openDialog(dialog) {
  if (!dialog) return;
  if (typeof dialog.showModal === 'function') {
    if (!dialog.open) dialog.showModal();
  } else {
    dialog.setAttribute('open', '');
  }
}

export function closeDialog(dialog) {
  if (!dialog) return;
  if (typeof dialog.close === 'function') {
    if (dialog.open) dialog.close();
  } else {
    dialog.removeAttribute('open');
  }
}

export function selectSegmented(groupEl, value) {
  if (!groupEl) return;
  groupEl.querySelectorAll('button').forEach((btn) => {
    btn.classList.toggle('active', String(btn.dataset.value) === String(value));
    btn.setAttribute('aria-pressed', String(btn.dataset.value) === String(value));
  });
}

export function segmentedValue(groupEl) {
  const active = groupEl?.querySelector('button.active');
  return active ? String(active.dataset.value) : null;
}

export function terminalStatusClass(result, playerColor = null) {
  if (!result || !result.over) return '';
  if (result.winner && playerColor) return result.winner === playerColor ? 'win' : 'lose';
  if (result.winner) return result.winner === 'w' ? 'win' : 'lose';
  return 'draw';
}
