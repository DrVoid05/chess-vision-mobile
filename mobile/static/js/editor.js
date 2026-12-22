// Редактор позиции: расстановка фигур касаниями, выбор очереди хода.
import {
  $, appState, parseFen, buildFenFromBoard, pieceUrl, BoardView,
  openDialog, closeDialog, selectSegmented, segmentedValue, esc,
} from './core.js';

const PALETTE = [
  { piece: null, label: 'Убрать фигуру' },
  { piece: 'K', label: 'Белый король' },
  { piece: 'Q', label: 'Белый ферзь' },
  { piece: 'R', label: 'Белая ладья' },
  { piece: 'B', label: 'Белый слон' },
  { piece: 'N', label: 'Белый конь' },
  { piece: 'P', label: 'Белая пешка' },
  { piece: 'k', label: 'Чёрный король' },
  { piece: 'q', label: 'Чёрный ферзь' },
  { piece: 'r', label: 'Чёрная ладья' },
  { piece: 'b', label: 'Чёрный слон' },
  { piece: 'n', label: 'Чёрный конь' },
  { piece: 'p', label: 'Чёрная пешка' },
];

export class EditorController {
  constructor() {
    this.boardView = null;
    this.board = new Array(64).fill(null);
    this.turn = 'w';
    this.selectedPiece = null;
    this.onApply = null;
    this.busy = false;
    this.initialized = false;
  }

  init() {
    if (this.initialized) return;
    this.initialized = true;

    this.boardView = new BoardView($('editorBoard'), {
      onSquareClick: (sq) => this.onSquareClick(sq),
    });

    const palette = $('editorPalette');
    palette.innerHTML = PALETTE.map((item) => {
      const value = item.piece === null ? '' : item.piece;
      const content = item.piece === null
        ? '<span aria-hidden="true">✕</span>'
        : `<img src="${esc(pieceUrl(item.piece))}" alt="" draggable="false">`;
      const extra = item.piece === null ? ' erase' : '';
      return `<button class="palette-btn${extra}" type="button" data-piece="${value}" title="${esc(item.label)}" aria-label="${esc(item.label)}" aria-pressed="false">${content}</button>`;
    }).join('');
    palette.addEventListener('click', (ev) => {
      const btn = ev.target.closest('.palette-btn');
      if (!btn) return;
      this.selectedPiece = btn.dataset.piece || null;
      this.updatePalette();
      this.hideError();
    });

    $('editorTurn').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-value]');
      if (!btn) return;
      this.turn = btn.dataset.value === 'b' ? 'b' : 'w';
      selectSegmented($('editorTurn'), this.turn);
      this.hideError();
    });

    $('btnEditorClear').addEventListener('click', () => {
      if (this.busy) return;
      this.board = new Array(64).fill(null);
      this.hideError();
      this.render();
    });
    $('btnEditorCancel').addEventListener('click', () => {
      if (this.busy) return;
      closeDialog($('editorDialog'));
    });
    $('btnEditorApply').addEventListener('click', () => this.apply());

    const dialog = $('editorDialog');
    dialog.addEventListener('close', () => {
      this.busy = false;
      this.onApply = null;
      this.setApplyBusy(false);
      this.hideError();
    });
  }

  /**
   * Открывает редактор с позицией из FEN.
   * @param {string} fen
   * @param {(fen: string) => Promise<{ok: boolean, error?: string}>} onApply
   */
  open(fen, onApply) {
    if (!this.initialized) this.init();
    const parsed = parseFen(fen);
    this.board = parsed.board.slice();
    this.turn = parsed.turn === 'b' ? 'b' : 'w';
    this.selectedPiece = null;
    this.onApply = onApply;
    this.busy = false;
    this.hideError();
    this.setApplyBusy(false);
    selectSegmented($('editorTurn'), this.turn);
    this.updatePalette();
    this.render();
    openDialog($('editorDialog'));
  }

  updatePalette() {
    const palette = $('editorPalette');
    if (!palette) return;
    palette.querySelectorAll('.palette-btn').forEach((btn) => {
      const active = (btn.dataset.piece || null) === (this.selectedPiece || null);
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', String(active));
    });
  }

  onSquareClick(sq) {
    if (this.busy) return;
    this.board[sq] = this.selectedPiece;
    this.hideError();
    this.render();
  }

  render() {
    if (!this.boardView) return;
    this.boardView.update({
      board: this.board,
      orientation: 'white',
      selected: null,
      legalMoves: [],
      lastMove: null,
      hintMove: null,
      checkSquare: null,
      interactive: false,
      editMode: true,
      showCoords: true,
      theme: appState.settings.boardTheme,
    });
  }

  showError(message) {
    const el = $('editorError');
    if (!el) return;
    el.textContent = message;
    el.hidden = false;
  }

  hideError() {
    const el = $('editorError');
    if (!el) return;
    el.hidden = true;
    el.textContent = '';
  }

  setApplyBusy(busy) {
    const btn = $('btnEditorApply');
    if (!btn) return;
    btn.disabled = busy;
    btn.classList.toggle('loading', busy);
  }

  async apply() {
    if (this.busy || typeof this.onApply !== 'function') return;
    const fen = buildFenFromBoard(this.board, this.turn);
    const handler = this.onApply;
    this.busy = true;
    this.hideError();
    this.setApplyBusy(true);
    let result = null;
    try {
      result = await handler(fen);
    } catch (err) {
      result = { ok: false, error: err?.message || 'Не удалось применить позицию' };
    }
    this.busy = false;
    this.setApplyBusy(false);
    if (result && result.ok) {
      closeDialog($('editorDialog'));
    } else {
      this.showError(result?.error || 'Некорректная позиция. Проверьте количество королей и фигур.');
    }
  }

  refreshAppearance() {
    if (this.boardView) this.render();
  }
}
