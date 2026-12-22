// Мастер распознавания доски по скриншоту или фото.
import {
  $, ApiError, api, appState, themesList, toast, openDialog, closeDialog,
  selectSegmented, notifyApiError, esc, parseFen, BoardView,
} from './core.js';

const MAX_BYTES = 20 * 1024 * 1024;

function clamp(value, lo, hi) {
  return Math.max(lo, Math.min(hi, value));
}

function loadImageSize(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve({ width: img.naturalWidth || img.width, height: img.naturalHeight || img.height });
    img.onerror = () => reject(new Error('image load error'));
    img.src = url;
  });
}

export class ScannerController {
  /**
   * @param {{ onUseFen?: (fen: string, orientation: string) => void, onEditFen?: (fen: string) => void }} options
   */
  constructor({ onUseFen = null, onEditFen = null } = {}) {
    this.onUseFen = onUseFen;
    this.onEditFen = onEditFen;
    this.file = null;
    this.previewUrl = null;
    this.imgW = 0;
    this.imgH = 0;
    this.themeId = 'auto';
    this.orientation = 'auto';
    this.turn = 'auto';
    this.rect = null;
    this.manual = false;
    this.result = null;
    this.busy = false;
    this.abort = null;
    this.seq = 0;
    this.initialized = false;
  }

  init() {
    if (this.initialized || !$('scannerDialog')) return;
    this.initialized = true;

    this.resultBoard = new BoardView($('scanResultBoard'), {});

    $('btnPickImage').addEventListener('click', () => $('scanFileInput').click());
    $('btnTakePhoto').addEventListener('click', () => $('scanCameraInput').click());
    const onFile = (ev) => {
      const input = ev.target;
      const file = input.files && input.files[0];
      input.value = '';
      if (file) this.handleFile(file);
    };
    $('scanFileInput').addEventListener('change', onFile);
    $('scanCameraInput').addEventListener('change', onFile);

    $('scanTheme').addEventListener('change', (ev) => {
      this.themeId = ev.target.value || 'auto';
      this.onOptionChanged();
    });
    $('scanOrientation').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-value]');
      if (!btn) return;
      this.orientation = btn.dataset.value;
      selectSegmented($('scanOrientation'), this.orientation);
      this.onOptionChanged();
    });
    $('scanTurn').addEventListener('click', (ev) => {
      const btn = ev.target.closest('button[data-value]');
      if (!btn) return;
      this.turn = btn.dataset.value;
      selectSegmented($('scanTurn'), this.turn);
      this.onOptionChanged();
    });

    ['scanX', 'scanY', 'scanSize'].forEach((id) => {
      $(id).addEventListener('input', () => {
        if (!this.imgW) return;
        this.manual = true;
        this.rect = this.sliderValuesToRect();
        this.updateSliderOutputs();
        this.drawBox(this.rect);
      });
    });

    $('btnScanCrop').addEventListener('click', () => {
      if (!this.file || !this.imgW) return;
      this.manual = true;
      this.rect = this.sliderValuesToRect();
      this.drawBox(this.rect);
      this.runRecognize();
    });
    $('btnScanAnother').addEventListener('click', () => this.resetToUpload());
    $('btnScanUse').addEventListener('click', () => this.useResult());

    $('scannerDialog').addEventListener('close', () => {
      this.abortPending();
      this.busy = false;
      this.resetToUpload();
    });

    this.populateThemes();
  }

  populateThemes() {
    const select = $('scanTheme');
    if (!select) return;
    const prev = this.themeId || 'auto';
    const options = ['<option value="auto">Автоопределение</option>']
      .concat(themesList().map((t) => `<option value="${esc(t.id)}">${esc(t.label)}</option>`));
    select.innerHTML = options.join('');
    select.value = [...select.options].some((o) => o.value === prev) ? prev : 'auto';
  }

  refreshThemes() {
    this.populateThemes();
  }

  open() {
    if (!this.initialized) this.init();
    this.populateThemes();
    this.resetToUpload();
    openDialog($('scannerDialog'));
  }

  abortPending() {
    this.seq += 1;
    if (this.abort) {
      try { this.abort.abort(); } catch { /* ignore */ }
      this.abort = null;
    }
  }

  revokeUrl() {
    if (this.previewUrl) {
      try { URL.revokeObjectURL(this.previewUrl); } catch { /* ignore */ }
      this.previewUrl = null;
    }
  }

  setStatus(text, kind = '') {
    const el = $('scanStatus');
    if (!el) return;
    el.textContent = text || '';
    el.className = `scan-status${kind ? ` ${kind}` : ''}`;
  }

  setLoading(show, text = 'Распознаю доску…') {
    const box = $('scanLoading');
    if (!box) return;
    box.hidden = !show;
    const label = $('scanLoadingText');
    if (label && text) label.textContent = text;
  }

  resetToUpload() {
    this.abortPending();
    this.revokeUrl();
    this.file = null;
    this.imgW = 0;
    this.imgH = 0;
    this.themeId = 'auto';
    this.orientation = 'auto';
    this.turn = 'auto';
    this.rect = null;
    this.manual = false;
    this.result = null;
    this.busy = false;

    $('scanFileInput').value = '';
    $('scanCameraInput').value = '';
    $('scanUploadBox').hidden = false;
    $('scanWorkspace').hidden = true;
    $('scanResult').hidden = true;
    $('scanDetectBox').hidden = true;
    $('scanWarnings').hidden = true;
    $('scanCropDetails').open = false;
    $('scanPreview').removeAttribute('src');
    $('scanTheme').value = 'auto';
    selectSegmented($('scanOrientation'), 'auto');
    selectSegmented($('scanTurn'), 'auto');
    $('btnScanUse').textContent = 'Открыть на доске';
    this.setLoading(false);
    this.setStatus('');
    $('scanX').value = '50';
    $('scanY').value = '50';
    $('scanSize').value = '80';
    this.updateSliderOutputs();
    $('btnScanCrop').disabled = false;
  }

  async handleFile(file) {
    if (!file) return;
    const looksImage = (file.type && file.type.startsWith('image/'))
      || /\.(png|jpe?g|webp|bmp|gif)$/i.test(file.name || '');
    if (!looksImage) {
      toast('Выберите изображение: PNG, JPG или WebP');
      return;
    }
    if (file.size > MAX_BYTES) {
      toast('Файл слишком большой (максимум 20 МБ)', 3200);
      return;
    }

    this.abortPending();
    this.setLoading(false);
    this.revokeUrl();
    this.file = file;
    this.imgW = 0;
    this.imgH = 0;
    this.rect = null;
    this.manual = false;
    this.result = null;
    this.themeId = 'auto';
    this.orientation = 'auto';
    this.turn = 'auto';
    $('scanTheme').value = 'auto';
    selectSegmented($('scanOrientation'), 'auto');
    selectSegmented($('scanTurn'), 'auto');
    $('scanResult').hidden = true;
    $('scanDetectBox').hidden = true;
    $('scanCropDetails').open = false;

    let url;
    try {
      url = URL.createObjectURL(file);
      this.previewUrl = url;
      const dims = await loadImageSize(url);
      if (!dims.width || !dims.height) throw new Error('bad image');
      this.imgW = dims.width;
      this.imgH = dims.height;
    } catch {
      this.revokeUrl();
      this.file = null;
      toast('Не удалось открыть изображение. Попробуйте PNG или JPG.', 3200);
      this.resetToUpload();
      return;
    }

    const preview = $('scanPreview');
    preview.src = url;
    $('scanUploadBox').hidden = true;
    $('scanWorkspace').hidden = false;
    $('scanX').value = '50';
    $('scanY').value = '50';
    $('scanSize').value = '80';
    this.updateSliderOutputs();
    this.setStatus('Ищу доску и фигуры на изображении…');
    await this.runRecognize();
  }

  onOptionChanged() {
    if (!this.file || !this.imgW) return;
    if ($('scanWorkspace').hidden) return;
    this.runRecognize();
  }

  updateSliderOutputs() {
    const x = $('scanX').value;
    const y = $('scanY').value;
    const size = $('scanSize').value;
    const ox = $('scanXOut');
    const oy = $('scanYOut');
    const os = $('scanSizeOut');
    if (ox) ox.textContent = `${x}%`;
    if (oy) oy.textContent = `${y}%`;
    if (os) os.textContent = `${size}%`;
  }

  sliderValuesToRect() {
    if (!this.imgW || !this.imgH) return null;
    const minDim = Math.min(this.imgW, this.imgH);
    const sizePct = clamp(Number($('scanSize').value) || 80, 15, 100);
    const size = clamp(Math.round((minDim * sizePct) / 100), 32, minDim);
    const xRange = Math.max(0, this.imgW - size);
    const yRange = Math.max(0, this.imgH - size);
    const x = Math.round((xRange * (Number($('scanX').value) || 0)) / 100);
    const y = Math.round((yRange * (Number($('scanY').value) || 0)) / 100);
    return { x, y, size };
  }

  syncSlidersFromRect(rect) {
    if (!rect || !this.imgW || !this.imgH) return;
    const minDim = Math.min(this.imgW, this.imgH);
    const sizePct = clamp(Math.round((rect.size / minDim) * 100), 15, 100);
    const size = clamp(Math.round((minDim * sizePct) / 100), 32, minDim);
    const xRange = Math.max(0, this.imgW - size);
    const yRange = Math.max(0, this.imgH - size);
    const xPct = xRange > 0 ? clamp(Math.round((rect.x / xRange) * 100), 0, 100) : 50;
    const yPct = yRange > 0 ? clamp(Math.round((rect.y / yRange) * 100), 0, 100) : 50;
    $('scanX').value = String(xPct);
    $('scanY').value = String(yPct);
    $('scanSize').value = String(sizePct);
    this.updateSliderOutputs();
  }

  drawBox(rect) {
    const box = $('scanDetectBox');
    if (!box) return;
    if (!rect || !this.imgW || !this.imgH) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    box.style.left = `${(rect.x / this.imgW) * 100}%`;
    box.style.top = `${(rect.y / this.imgH) * 100}%`;
    box.style.width = `${(rect.size / this.imgW) * 100}%`;
    box.style.height = `${(rect.size / this.imgH) * 100}%`;
  }

  async runRecognize() {
    if (!this.file || !this.imgW || !this.imgH) return;

    this.abortPending();
    const seq = this.seq;
    const controller = new AbortController();
    this.abort = controller;
    this.busy = true;

    const crop = this.manual && this.rect ? this.rect : null;
    $('scanResult').hidden = true;
    $('btnScanCrop').disabled = true;
    this.setLoading(true, crop ? 'Распознаю в выбранной рамке…' : 'Ищу доску и фигуры…');
    this.setStatus(crop ? 'Распознаю выбранную область…' : 'Автоматически ищу доску и фигуры…');

    const fd = new FormData();
    fd.append('image', this.file, this.file.name || 'board.png');
    fd.append('theme_id', this.themeId || 'auto');
    fd.append('orientation', this.orientation || 'auto');
    if (this.turn === 'w' || this.turn === 'b') fd.append('turn', this.turn);
    if (crop) fd.append('crop', `${crop.x},${crop.y},${crop.size}`);

    try {
      const res = await api('/api/recognize', {
        method: 'POST',
        formData: fd,
        signal: controller.signal,
      });
      if (seq !== this.seq) return;
      this.result = res;
      this.rect = res.rect;
      this.syncSlidersFromRect(res.rect);
      this.drawBox(res.rect);
      this.renderResult(res);
      if (this.manual) $('scanCropDetails').open = false;
    } catch (err) {
      if (seq !== this.seq || err?.name === 'AbortError') return;
      this.result = null;
      $('scanResult').hidden = true;
      if (err instanceof ApiError && (err.code === 'board_not_found' || err.code === 'bad_request')) {
        if (!this.manual) this.manual = true;
        this.rect = this.rect || this.sliderValuesToRect();
        this.drawBox(this.rect);
        $('scanCropDetails').open = true;
        const suffix = this.rect
          ? ' Поправьте рамку ползунками и нажмите «Распознать в рамке».'
          : '';
        this.setStatus(`${err.message || 'Доска не найдена.'}${suffix}`, 'error');
      } else {
        notifyApiError(err);
        this.setStatus(err?.message || 'Не удалось распознать изображение', 'error');
      }
    } finally {
      if (seq === this.seq) {
        this.busy = false;
        this.abort = null;
        this.setLoading(false);
        $('btnScanCrop').disabled = false;
      }
    }
  }

  renderResult(res) {
    const box = $('scanResult');
    const icon = $('scanOkIcon');
    const valid = !!res.valid;
    const warnings = Array.isArray(res.warnings) ? res.warnings.slice() : [];
    if (!valid && warnings.length === 0) {
      warnings.push('Распознанная позиция некорректна. Проверьте расстановку в редакторе.');
    }
    icon.textContent = valid ? '✓' : '!';
    icon.classList.toggle('bad', !valid);
    $('scanSummary').textContent = valid ? 'Позиция распознана' : 'Позицию нужно проверить';
    const bottom = res.orientation === 'white' ? 'белые снизу' : 'чёрные снизу';
    const turnText = res.turn === 'w' ? 'ход белых' : 'ход чёрных';
    const confidence = Math.round((Number(res.confidence) || 0) * 100);
    $('scanMeta').textContent = `${res.theme_label || res.theme_id} · ${bottom} · ${turnText} · уверенность ${confidence}% · фигур: ${res.piece_count ?? 0}`;
    $('scanFen').textContent = res.fen || '';

    const warnList = $('scanWarnings');
    if (warnings.length) {
      warnList.hidden = false;
      warnList.innerHTML = warnings.map((w) => `<li>${esc(w)}</li>`).join('');
    } else {
      warnList.hidden = true;
      warnList.innerHTML = '';
    }

    $('btnScanUse').textContent = valid ? 'Открыть на доске' : 'Исправить в редакторе';
    this.renderPreview(res);
    box.hidden = false;
    if (valid) {
      this.setStatus('Готово! Проверьте позицию и откройте её на доске.', 'success');
    } else {
      this.setStatus('Позиция не прошла проверку. Поправьте тему или ориентацию либо откройте редактор.', 'warn');
    }
  }

  renderPreview(res) {
    if (!this.resultBoard || !res || !res.fen) return;
    const parsed = parseFen(res.fen);
    this.resultBoard.update({
      board: parsed.board,
      orientation: res.orientation === 'black' ? 'black' : 'white',
      selected: null,
      legalMoves: [],
      lastMove: null,
      hintMove: null,
      checkSquare: null,
      interactive: false,
      editMode: false,
      showCoords: true,
      theme: appState.settings.boardTheme,
    });
  }

  refreshAppearance() {
    if (this.result) this.renderPreview(this.result);
  }

  useResult() {
    const res = this.result;
    if (!res) return;
    if (res.valid) {
      const cb = this.onUseFen;
      const fen = res.fen;
      const orientation = res.orientation;
      closeDialog($('scannerDialog'));
      if (typeof cb === 'function') cb(fen, orientation);
    } else {
      const cb = this.onEditFen;
      const fen = res.fen;
      closeDialog($('scannerDialog'));
      if (typeof cb === 'function') cb(fen);
    }
  }
}
