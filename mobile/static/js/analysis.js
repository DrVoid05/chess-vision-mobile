// Раздел «Разбор»: FEN, редактор, распознавание, оценка ходов и лучшие линии.
import {
  $, START_FEN, ApiError, api, appState, saveSettings, qualityParams, QUALITY,
  storageGet, storageSet, toast, copyText, renderEval, parseFen, sqFromName,
  handleMoveTap, BoardView, gradeCardHTML, gradeLoadingHTML, gradeErrorHTML,
  renderMovesList, renderLines, hintBoxHTML, selectSegmented, notifyApiError,
} from './core.js';

const STORAGE_KEY = 'cv_analysis_v1';

function defaultState() {
  return {
    version: 1,
    baseFen: START_FEN,
    fen: START_FEN,
    orientation: 'white',
    moves: [],
    hint: null,
    lines: null,
    linesFen: null,
    lastEval: { text: '0.00', winWhite: 50, depth: 0 },
  };
}

function sanitizeState(raw) {
  if (!raw || typeof raw !== 'object' || typeof raw.fen !== 'string' || !raw.fen.trim()) return null;
  const s = defaultState();
  s.baseFen = typeof raw.baseFen === 'string' && raw.baseFen.trim() ? raw.baseFen : START_FEN;
  s.fen = raw.fen;
  s.orientation = raw.orientation === 'black' ? 'black' : 'white';
  if (Array.isArray(raw.moves)) {
    s.moves = raw.moves
      .filter((m) => m && typeof m.uci === 'string' && typeof m.san === 'string')
      .slice(0, 500)
      .map((m) => ({
        uci: m.uci,
        san: m.san,
        color: m.color === 'b' ? 'b' : 'w',
        fenBefore: typeof m.fenBefore === 'string' ? m.fenBefore : START_FEN,
        fenAfter: typeof m.fenAfter === 'string' ? m.fenAfter : '',
        grade: m.grade && typeof m.grade === 'object' ? m.grade : null,
        evalAfter: m.evalAfter && typeof m.evalAfter === 'object' ? m.evalAfter : null,
      }));
  }
  if (raw.hint && typeof raw.hint === 'object' && raw.hint.fen === s.fen && raw.hint.best_uci) {
    s.hint = raw.hint;
  }
  if (Array.isArray(raw.lines) && raw.linesFen === s.fen) {
    s.lines = raw.lines;
    s.linesFen = raw.linesFen;
  }
  const ev = raw.lastEval;
  if (ev && typeof ev === 'object') {
    s.lastEval = {
      text: typeof ev.text === 'string' ? ev.text : '0.00',
      winWhite: Math.max(0, Math.min(100, Number(ev.winWhite ?? 50))),
      depth: Math.max(0, Number(ev.depth) || 0),
    };
  }
  return s;
}

function evalFromResult(result) {
  if (!result || !result.over) return { text: '0.00', winWhite: 50, depth: 0 };
  if (result.reason === 'checkmate') {
    const whiteWins = result.winner === 'w';
    return { text: whiteWins ? '#' : '−#', winWhite: whiteWins ? 100 : 0, depth: 0 };
  }
  return { text: '½–½', winWhite: 50, depth: 0 };
}

function isAbort(err) {
  return !!err && err.name === 'AbortError';
}

function fromTo(uci) {
  if (!uci || uci.length < 4) return null;
  const from = sqFromName(uci.slice(0, 2));
  const to = sqFromName(uci.slice(2, 4));
  if (from < 0 || to < 0) return null;
  return { from, to };
}

function turnLabel(turn) {
  return turn === 'b' ? 'чёрных' : 'белых';
}

function truncate(text, max) {
  const value = String(text || '');
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
}

export class AnalysisController {
  /**
   * @param {{ onOpenScanner?: () => void, onOpenEditor?: (fen: string) => void }} options
   */
  constructor({ onOpenScanner = null, onOpenEditor = null } = {}) {
    this.onOpenScanner = onOpenScanner;
    this.onOpenEditor = onOpenEditor;
    this.state = defaultState();
    this.position = null;
    this.boardView = null;
    this.selected = null;
    this.busy = false;
    this.busyPhase = null;
    this.offline = false;
    this.generation = 0;
    this.analysisSeq = 0;
    this.abort = null;
    this.gradeEntry = null;
    this.shown = false;
    this.initialized = false;
  }

  get baseTurn() {
    return parseFen(this.state.baseFen).turn;
  }

  get baseFullmove() {
    return parseFen(this.state.baseFen).fullmove;
  }

  init() {
    if (this.initialized) return;
    this.initialized = true;

    const saved = sanitizeState(storageGet(STORAGE_KEY, null));
    if (saved) this.state = saved;

    this.boardView = new BoardView($('analysisBoard'), {
      onSquareClick: (sq) => this.onSquareClick(sq),
    });

    const input = $('fenInput');
    input.value = this.state.fen;
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        this.submitFenInput();
      }
    });
    input.addEventListener('input', () => input.classList.remove('invalid'));
    $('btnFenLoad').addEventListener('click', () => this.submitFenInput());
    $('btnStartPos').addEventListener('click', () => this.loadFen(START_FEN, { source: 'start' }));
    $('btnCopyFen').addEventListener('click', () => this.copyFen());
    $('btnOpenScanner').addEventListener('click', () => {
      if (typeof this.onOpenScanner === 'function') this.onOpenScanner();
    });
    $('btnAnalysisHint').addEventListener('click', () => this.requestAnalysis({ auto: false }));
    $('btnAnalysisUndo').addEventListener('click', () => this.undo());
    $('btnAnalysisFlip').addEventListener('click', () => this.flip());
    $('btnAnalysisEdit').addEventListener('click', () => {
      if (typeof this.onOpenEditor === 'function') this.onOpenEditor(this.state.fen);
    });
    $('btnAnalysisReset').addEventListener('click', () => this.resetToBase());
    $('btnToggleAuto').addEventListener('click', () => this.toggleAutoAnalyze());

    this.updateAutoButton();
    this.updateUI();
    this.loadInitial();
  }

  save() {
    storageSet(STORAGE_KEY, this.state);
  }

  setFenInput(fen) {
    const input = $('fenInput');
    if (input) {
      input.value = fen;
      input.classList.remove('invalid');
    }
  }

  // ------------------------------------------------------------------ загрузка позиции
  async loadInitial() {
    const gen = ++this.generation;
    this.offline = false;
    this.busy = true;
    this.busyPhase = 'load';
    this.updateUI();
    try {
      const pos = await api(`/api/position?fen=${encodeURIComponent(this.state.fen)}`);
      if (gen !== this.generation) return;
      this.position = pos;
      this.state.fen = pos.fen;
      if (this.state.linesFen !== pos.fen) {
        this.state.lines = null;
        this.state.linesFen = null;
        this.state.hint = null;
      }
      if (this.state.moves.length === 0) {
        this.state.lastEval = evalFromResult(pos.result);
      }
      this.busy = false;
      this.busyPhase = null;
      this.setFenInput(pos.fen);
      this.save();
      this.updateUI();
      this.maybeAutoAnalyze();
    } catch (err) {
      if (gen !== this.generation) return;
      this.busy = false;
      this.busyPhase = null;
      if (err instanceof ApiError && err.status === 400) {
        toast('Сохранённая позиция повреждена — загружена начальная', 3000);
        this.state = defaultState();
        this.position = null;
        this.setFenInput(START_FEN);
        this.loadFen(START_FEN, { source: 'init' });
      } else {
        this.offline = true;
        notifyApiError(err);
        this.updateUI();
      }
    }
  }

  /** Загружает FEN как новую базовую позицию (сбрасывает историю ходов разбора). */
  async loadFen(fen, { orientation = null, source = 'fen' } = {}) {
    const text = String(fen ?? '').trim();
    if (!text) {
      toast('Введите FEN позиции');
      if (source === 'input') $('fenInput').classList.add('invalid');
      return false;
    }
    this.cancelPending();
    const gen = this.generation;
    this.offline = false;
    this.busy = true;
    this.busyPhase = 'load';
    this.updateUI();
    try {
      const pos = await api(`/api/position?fen=${encodeURIComponent(text)}`);
      if (gen !== this.generation) return false;
      if (orientation === 'white' || orientation === 'black') {
        this.state.orientation = orientation;
      }
      this.applyBasePosition(pos);
      return true;
    } catch (err) {
      if (gen !== this.generation || isAbort(err)) return false;
      this.busy = false;
      this.busyPhase = null;
      if (err instanceof ApiError && err.code === 'network') this.offline = true;
      notifyApiError(err);
      if (source === 'input' || source === 'scan') $('fenInput').classList.add('invalid');
      toast(err?.message || 'Не удалось загрузить позицию', 3600);
      this.updateUI();
      return false;
    }
  }

  applyBasePosition(pos) {
    const orientation = this.state.orientation;
    this.state = defaultState();
    this.state.orientation = orientation;
    this.state.baseFen = pos.fen;
    this.state.fen = pos.fen;
    this.state.lastEval = evalFromResult(pos.result);
    this.position = pos;
    this.selected = null;
    this.busy = false;
    this.busyPhase = null;
    this.gradeEntry = null;
    this.offline = false;
    this.setFenInput(pos.fen);
    this.clearGradeBox();
    this.save();
    this.updateUI();
    this.maybeAutoAnalyze();
  }

  submitFenInput() {
    const input = $('fenInput');
    input.classList.remove('invalid');
    this.loadFen(input.value, { source: 'input' });
  }

  /** Применение позиции из редактора (вызывается editor-контроллером). */
  async applyEditorFen(fen) {
    this.cancelPending();
    const gen = this.generation;
    this.busy = true;
    this.busyPhase = 'load';
    this.updateUI();
    try {
      const pos = await api(`/api/position?fen=${encodeURIComponent(fen)}`);
      if (gen !== this.generation) return { ok: false, error: 'Загрузка была прервана' };
      this.applyBasePosition(pos);
      return { ok: true };
    } catch (err) {
      if (gen === this.generation) {
        this.busy = false;
        this.busyPhase = null;
        this.updateUI();
      }
      return { ok: false, error: err?.message || 'Некорректная позиция' };
    }
  }

  resetToBase() {
    if (this.busy && this.busyPhase !== 'hint') return;
    if (this.state.moves.length === 0 && this.state.fen === this.state.baseFen) {
      this.maybeAutoAnalyze(true);
      return;
    }
    this.loadFen(this.state.baseFen, { source: 'reset' });
  }

  // ------------------------------------------------------------------ вкладка и автоанализ
  onShown() {
    this.shown = true;
    this.maybeAutoAnalyze();
  }

  updateAutoButton() {
    const btn = $('btnToggleAuto');
    if (!btn) return;
    const on = appState.settings.autoAnalyze !== false;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-pressed', String(on));
  }

  toggleAutoAnalyze() {
    const next = appState.settings.autoAnalyze === false;
    saveSettings({ autoAnalyze: next });
    this.updateAutoButton();
    toast(next ? 'Автоанализ включён' : 'Автоанализ выключен', 1800);
    if (next) this.maybeAutoAnalyze();
  }

  maybeAutoAnalyze(force = false) {
    if (!this.shown) return;
    if (appState.settings.autoAnalyze === false) return;
    if (!this.position || this.offline || this.busy) return;
    if (this.position.result?.over) return;
    if (!force && this.state.linesFen === this.state.fen) return;
    this.requestAnalysis({ auto: true });
  }

  // ------------------------------------------------------------------ анализ
  async requestAnalysis({ auto = false } = {}) {
    if (!this.position || this.offline) {
      if (!auto) toast('Нет связи с сервером');
      return;
    }
    if (this.position.result?.over) {
      if (!auto) toast('Позиция терминальная: ходов больше нет');
      return;
    }
    if (this.busy) {
      if (!auto) toast('Дождитесь окончания текущего анализа');
      return;
    }

    const gen = this.generation;
    const seq = ++this.analysisSeq;
    const fen = this.state.fen;
    const controller = new AbortController();
    this.abort = controller;
    this.busy = true;
    this.busyPhase = 'hint';
    this.state.hint = null;
    this.state.lines = null;
    this.state.linesFen = null;
    this.selected = null;
    this.updateUI();

    try {
      const res = await api('/api/hint', {
        method: 'POST',
        body: { fen, ...qualityParams() },
        signal: controller.signal,
      });
      if (gen !== this.generation || seq !== this.analysisSeq || fen !== this.state.fen) return;
      this.applyHint(res, fen);
      this.save();
    } catch (err) {
      if (gen !== this.generation || seq !== this.analysisSeq || isAbort(err)) return;
      notifyApiError(err);
      if (!auto) toast(err?.message || 'Не удалось получить анализ', 3400);
      else toast(err?.message || 'Автоанализ не удался', 3000);
    } finally {
      if (gen === this.generation && seq === this.analysisSeq) {
        this.busy = false;
        this.busyPhase = null;
        this.abort = null;
        this.updateUI();
      }
    }
  }

  applyHint(res, fen) {
    if (res.lines && res.lines.length && res.best_uci) {
      this.state.hint = res;
      this.state.lines = res.lines;
      this.state.linesFen = fen;
      if (res.top_cp_white !== null && res.top_cp_white !== undefined
        || res.top_mate_white !== null && res.top_mate_white !== undefined) {
        this.state.lastEval = {
          text: res.eval_text || '0.00',
          winWhite: res.win_white ?? 50,
          depth: res.depth || 0,
        };
      }
    } else {
      this.state.hint = null;
      this.state.lines = [];
      this.state.linesFen = fen;
      if (res.result?.over) this.state.lastEval = evalFromResult(res.result);
    }
    if (res.opening !== undefined && this.position) this.position.opening = res.opening;
  }

  // ------------------------------------------------------------------ ходы на доске
  canInteract() {
    return !!(
      this.position
      && !this.offline
      && !this.position.result?.over
      && (!this.busy || this.busyPhase === 'hint')
    );
  }

  canUndo() {
    return !!(
      this.position
      && !this.offline
      && this.state.moves.length > 0
      && (!this.busy || this.busyPhase === 'hint')
    );
  }

  onSquareClick(sq) {
    if (!this.position || this.offline) return;
    if (this.position.result?.over) {
      toast('Позиция терминальная: ходов больше нет');
      return;
    }
    if (!this.canInteract()) return;
    const ctx = {
      board: parseFen(this.position.fen).board,
      turn: this.position.turn,
      legal: this.position.legal,
      selected: this.selected,
      setSelected: (value) => {
        this.selected = value;
        this.updateUI();
      },
      onMove: (move) => this.makeMove(move),
    };
    handleMoveTap(ctx, sq);
  }

  async makeMove(move) {
    if (!this.canInteract()) return;
    // Отменяем текущий анализ/подсказку (если он шёл) и начинаем ход.
    this.cancelPending();
    const gen = this.generation;
    const controller = new AbortController();
    this.abort = controller;
    const signal = controller.signal;
    const fenBefore = this.state.fen;
    const color = this.position.turn;

    this.busy = true;
    this.busyPhase = 'apply';
    this.updateUI();

    let applied;
    try {
      applied = await api('/api/apply-move', {
        method: 'POST',
        body: { fen: fenBefore, move_uci: move.uci },
        signal,
      });
    } catch (err) {
      if (isAbort(err) || gen !== this.generation) return;
      this.busy = false;
      this.busyPhase = null;
      if (this.abort === controller) this.abort = null;
      notifyApiError(err);
      toast(err?.message || 'Не удалось сделать ход', 3200);
      this.updateUI();
      return;
    }
    if (gen !== this.generation) return;

    const entry = {
      uci: applied.move_uci,
      san: applied.move_san,
      color,
      fenBefore,
      fenAfter: applied.fen,
      grade: null,
      evalAfter: null,
    };
    this.state.fen = applied.fen;
    this.state.moves.push(entry);
    this.state.hint = null;
    this.state.lines = null;
    this.state.linesFen = null;
    this.position = applied.position;
    this.gradeEntry = entry;
    this.setFenInput(applied.fen);
    this.busyPhase = 'grade';
    this.save();
    this.updateUI();

    await this.runGrade(entry, gen, signal);
    if (gen !== this.generation) return;
    this.busy = false;
    this.busyPhase = null;
    if (this.abort === controller) this.abort = null;
    this.save();
    this.updateUI();
    this.maybeAutoAnalyze();
  }

  async runGrade(entry, gen, signal) {
    const box = $('analysisGradeBox');
    box.innerHTML = gradeLoadingHTML('Оцениваю ход…');
    try {
      const res = await api('/api/play/grade', {
        method: 'POST',
        body: {
          fen_before: entry.fenBefore,
          move_uci: entry.uci,
          ...qualityParams(),
        },
        signal,
      });
      if (gen !== this.generation) return;
      entry.grade = res.grade;
      if (res.eval_after) {
        entry.evalAfter = {
          text: res.eval_after.eval_text,
          winWhite: res.eval_after.win_white,
          depth: res.after_depth || 0,
        };
      }
      const last = this.state.moves[this.state.moves.length - 1];
      if (last === entry && entry.evalAfter) this.state.lastEval = { ...entry.evalAfter };
      if (res.opening && this.position) this.position.opening = res.opening;
      this.save();
      if (this.gradeEntry === entry) box.innerHTML = gradeCardHTML(res.grade, entry.san);
      this.updateUI();
    } catch (err) {
      if (isAbort(err) || gen !== this.generation) return;
      notifyApiError(err);
      if (this.gradeEntry === entry) {
        box.innerHTML = gradeErrorHTML(err?.message || 'Не удалось оценить ход');
      }
    }
  }

  undo() {
    if (!this.canUndo()) {
      toast('Нечего отменять');
      return;
    }
    const popped = this.state.moves[this.state.moves.length - 1];
    const remaining = this.state.moves.slice(0, -1);
    const targetFen = popped.fenBefore;
    const lastRemaining = remaining.length ? remaining[remaining.length - 1] : null;

    this.cancelPending();
    const gen = this.generation;
    this.state.moves = remaining;
    this.state.fen = targetFen;
    this.state.hint = null;
    this.state.lines = null;
    this.state.linesFen = null;
    if (lastRemaining && lastRemaining.evalAfter) {
      this.state.lastEval = { ...lastRemaining.evalAfter };
    } else {
      this.state.lastEval = evalFromResult(this.position?.result?.over ? this.position.result : null);
    }
    this.setFenInput(targetFen);
    this.save();
    this.showStoredGrade();
    this.busy = true;
    this.busyPhase = 'load';
    this.updateUI();

    api(`/api/position?fen=${encodeURIComponent(targetFen)}`)
      .then((pos) => {
        if (gen !== this.generation) return;
        this.position = pos;
        this.state.fen = pos.fen;
        if (remaining.length === 0) this.state.lastEval = evalFromResult(pos.result);
        this.busy = false;
        this.busyPhase = null;
        this.setFenInput(pos.fen);
        this.save();
        this.updateUI();
        this.maybeAutoAnalyze();
      })
      .catch((err) => {
        if (gen !== this.generation) return;
        this.busy = false;
        this.busyPhase = null;
        if (err instanceof ApiError && err.status === 400) {
          toast('Не удалось вернуть позицию — загрузите FEN заново', 3200);
        } else {
          this.offline = true;
          notifyApiError(err);
          toast(err?.message || 'Нет связи с сервером', 3500);
        }
        this.updateUI();
      });
  }

  flip() {
    this.state.orientation = this.state.orientation === 'white' ? 'black' : 'white';
    this.save();
    this.updateUI();
  }

  async copyFen() {
    const ok = await copyText(this.state.fen);
    toast(ok ? 'FEN скопирован в буфер обмена' : 'Не удалось скопировать FEN', 2200);
  }

  cancelPending() {
    this.generation += 1;
    this.analysisSeq += 1;
    if (this.abort) {
      try { this.abort.abort(); } catch { /* ignore */ }
      this.abort = null;
    }
    this.busy = false;
    this.busyPhase = null;
    this.selected = null;
    this.gradeEntry = null;
  }

  clearGradeBox() {
    const box = $('analysisGradeBox');
    if (box) box.innerHTML = '';
  }

  showStoredGrade() {
    const box = $('analysisGradeBox');
    if (!box) return;
    let lastEntry = null;
    for (let i = this.state.moves.length - 1; i >= 0; i -= 1) {
      lastEntry = this.state.moves[i];
      break;
    }
    box.innerHTML = lastEntry && lastEntry.grade
      ? gradeCardHTML(lastEntry.grade, lastEntry.san)
      : '';
  }

  // ------------------------------------------------------------------ отрисовка
  updateUI() {
    if (!this.boardView) return;
    const s = this.state;
    const pos = this.position;
    const over = !!pos?.result?.over;
    const interactive = this.canInteract();
    if (!interactive) this.selected = null;

    const parsed = parseFen(pos ? pos.fen : s.fen);
    const turn = pos ? pos.turn : parsed.turn;
    const last = s.moves.length ? s.moves[s.moves.length - 1] : null;
    const legalForSelected = interactive && this.selected !== null && pos
      ? pos.legal.filter((m) => m.from === this.selected)
      : [];
    const hintMove = interactive && s.hint && s.hint.best_uci ? fromTo(s.hint.best_uci) : null;

    this.boardView.update({
      board: parsed.board,
      orientation: s.orientation,
      selected: interactive ? this.selected : null,
      legalMoves: legalForSelected,
      lastMove: last ? fromTo(last.uci) : null,
      hintMove,
      checkSquare: pos && pos.check ? pos.king_square : null,
      interactive,
      editMode: false,
      showCoords: true,
      theme: appState.settings.boardTheme,
    });

    // Заголовки и подписи.
    const opening = pos?.opening || (s.moves.length ? 'Вне дебютной книги' : '');
    $('analysisOpeningName').textContent = opening;
    $('analysisStartSub').textContent = s.baseFen === START_FEN
      ? 'Старт: начальная позиция'
      : `Старт: ${truncate(s.baseFen, 40)}`;
    const quality = QUALITY[appState.settings.quality] || QUALITY.balanced;
    const depthText = s.lines && s.lines.length && s.lastEval?.depth ? ` · d${s.lastEval.depth}` : '';
    $('analysisLinesSub').textContent = `MultiPV 3 · ${quality.label}${depthText}`;

    renderEval(
      { textEl: $('analysisEvalText'), fillEl: $('analysisEvalFill'), depthEl: $('analysisEvalDepth') },
      s.lastEval,
    );

    // Статус.
    let statusText = '';
    let dotClass = '';
    let lineClass = '';
    if (this.offline) {
      statusText = 'Нет связи с сервером — нажмите «Загрузить»';
      dotClass = ' idle';
      lineClass = 'lose';
    } else if (!pos) {
      statusText = 'Загрузка позиции…';
      dotClass = ' busy';
    } else if (this.busy && this.busyPhase === 'hint') {
      statusText = 'Анализирую позицию…';
      dotClass = ' busy';
    } else if (this.busy && this.busyPhase === 'grade') {
      statusText = 'Оцениваю ход…';
      dotClass = ' busy';
    } else if (this.busy && this.busyPhase === 'apply') {
      statusText = 'Делаю ход…';
      dotClass = ' busy';
    } else if (this.busy && this.busyPhase === 'load') {
      statusText = 'Загружаю позицию…';
      dotClass = ' busy';
    } else if (over) {
      statusText = pos.result.text || 'Позиция терминальная';
      dotClass = ' idle';
      lineClass = pos.result.winner ? '' : 'draw';
    } else {
      statusText = `Ход ${turnLabel(turn)}${pos.check ? ' · шах' : ''}`;
      dotClass = turn === 'w' ? '' : ' black';
    }
    $('analysisTurnDot').className = `turn-dot${dotClass}`;
    $('analysisStatus').textContent = statusText;
    $('analysisStatus').parentElement.className = `status-line${lineClass ? ` ${lineClass}` : ''}`;
    $('analysisSpinner').hidden = !(this.busy && !this.offline && pos);

    // Кнопки.
    const hintBtn = $('btnAnalysisHint');
    const hintBusy = this.busy && this.busyPhase === 'hint';
    hintBtn.disabled = !pos || this.offline || over || this.busy;
    hintBtn.classList.toggle('loading', hintBusy);
    const hintLabel = hintBtn.querySelector('span');
    if (hintLabel) hintLabel.textContent = hintBusy ? 'Анализ…' : 'Подсказка';
    $('btnAnalysisUndo').disabled = !this.canUndo();
    $('btnAnalysisEdit').disabled = !pos || this.offline;
    $('btnAnalysisReset').disabled = !pos || this.offline || this.busy || s.moves.length === 0;
    $('btnFenLoad').disabled = this.busy && this.busyPhase === 'load';
    $('btnStartPos').disabled = this.busy && this.busyPhase === 'load';
    this.updateAutoButton();

    // Линии.
    let placeholder = 'Нажмите «Подсказка» или сделайте ход — появятся лучшие линии.';
    if (over) placeholder = 'Позиция терминальная: ходов больше нет.';
    else if (hintBusy) placeholder = 'Считаю лучшие линии…';
    else if (this.busy && this.busyPhase !== 'hint') placeholder = 'Анализ появится после оценки хода.';
    renderLines(
      $('analysisLines'),
      s.linesFen === s.fen ? s.lines : null,
      placeholder,
    );

    // Ходы разбора.
    renderMovesList($('analysisMoves'), s.moves, {
      startTurn: this.baseTurn,
      startFullmove: this.baseFullmove,
      highlightLatest: true,
      emptyText: 'Ходов пока нет — делайте ходы прямо на доске, и они появятся здесь с оценкой.',
    });
  }

  refreshAppearance() {
    this.updateUI();
  }
}
