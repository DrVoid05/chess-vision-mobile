// Раздел «Игра»: партия против Stockfish с оценкой каждого хода.
import {
  $, START_FEN, ApiError, api, appState, saveSettings, qualityParams,
  storageGet, storageSet, toast, copyText, renderEval, parseFen, sqFromName,
  handleMoveTap, BoardView, gradeCardHTML, gradeLoadingHTML, gradeErrorHTML,
  renderMovesList, accuracyFor, hintBoxHTML, renderLines, openDialog, closeDialog,
  selectSegmented, segmentedValue, levelInfo, terminalStatusClass, notifyApiError,
  hooks, esc, WAKE_RETRIES, WAKE_RETRY_DELAY_MS,
} from './core.js';

const STORAGE_KEY = 'cv_game_v1';
const BOT_MOVETIME_MS = 650;

function makeState(playerColor = 'w', skill = 10) {
  return {
    version: 1,
    startFen: START_FEN,
    fen: START_FEN,
    moves: [],
    playerColor,
    skill,
    orientation: playerColor === 'b' ? 'black' : 'white',
    hint: null,
    lastEval: { text: '0.00', winWhite: 50, depth: 0 },
  };
}

function sanitizeState(raw) {
  if (!raw || typeof raw !== 'object' || typeof raw.fen !== 'string' || !raw.fen.trim()) {
    return null;
  }
  const skill = Math.max(0, Math.min(20, Math.round(Number(raw.skill) || 10)));
  const playerColor = raw.playerColor === 'b' ? 'b' : 'w';
  const state = makeState(playerColor, skill);
  state.startFen = typeof raw.startFen === 'string' && raw.startFen.trim() ? raw.startFen : START_FEN;
  state.fen = raw.fen;
  state.orientation = raw.orientation === 'black' || raw.orientation === 'white'
    ? raw.orientation
    : (playerColor === 'b' ? 'black' : 'white');
  if (Array.isArray(raw.moves)) {
    state.moves = raw.moves
      .filter((m) => m && typeof m.uci === 'string' && typeof m.san === 'string')
      .slice(0, 1000)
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
  if (raw.hint && typeof raw.hint === 'object' && raw.hint.best_uci) {
    state.hint = raw.hint;
  }
  const ev = raw.lastEval;
  if (ev && typeof ev === 'object') {
    state.lastEval = {
      text: typeof ev.text === 'string' ? ev.text : '0.00',
      winWhite: Math.max(0, Math.min(100, Number(ev.winWhite ?? 50))),
      depth: Math.max(0, Number(ev.depth) || 0),
    };
  }
  return state;
}

function isAbort(err) {
  return !!err && err.name === 'AbortError';
}

function isRetryableApiError(err) {
  if (!(err instanceof ApiError)) return true;
  if (err.status === 0 || err.status === 503 || err.status >= 500) return true;
  return false;
}

export class GameController {
  constructor() {
    this.state = makeState();
    this.position = null;
    this.boardView = null;
    this.selected = null;
    this.busy = false;
    this.busyPhase = null;
    this.offline = false;
    this.failureMessage = '';
    this.generation = 0;
    this.abort = null;
    this.gradeEntry = null;
    this.hintLoading = false;
    this.hintSeq = 0;
    this.hintAbort = null;
    this.pendingColor = 'w';
    this.pendingSkill = 10;
    this.initialized = false;
  }

  init() {
    if (this.initialized) return;
    this.initialized = true;

    const saved = sanitizeState(storageGet(STORAGE_KEY, null));
    if (saved) this.state = saved;

    this.boardView = new BoardView($('gameBoard'), {
      onSquareClick: (sq) => this.onSquareClick(sq),
    });

    $('btnEditGame').addEventListener('click', () => this.openNewGameDialog());
    $('btnGameHint').addEventListener('click', () => this.onHintClick());
    $('btnGameUndo').addEventListener('click', () => this.undo());
    $('btnGameFlip').addEventListener('click', () => this.flip());

    $('gameResultBox').addEventListener('click', (ev) => {
      const btn = ev.target.closest('[data-result-action]');
      if (!btn) return;
      const action = btn.dataset.resultAction;
      if (action === 'new') this.openNewGameDialog();
      else if (action === 'pgn') this.copyPgn();
      else if (action === 'analysis') {
        if (typeof hooks.openAnalysisFen === 'function') hooks.openAnalysisFen(this.state.fen);
      }
    });

    // Диалог новой партии.
    const range = $('newSkillRange');
    range.addEventListener('input', () => {
      this.pendingSkill = Number(range.value);
      this.syncSkillUI(this.pendingSkill);
    });
    $('newSkillPresets').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-level]');
      if (!btn) return;
      this.pendingSkill = Number(btn.dataset.level);
      range.value = String(this.pendingSkill);
      this.syncSkillUI(this.pendingSkill);
    });
    $('newColorSeg').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-value]');
      if (!btn) return;
      this.pendingColor = btn.dataset.value === 'b' ? 'b' : 'w';
      selectSegmented($('newColorSeg'), this.pendingColor);
    });
    $('btnStartNewGame').addEventListener('click', () => {
      const color = segmentedValue($('newColorSeg')) === 'b' ? 'b' : 'w';
      const skill = Math.max(0, Math.min(20, Math.round(Number(range.value) || 10)));
      saveSettings({ playerColor: color, skill });
      closeDialog($('newGameDialog'));
      this.startNewGame({ playerColor: color, skill });
    });

    this.updateUI();
    this.loadInitial();
  }

  save() {
    storageSet(STORAGE_KEY, this.state);
  }

  // ------------------------------------------------------------------ загрузка
  async loadInitial() {
    const gen = ++this.generation;
    this.offline = false;
    this.busy = true;
    this.busyPhase = 'load';
    this.updateUI();
    try {
      const pos = await api(`/api/position?fen=${encodeURIComponent(this.state.fen)}`, {
        retries: WAKE_RETRIES,
        retryDelayMs: WAKE_RETRY_DELAY_MS,
        onRetry: () => {
          if (gen !== this.generation) return;
          this.busyPhase = 'wake';
          this.updateUI();
        },
      });
      if (gen !== this.generation) return;
      this.position = pos;
      this.state.fen = pos.fen;
      this.busy = false;
      this.busyPhase = null;
      if (this.state.hint && this.state.hint.fen !== pos.fen) this.state.hint = null;
      this.save();
      this.showStoredGrade();
      this.updateUI();
      if (!pos.result.over && pos.turn !== this.state.playerColor) {
        this.requestBotMove();
      }
    } catch (err) {
      if (gen !== this.generation) return;
      this.busy = false;
      this.busyPhase = null;
      if (err instanceof ApiError && err.status === 400) {
        toast('Сохранённая партия повреждена — начинаем новую', 3000);
        await this.startNewGame({ playerColor: 'w', skill: this.state.skill });
      } else {
        this.offline = true;
        notifyApiError(err);
        this.updateUI();
        toast(err?.message || 'Нет связи с сервером', 4000);
      }
    }
  }

  async startNewGame({ playerColor, skill }) {
    this.cancelPending();
    const gen = this.generation;
    this.state = makeState(playerColor, skill);
    this.position = null;
    this.offline = false;
    this.busy = true;
    this.busyPhase = 'load';
    this.failureMessage = '';
    this.save();
    this.clearGradeBox();
    this.updateUI();
    try {
      const pos = await api(`/api/position?fen=${encodeURIComponent(START_FEN)}`, {
        retries: WAKE_RETRIES,
        retryDelayMs: WAKE_RETRY_DELAY_MS,
        onRetry: () => {
          if (gen !== this.generation) return;
          this.busyPhase = 'wake';
          this.updateUI();
        },
      });
      if (gen !== this.generation) return;
      this.position = pos;
      this.state.fen = pos.fen;
      this.busy = false;
      this.busyPhase = null;
      this.save();
      this.updateUI();
      if (!pos.result.over && pos.turn !== playerColor) {
        this.requestBotMove();
      }
    } catch (err) {
      if (gen !== this.generation || isAbort(err)) return;
      this.busy = false;
      this.busyPhase = null;
      this.offline = true;
      notifyApiError(err);
      this.updateUI();
      toast(err?.message || 'Не удалось начать партию', 3500);
    }
  }

  /** Отменяет все текущие запросы и помечает старые ответы устаревшими. */
  cancelPending() {
    this.generation += 1;
    if (this.abort) {
      try { this.abort.abort(); } catch { /* ignore */ }
      this.abort = null;
    }
    this.cancelHint();
    this.busy = false;
    this.busyPhase = null;
    this.selected = null;
    this.gradeEntry = null;
    this.failureMessage = '';
  }

  cancelHint() {
    this.hintSeq += 1;
    if (this.hintAbort) {
      try { this.hintAbort.abort(); } catch { /* ignore */ }
      this.hintAbort = null;
    }
    this.hintLoading = false;
  }

  // ------------------------------------------------------------------ доступность действий
  canInteract() {
    return !!(
      this.position
      && !this.offline
      && !this.busy
      && !this.position.result?.over
      && this.position.turn === this.state.playerColor
    );
  }

  canUndo() {
    if (this.offline || !this.position) return false;
    if (this.busyPhase === 'load') return false;
    return this.state.moves.some((m) => m.color === this.state.playerColor);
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
    let hintMove = null;
    if (s.hint && s.hint.best_uci && interactive) {
      const hm = uciToFromTo(s.hint.best_uci);
      if (hm) hintMove = hm;
    }

    this.boardView.update({
      board: parsed.board,
      orientation: s.orientation,
      selected: interactive ? this.selected : null,
      legalMoves: legalForSelected,
      lastMove: last ? uciToFromTo(last.uci) : null,
      hintMove,
      checkSquare: pos && pos.check ? pos.king_square : null,
      interactive,
      editMode: false,
      showCoords: true,
      theme: appState.settings.boardTheme,
    });

    // Шапка партии.
    $('gameSideDot').className = `side-dot ${s.playerColor === 'b' ? 'black' : 'white'}`;
    $('gameMetaText').textContent = s.playerColor === 'w' ? 'Вы · белые' : 'Вы · чёрные';
    $('gameLevelText').textContent = `Stockfish · ур. ${s.skill}`;

    // Оценка позиции.
    renderEval(
      { textEl: $('gameEvalText'), fillEl: $('gameEvalFill'), depthEl: $('gameEvalDepth') },
      s.lastEval,
    );

    // Статус.
    let statusText = '';
    let dotClass = '';
    let lineClass = '';
    if (this.offline) {
      statusText = 'Нет связи с сервером';
      dotClass = ' idle';
      lineClass = 'lose';
    } else if (!pos) {
      statusText = 'Загрузка позиции…';
      dotClass = ' busy';
    } else if (over) {
      statusText = pos.result.text || 'Партия завершена';
      dotClass = ' idle';
      lineClass = terminalStatusClass(pos.result, s.playerColor);
    } else if (this.busy && this.busyPhase === 'bot') {
      statusText = 'Stockfish думает…';
      dotClass = ' busy';
    } else if (this.busy && this.busyPhase === 'wake') {
      statusText = 'Сервер просыпается…';
      dotClass = ' busy';
    } else if (this.busy && this.busyPhase === 'load') {
      statusText = 'Загрузка позиции…';
      dotClass = ' busy';
    } else if (this.failureMessage) {
      statusText = this.failureMessage;
      dotClass = ' idle';
      lineClass = 'lose';
    } else if (turn === s.playerColor) {
      statusText = pos.check ? 'Вам шах! Ваш ход' : 'Ваш ход';
      dotClass = s.playerColor === 'w' ? '' : ' black';
    } else {
      statusText = 'Ход Stockfish…';
      dotClass = ' busy';
    }
    $('gameTurnDot').className = `turn-dot${dotClass}`;
    $('gameStatus').textContent = statusText;
    $('gameStatus').parentElement.className = `status-line${lineClass ? ` ${lineClass}` : ''}`;
    $('gameSpinner').hidden = !(this.busy && !this.offline && pos);

    // Кнопки.
    const hintBtn = $('btnGameHint');
    hintBtn.disabled = !interactive || this.hintLoading;
    hintBtn.classList.toggle('loading', this.hintLoading);
    hintBtn.querySelector('span').textContent = this.hintLoading ? 'Ищу ход…' : 'Подсказка';
    $('btnGameUndo').disabled = !this.canUndo();

    // Подсказка.
    const hintBox = $('gameHintBox');
    if (s.hint && s.hint.best_uci) {
      hintBox.hidden = false;
      hintBox.innerHTML = hintBoxHTML(s.hint);
    } else {
      hintBox.hidden = true;
      hintBox.innerHTML = '';
    }

    // Дебют и точность.
    const opening = pos?.opening || (s.moves.length ? 'Вне дебютной книги' : 'Начальная позиция');
    $('gameOpeningName').textContent = opening;
    const acc = accuracyFor(s.moves, s.playerColor);
    const accEl = $('gameAccuracy');
    accEl.textContent = acc == null ? 'Точность —' : `Точность ${Math.round(acc)}%`;
    accEl.classList.toggle('muted-chip', acc == null);

    // Список ходов.
    renderMovesList($('gameMoves'), s.moves, {
      startTurn: 'w',
      startFullmove: 1,
      highlightLatest: true,
      emptyText: 'Сделайте первый ход — он появится здесь с оценкой.',
    });

    this.renderResultBox();
  }

  renderResultBox() {
    const box = $('gameResultBox');
    const pos = this.position;
    if (!pos || !pos.result?.over) {
      box.hidden = true;
      box.innerHTML = '';
      return;
    }
    const s = this.state;
    const cls = terminalStatusClass(pos.result, s.playerColor);
    const title = cls === 'win' ? 'Победа!' : cls === 'lose' ? 'Поражение' : 'Ничья';
    const glyph = cls === 'win' ? '🏆' : cls === 'lose' ? '♟' : '½';
    box.hidden = false;
    box.innerHTML = `
      <div class="result-title"><span aria-hidden="true">${glyph}</span><span>${esc(title)}</span></div>
      <p class="result-sub">${esc(pos.result.text || 'Партия завершена')} · Ходов: ${s.moves.length}</p>
      <div class="result-actions">
        <button class="btn btn-primary" type="button" data-result-action="new">Новая партия</button>
        <button class="btn" type="button" data-result-action="pgn">Копировать PGN</button>
        <button class="btn" type="button" data-result-action="analysis">Разобрать</button>
      </div>`;
  }

  clearGradeBox() {
    const box = $('gameGradeBox');
    if (box) box.innerHTML = '';
  }

  showStoredGrade() {
    const s = this.state;
    const box = $('gameGradeBox');
    if (!box) return;
    let lastPlayer = null;
    for (let i = s.moves.length - 1; i >= 0; i -= 1) {
      if (s.moves[i].color === s.playerColor) { lastPlayer = s.moves[i]; break; }
    }
    box.innerHTML = lastPlayer && lastPlayer.grade
      ? gradeCardHTML(lastPlayer.grade, lastPlayer.san)
      : '';
  }

  // ------------------------------------------------------------------ новая партия (диалог)
  openNewGameDialog() {
    const color = this.state.playerColor === 'b' ? 'b' : 'w';
    const skill = this.state.skill;
    this.pendingColor = color;
    this.pendingSkill = skill;
    selectSegmented($('newColorSeg'), color);
    const range = $('newSkillRange');
    range.value = String(skill);
    this.syncSkillUI(skill);
    const hasMoves = this.state.moves.length > 0;
    $('newGameResetNote').hidden = !hasMoves;
    openDialog($('newGameDialog'));
  }

  syncSkillUI(skill) {
    const s = Math.max(0, Math.min(20, Math.round(Number(skill) || 0)));
    const info = levelInfo(s);
    $('newSkillOut').textContent = String(s);
    $('newSkillName').textContent = info.name;
    $('newSkillDesc').textContent = info.desc;
    $('newSkillPresets').querySelectorAll('button').forEach((btn) => {
      btn.classList.toggle('active', Number(btn.dataset.level) === s);
    });
  }

  // ------------------------------------------------------------------ ходы
  onSquareClick(sq) {
    if (!this.position || this.offline) return;
    if (!this.canInteract()) {
      if (this.position.result?.over) toast('Партия уже завершена');
      else if (this.position.turn !== this.state.playerColor) toast('Сейчас ход Stockfish');
      return;
    }
    const ctx = {
      board: parseFen(this.position.fen).board,
      turn: this.position.turn,
      legal: this.position.legal,
      selected: this.selected,
      setSelected: (sqValue) => {
        this.selected = sqValue;
        this.updateUI();
      },
      onMove: (move) => this.playerMove(move),
    };
    handleMoveTap(ctx, sq);
  }

  async playerMove(move) {
    if (!this.canInteract()) return;
    this.cancelHint();
    const gen = ++this.generation;
    const controller = new AbortController();
    this.abort = controller;
    const signal = controller.signal;
    const fenBefore = this.state.fen;
    const color = this.state.playerColor;

    this.selected = null;
    this.state.hint = null;
    this.failureMessage = '';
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
    this.position = applied.position;
    this.gradeEntry = entry;
    this.busyPhase = applied.position.result?.over ? 'grade' : 'bot';
    this.save();
    this.updateUI();

    const tasks = [this.runGrade(entry, gen, signal)];
    let botFailed = false;
    if (!applied.position.result?.over) {
      tasks.push(
        this.runBot(gen, signal).catch((err) => {
          if (isAbort(err) || gen !== this.generation) return;
          botFailed = true;
          notifyApiError(err);
        }),
      );
    }

    await Promise.allSettled(tasks);
    if (gen !== this.generation) return;
    this.busy = false;
    this.busyPhase = null;
    if (this.abort === controller) this.abort = null;
    if (botFailed) {
      this.failureMessage = 'Stockfish не ответил. Нажмите «Отменить», чтобы вернуть ход.';
      toast(this.failureMessage, 3800);
    }
    this.save();
    this.updateUI();
  }

  async runGrade(entry, gen, signal) {
    const box = $('gameGradeBox');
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
      const isLast = this.state.moves[this.state.moves.length - 1] === entry;
      if (isLast && entry.evalAfter) this.state.lastEval = { ...entry.evalAfter };
      this.save();
      if (this.gradeEntry === entry) {
        box.innerHTML = gradeCardHTML(res.grade, entry.san);
      }
      this.updateUI();
    } catch (err) {
      if (isAbort(err) || gen !== this.generation) return;
      notifyApiError(err);
      if (this.gradeEntry === entry) {
        box.innerHTML = gradeErrorHTML(err?.message || 'Не удалось оценить ход');
      }
    }
  }

  async runBot(gen, signal) {
    this.busyPhase = 'bot';
    this.updateUI();
    const fen = this.state.fen;
    let lastErr = null;
    for (let attempt = 0; attempt < 2; attempt += 1) {
      try {
        const payload = await api('/api/play/bot-move', {
          method: 'POST',
          body: {
            fen,
            skill_level: this.state.skill,
            bot_movetime_ms: BOT_MOVETIME_MS,
            bot_depth: null,
          },
          signal,
        });
        if (gen !== this.generation) return null;
        const entry = {
          uci: payload.move_uci,
          san: payload.move_san,
          color: parseFen(fen).turn,
          fenBefore: fen,
          fenAfter: payload.fen_after,
          grade: null,
          evalAfter: payload.eval
            ? { text: payload.eval.eval_text, winWhite: payload.eval.win_white, depth: payload.depth || 0 }
            : null,
        };
        this.state.fen = payload.fen_after;
        this.state.moves.push(entry);
        this.position = payload.position;
        if (entry.evalAfter) this.state.lastEval = { ...entry.evalAfter };
        this.state.hint = null;
        this.failureMessage = '';
        this.save();
        this.updateUI();
        return payload;
      } catch (err) {
        lastErr = err;
        if (isAbort(err) || gen !== this.generation) throw err;
        if (!isRetryableApiError(err)) break;
        if (attempt === 0) {
          await new Promise((resolve) => setTimeout(resolve, 700));
          if (gen !== this.generation) return null;
        }
      }
    }
    if (lastErr instanceof ApiError) throw lastErr;
    throw new ApiError('Stockfish не ответил', 0, 'network');
  }

  /** Ход Stockfish, когда партия начинается за чёрных или после перезагрузки. */
  async requestBotMove() {
    if (this.busy || this.offline || !this.position) return;
    if (this.position.result?.over) return;
    if (this.position.turn === this.state.playerColor) return;
    this.cancelHint();
    const gen = ++this.generation;
    const controller = new AbortController();
    this.abort = controller;
    this.busy = true;
    this.busyPhase = 'bot';
    this.selected = null;
    this.failureMessage = '';
    this.state.hint = null;
    this.updateUI();

    let failed = false;
    try {
      await this.runBot(gen, controller.signal);
    } catch (err) {
      if (isAbort(err) || gen !== this.generation) return;
      failed = true;
      notifyApiError(err);
    }
    if (gen !== this.generation) return;
    this.busy = false;
    this.busyPhase = null;
    if (this.abort === controller) this.abort = null;
    if (failed) {
      this.failureMessage = 'Stockfish не ответил. Попробуйте начать новую партию.';
      toast(this.failureMessage, 3800);
    }
    this.save();
    this.updateUI();
  }

  // ------------------------------------------------------------------ подсказка
  async onHintClick() {
    if (!this.position || this.offline) {
      toast('Нет связи с сервером');
      return;
    }
    if (this.position.result?.over) {
      toast('Партия уже завершена');
      return;
    }
    if (this.busy || this.position.turn !== this.state.playerColor) {
      toast(this.busy ? 'Дождитесь ответа Stockfish' : 'Сейчас не ваш ход');
      return;
    }
    if (this.hintLoading) return;

    this.cancelHint();
    const seq = this.hintSeq;
    const controller = new AbortController();
    this.hintAbort = controller;
    this.hintLoading = true;
    this.updateUI();
    const fen = this.position.fen;

    try {
      const res = await api('/api/hint', {
        method: 'POST',
        body: { fen, ...qualityParams() },
        signal: controller.signal,
      });
      if (seq !== this.hintSeq || fen !== this.state.fen) return;
      if (res.best_uci) {
        this.state.hint = res;
        if (res.top_cp_white !== null && res.top_cp_white !== undefined || res.top_mate_white !== null && res.top_mate_white !== undefined) {
          this.state.lastEval = {
            text: res.eval_text || '0.00',
            winWhite: res.win_white ?? 50,
            depth: res.depth || 0,
          };
        }
        this.save();
      } else {
        this.state.hint = null;
        toast(res.terminal ? 'Партия завершена' : 'В позиции нет доступных ходов');
      }
    } catch (err) {
      if (seq !== this.hintSeq || isAbort(err)) return;
      notifyApiError(err);
      toast(err?.message || 'Не удалось получить подсказку', 3200);
    } finally {
      if (seq === this.hintSeq) {
        this.hintLoading = false;
        this.hintAbort = null;
        this.updateUI();
      }
    }
  }

  // ------------------------------------------------------------------ отмена, переворот, PGN
  undo() {
    if (!this.canUndo()) {
      toast('Нечего отменять');
      return;
    }
    const moves = this.state.moves;
    let idx = moves.length - 1;
    while (idx >= 0 && moves[idx].color !== this.state.playerColor) idx -= 1;
    if (idx < 0) {
      toast('Вы ещё не сделали ни одного хода');
      return;
    }
    const targetFen = moves[idx].fenBefore;
    const remaining = moves.slice(0, idx);
    const lastRemaining = remaining.length ? remaining[remaining.length - 1] : null;

    this.cancelPending();
    const gen = this.generation;
    this.state.moves = remaining;
    this.state.fen = targetFen;
    this.state.hint = null;
    this.state.lastEval = lastRemaining && lastRemaining.evalAfter
      ? { ...lastRemaining.evalAfter }
      : { text: '0.00', winWhite: 50, depth: 0 };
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
        this.busy = false;
        this.busyPhase = null;
        this.save();
        this.updateUI();
      })
      .catch((err) => {
        if (gen !== this.generation) return;
        this.busy = false;
        this.busyPhase = null;
        if (err instanceof ApiError && err.status === 400) {
          toast('Не удалось вернуть позицию — начните новую партию', 3200);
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

  async copyPgn() {
    try {
      const res = await api('/api/pgn', {
        method: 'POST',
        body: {
          start_fen: this.state.startFen || START_FEN,
          moves: this.state.moves.map((m) => m.uci),
        },
      });
      const ok = await copyText(res.pgn);
      toast(ok ? 'PGN скопирован в буфер обмена' : 'Не удалось скопировать PGN', 2600);
    } catch (err) {
      notifyApiError(err);
      toast(err?.message || 'Не удалось собрать PGN', 3200);
    }
  }

  /** Вызывается после загрузки /api/status: обновляет тему фигур и цвета. */
  refreshAppearance() {
    this.updateUI();
  }
}

function uciToFromTo(uci) {
  if (!uci || uci.length < 4) return null;
  const from = sqFromName(uci.slice(0, 2));
  const to = sqFromName(uci.slice(2, 4));
  if (from < 0 || to < 0) return null;
  return { from, to };
}
