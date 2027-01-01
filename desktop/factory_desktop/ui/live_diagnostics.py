"""Stage L0 UI: Offline PLC diagnostic snapshots, uninterpolated time-series charts, and SZL xyA0 inspector.

100% OFFLINE — never opens network sockets or calls Siemens APIs.
Works on saved immutable ``factory-live-snapshot-v1`` snapshots, CSV/JSONL recordings,
and raw ``SZL xyA0`` binary/hex dumps.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coordinator import live_snapshots
from factory_desktop.i18n import tr
from factory_desktop.ui.compare_widgets import resolve_widget_theme
from factory_desktop.ui.motion import MotionButton
from factory_desktop.ui.theme import FONT_MONO_FAMILIES, FONT_UI_FAMILIES, palette, status_pill_tokens

_TRACE_COLORS_DARK = ('#2dd4bf', '#60a5fa', '#fbbf24', '#f472b6', '#a78bfa', '#34d399', '#fb923c')
_TRACE_COLORS_LIGHT = ('#0d9488', '#2563eb', '#d97706', '#db2777', '#7c3aed', '#059669', '#ea580c')

_BINDING_LABELS = {
    'BOUND_EXPLICIT': ('Привязка подтверждена', 'ready'),
    'IDENTITY_ONLY': ('Только паспорт CPU (без Project Pack)', 'partial'),
    'UNBOUND': ('Без подтверждённой привязки CPU', 'error'),
}

_SOURCE_LABELS = {
    'IMPORT': ('Импорт (офлайн)', 'running'),
    'REPLAY': ('Воспроизведение', 'neutral'),
    'SYNTHETIC': ('Синтетика', 'partial'),
    'LIVE': ('Снимок ПЛК', 'ready'),
}

_COV_LABELS = {
    'COMPLETE': ('Полное', 'ready'),
    'PARTIAL': ('Частичное', 'partial'),
    'PARTIAL_WITH_GAPS': ('С разрывами', 'partial'),
    'TRUNCATED': ('Обрезан', 'partial'),
    'HEADER_DEFECT': ('Дефект заголовка', 'error'),
    'CORRUPTED': ('Повреждён', 'error'),
    'ABSENT': ('Нет данных', 'neutral'),
}


class TimeSeriesChartWidget(QWidget):
    """Native QPainter multi-signal time-series chart that NEVER interpolates across gaps or corrupted banks."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._signals: list[dict[str, Any]] = []
        self._visible_signals: set[str] = set()
        self._segments: list[list[dict[str, Any]]] = []
        self._gaps: list[dict[str, Any]] = []
        self._corrupted_banks: list[dict[str, Any]] = []
        self._t_min = 0.0
        self._t_max = 1.0
        self._zoom = 1.0
        self._pan = 0.0  # 0.0 .. max(0, 1 - 1/zoom)
        self._hover_x: float | None = None
        self.setMouseTracking(True)
        self.setMinimumHeight(260)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_data(self, ts_report: dict[str, Any] | None) -> None:
        self._hover_x = None
        self._zoom = 1.0
        self._pan = 0.0
        if not ts_report or not ts_report.get('available'):
            self._signals = []
            self._visible_signals = set()
            self._segments = []
            self._gaps = []
            self._corrupted_banks = []
            self._t_min, self._t_max = 0.0, 1.0
            self.update()
            return
        self._signals = list(ts_report.get('signals') or ())
        self._visible_signals = {s['name'] for s in self._signals}
        self._segments = list(ts_report.get('segments') or ())
        self._gaps = list(ts_report.get('gaps') or ())
        self._corrupted_banks = list(ts_report.get('corrupted_banks') or ())

        all_ts: list[float] = []
        for seg in self._segments:
            for pt in seg:
                all_ts.append(float(pt['t_ms']))
        for g in self._gaps:
            if g.get('after_t_ms') is not None:
                all_ts.append(float(g['after_t_ms']))
            if g.get('before_t_ms') is not None:
                all_ts.append(float(g['before_t_ms']))
        if all_ts:
            lo, hi = min(all_ts), max(all_ts)
            self._t_min = lo
            self._t_max = hi if hi > lo else lo + 100.0
        else:
            self._t_min, self._t_max = 0.0, 1.0
        self.update()

    def set_signal_visible(self, name: str, visible: bool) -> None:
        if visible:
            self._visible_signals.add(name)
        else:
            self._visible_signals.discard(name)
        self.update()

    def zoom_in(self) -> None:
        self._zoom = min(16.0, self._zoom * 1.5)
        self._clamp_pan()
        self.update()

    def zoom_out(self) -> None:
        self._zoom = max(1.0, self._zoom / 1.5)
        self._clamp_pan()
        self.update()

    def reset_view(self) -> None:
        self._zoom = 1.0
        self._pan = 0.0
        self.update()

    def pan_by(self, direction: int) -> None:
        window = 1.0 / self._zoom
        self._pan += direction * window * 0.25
        self._clamp_pan()
        self.update()

    def _clamp_pan(self) -> None:
        max_pan = max(0.0, 1.0 - (1.0 / self._zoom))
        self._pan = max(0.0, min(max_pan, self._pan))

    def _visible_time_bounds(self) -> tuple[float, float]:
        span = self._t_max - self._t_min
        v_start = self._t_min + span * self._pan
        v_end = v_start + span / self._zoom
        return v_start, v_end

    def rendered_segment_counts(self) -> dict[str, int]:
        """Return count of disjoint plotted polylines per visible signal (test helper verifying L01 non-interpolation)."""
        out: dict[str, int] = {}
        for sig in self._signals:
            name = sig['name']
            if name not in self._visible_signals:
                continue
            seg_count = 0
            for seg in self._segments:
                # Split further if a single signal has None values inside a segment
                in_run = False
                for pt in seg:
                    val = (pt.get('values') or {}).get(name)
                    if val is not None:
                        if not in_run:
                            seg_count += 1
                            in_run = True
                    else:
                        in_run = False
            out[name] = seg_count
        return out

    def gap_bands(self) -> list[dict[str, Any]]:
        """Return explicit gap/corrupted-bank bands rendered on the timeline."""
        bands = []
        for g in self._gaps:
            t1 = g.get('after_t_ms')
            t2 = g.get('before_t_ms')
            if t1 is not None and t2 is not None and t2 >= t1:
                bands.append({
                    'kind': g.get('kind', 'SEQUENCE_GAP'),
                    't_start': float(t1),
                    't_end': float(t2),
                    'after_seq': g.get('after_seq'),
                    'before_seq': g.get('before_seq'),
                })
        return bands

    def mouseMoveEvent(self, event) -> None:
        self._hover_x = float(event.position().x())
        self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_x = None
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        theme = resolve_widget_theme(self)
        colors = palette(theme)
        dark = theme == 'dark'
        trace_palette = _TRACE_COLORS_DARK if dark else _TRACE_COLORS_LIGHT

        bg = QColor(colors.get('kit_panel', colors.get('panel', '#0f1722')))
        border = QColor(colors.get('kit_line', colors.get('line', '#263244')))
        fg = QColor(colors.get('kit_text', colors.get('text', '#e2e8f0')))
        muted = QColor(colors.get('muted', '#94a3b8'))

        rect = self.rect()
        painter.fillRect(rect, bg)
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(rect.adjusted(0, 0, -1, -1), 8, 8)

        active_sigs = [s for s in self._signals if s['name'] in self._visible_signals]
        if not active_sigs or (not self._segments and not self._gaps):
            painter.setPen(muted)
            font = QFont()
            font.setFamilies(list(FONT_UI_FAMILIES))
            font.setPixelSize(13)
            painter.setFont(font)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, tr('Нет временных рядов для отображения.'))
            return

        v_start, v_end = self._visible_time_bounds()
        v_span = max(1e-6, v_end - v_start)

        left_pad = 165
        right_pad = 18
        top_pad = 24
        bottom_pad = 28
        plot_w = max(80, rect.width() - left_pad - right_pad)
        plot_h = max(80, rect.height() - top_pad - bottom_pad)
        lane_h = plot_h / max(1, len(active_sigs))

        def _x_for_t(t_ms: float) -> float:
            return left_pad + ((t_ms - v_start) / v_span) * plot_w

        # Header legend for gaps/corruption
        hdr_font = QFont()
        hdr_font.setFamilies(list(FONT_UI_FAMILIES))
        hdr_font.setPixelSize(11)
        painter.setFont(hdr_font)
        painter.setPen(muted)
        legend = tr('Пропуски и повреждённые банки показаны разрывом без интерполяции')
        painter.drawText(QRectF(left_pad, 4, plot_w, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, legend)

        # Draw vertical time gridlines
        grid_pen = QPen(border, 1, Qt.PenStyle.DotLine)
        for step_i in range(6):
            frac = step_i / 5.0
            gx = left_pad + frac * plot_w
            gt = v_start + frac * v_span
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(gx, top_pad), QPointF(gx, top_pad + plot_h))
            painter.setPen(muted)
            label = f'{gt / 1000.0:.2f} s' if v_span >= 1000.0 else f'{gt:.0f} ms'
            painter.drawText(QRectF(gx - 36, top_pad + plot_h + 4, 72, 18), Qt.AlignmentFlag.AlignCenter, label)

        # Draw explicit hatched gap / corrupted-bank bands across all lanes (NEVER interpolated!)
        gap_amber = QColor(status_pill_tokens('partial', theme)['bg'])
        gap_amber.setAlpha(125 if dark else 150)
        gap_red = QColor(status_pill_tokens('error', theme)['bg'])
        gap_red.setAlpha(145 if dark else 165)

        for band in self.gap_bands():
            x1 = max(float(left_pad), _x_for_t(band['t_start']))
            x2 = min(float(left_pad + plot_w), _x_for_t(band['t_end']))
            if x2 < left_pad or x1 > left_pad + plot_w:
                continue
            bw = max(6.0, x2 - x1)
            band_rect = QRectF(x1, top_pad, bw, plot_h)
            is_corrupt = band['kind'] == 'CORRUPTED_BANK_GAP'
            painter.fillRect(band_rect, QBrush(gap_red if is_corrupt else gap_amber, Qt.BrushStyle.BDiagPattern))
            band_pen = QPen(QColor(status_pill_tokens('error' if is_corrupt else 'partial', theme)['fg']), 1, Qt.PenStyle.DashLine)
            painter.setPen(band_pen)
            painter.drawRect(band_rect)

        # Draw each signal lane independently, breaking lines cleanly at every segment boundary
        mono = QFont()
        mono.setFamilies(list(FONT_MONO_FAMILIES))
        mono.setPixelSize(11)

        for idx, sig in enumerate(active_sigs):
            name = sig['name']
            kind = sig.get('kind', 'ANALOG')
            y_top = top_pad + idx * lane_h
            y_bot = y_top + lane_h
            inner_top = y_top + 10
            inner_bot = y_bot - 10
            inner_h = max(12.0, inner_bot - inner_top)

            # Lane separator
            painter.setPen(QPen(border, 1))
            painter.drawLine(QPointF(8, y_bot), QPointF(rect.width() - right_pad, y_bot))

            color = QColor(trace_palette[idx % len(trace_palette)])

            # Compute numeric range for analog traces from real samples only
            vals = []
            for seg in self._segments:
                for pt in seg:
                    v = (pt.get('values') or {}).get(name)
                    if v is not None:
                        vals.append(1.0 if v is True else (0.0 if v is False else float(v)))
            if kind == 'BOOL':
                vmin, vmax = 0.0, 1.0
            elif vals:
                vmin, vmax = min(vals), max(vals)
                if vmax <= vmin:
                    vmin -= 1.0
                    vmax += 1.0
            else:
                vmin, vmax = 0.0, 1.0
            v_range = max(1e-6, vmax - vmin)

            # Left label column
            painter.setPen(color)
            painter.setFont(hdr_font)
            painter.drawText(
                QRectF(12, y_top + 4, left_pad - 20, 18),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                name,
            )
            painter.setPen(muted)
            painter.setFont(mono)
            range_txt = '0 / 1' if kind == 'BOOL' else f'{vmin:.1f} .. {vmax:.1f}'
            painter.drawText(
                QRectF(12, y_top + 22, left_pad - 20, 16),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                range_txt,
            )

            # Plot each contiguous segment separately (NEVER bridge across segments or None values!)
            pen = QPen(color, 2.0)
            painter.setPen(pen)
            painter.save()
            painter.setClipRect(QRectF(left_pad, y_top, plot_w, lane_h))
            for seg in self._segments:
                path = QPainterPath()
                started = False
                prev_y = None
                for pt in seg:
                    raw_v = (pt.get('values') or {}).get(name)
                    if raw_v is None:
                        if started:
                            painter.drawPath(path)
                            path = QPainterPath()
                            started = False
                        continue
                    num_v = 1.0 if raw_v is True else (0.0 if raw_v is False else float(raw_v))
                    px = _x_for_t(float(pt['t_ms']))
                    py = inner_bot - ((num_v - vmin) / v_range) * inner_h
                    if not started:
                        path.moveTo(px, py)
                        started = True
                    else:
                        if kind == 'BOOL' and prev_y is not None:
                            path.lineTo(px, prev_y)
                        path.lineTo(px, py)
                    prev_y = py
                if started:
                    painter.drawPath(path)
            painter.restore()

        # Hover crosshair readout (strictly snaps to a real sample, shows gap if inside a gap!)
        if self._hover_x is not None and left_pad <= self._hover_x <= left_pad + plot_w:
            hover_t = v_start + ((self._hover_x - left_pad) / plot_w) * v_span
            painter.setPen(QPen(fg, 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(self._hover_x, top_pad), QPointF(self._hover_x, top_pad + plot_h))

            in_gap = next(
                (b for b in self.gap_bands() if b['t_start'] < hover_t < b['t_end']),
                None,
            )
            if in_gap is not None:
                tip = (
                    tr('Повреждённый банк (нет данных)')
                    if in_gap['kind'] == 'CORRUPTED_BANK_GAP'
                    else tr('Разрыв нумерации (без интерполяции)')
                )
            else:
                nearest = None
                best_dt = float('inf')
                for seg in self._segments:
                    for pt in seg:
                        dt = abs(float(pt['t_ms']) - hover_t)
                        if dt < best_dt:
                            best_dt = dt
                            nearest = pt
                if nearest is not None:
                    parts = [f"seq={nearest['seq']}", f"t={nearest['t_ms']:.0f}ms"]
                    for s in active_sigs[:4]:
                        val = (nearest.get('values') or {}).get(s['name'])
                        parts.append(f"{s['name']}={val}")
                    tip = ' · '.join(parts)
                else:
                    tip = ''
            if tip:
                painter.setFont(mono)
                painter.setPen(fg)
                painter.drawText(QRectF(left_pad + 4, 4, plot_w * 0.65, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, tip)


class ImportLiveRecordingDialog(QDialog):
    """Offline dialog to import CSV/JSONL recordings and/or raw SZL xyA0 buffers into an immutable snapshot."""

    def __init__(self, store_root: Path, projects: list[dict] | None = None, parent=None):
        super().__init__(parent)
        self.store_root = Path(store_root)
        self._projects = list(projects or ())
        self.imported_result: dict[str, Any] | None = None

        self.setObjectName('importLiveRecordingDialog')
        self.setWindowTitle(tr('Офлайн-импорт диагностики ПЛК (L0)'))
        self.setMinimumSize(640, 480)
        self.resize(680, 520)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        note = QLabel(
            tr('Полностью офлайн-импорт сохранённых записей временных рядов (CSV / JSONL) и буфера диагностики SZL xyA0 (.bin / .hex) без подключения к ПЛК и без STEP 7.')
        )
        note.setObjectName('muted')
        note.setWordWrap(True)
        root.addWidget(note)

        # Files card
        fcard = QFrame()
        fcard.setObjectName('card')
        fg = QGridLayout(fcard)
        fg.setContentsMargins(12, 10, 12, 10)
        fg.setSpacing(8)
        fg.setColumnStretch(1, 1)

        fg.addWidget(QLabel(tr('Временные ряды (CSV / JSONL):')), 0, 0)
        self.ts_edit = QLineEdit()
        self.ts_edit.setPlaceholderText(tr('Необязательно, если импортируется только SZL'))
        fg.addWidget(self.ts_edit, 0, 1)
        ts_btn = MotionButton(tr('Обзор…'))
        ts_btn.setObjectName('smallGhost')
        ts_btn.clicked.connect(self._browse_ts)
        fg.addWidget(ts_btn, 0, 2)

        fg.addWidget(QLabel(tr('Буфер SZL xyA0 (.bin / .hex):')), 1, 0)
        self.szl_edit = QLineEdit()
        self.szl_edit.setPlaceholderText(tr('Необязательно, если импортируются только графики'))
        fg.addWidget(self.szl_edit, 1, 1)
        szl_btn = MotionButton(tr('Обзор…'))
        szl_btn.setObjectName('smallGhost')
        szl_btn.clicked.connect(self._browse_szl)
        fg.addWidget(szl_btn, 1, 2)
        root.addWidget(fcard)

        # Explicit ControllerBinding card
        bcard = QFrame()
        bcard.setObjectName('card')
        bg = QGridLayout(bcard)
        bg.setContentsMargins(12, 10, 12, 10)
        bg.setSpacing(8)
        bg.setColumnStretch(1, 1)
        bg.setColumnStretch(3, 1)

        bg.addWidget(QLabel(tr('ID контроллера:')), 0, 0)
        self.ctrl_id_edit = QLineEdit('CPU_OFFLINE_01')
        bg.addWidget(self.ctrl_id_edit, 0, 1)

        bg.addWidget(QLabel(tr('Источник записи:')), 0, 2)
        self.source_combo = QComboBox()
        self.source_combo.addItem(tr('Импорт (IMPORT)'), 'IMPORT')
        self.source_combo.addItem(tr('Воспроизведение (REPLAY)'), 'REPLAY')
        self.source_combo.addItem(tr('Синтетика (SYNTHETIC)'), 'SYNTHETIC')
        bg.addWidget(self.source_combo, 0, 3)

        bg.addWidget(QLabel(tr('Модель CPU:')), 1, 0)
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText('CPU 315-2 PN/DP')
        bg.addWidget(self.model_edit, 1, 1)

        bg.addWidget(QLabel(tr('Серийный номер:')), 1, 2)
        self.serial_edit = QLineEdit()
        bg.addWidget(self.serial_edit, 1, 3)

        bg.addWidget(QLabel(tr('Станция:')), 2, 0)
        self.station_edit = QLineEdit()
        bg.addWidget(self.station_edit, 2, 1)

        bg.addWidget(QLabel(tr('Rack / Slot:')), 2, 2)
        rs_row = QHBoxLayout()
        self.rack_spin = QSpinBox()
        self.rack_spin.setRange(0, 32)
        self.slot_spin = QSpinBox()
        self.slot_spin.setRange(0, 32)
        self.slot_spin.setValue(2)
        rs_row.addWidget(self.rack_spin)
        rs_row.addWidget(self.slot_spin)
        bg.addLayout(rs_row, 2, 3)

        bg.addWidget(QLabel(tr('Project Pack (опц.):')), 3, 0)
        self.pack_combo = QComboBox()
        self.pack_combo.addItem(tr('Без привязки к Project Pack'), '')
        for p in self._projects:
            pid = str(p.get('project_pack_id') or '')
            self.pack_combo.addItem(str(p.get('display_name') or pid), pid)
        bg.addWidget(self.pack_combo, 3, 1, 1, 3)

        bg.addWidget(QLabel(tr('Часы CPU (опц.):')), 4, 0)
        self.cpu_clock_edit = QLineEdit()
        self.cpu_clock_edit.setPlaceholderText('2026-12-30T08:14:00Z')
        bg.addWidget(self.cpu_clock_edit, 4, 1)

        bg.addWidget(QLabel(tr('Название снимка:')), 4, 2)
        self.label_edit = QLineEdit()
        bg.addWidget(self.label_edit, 4, 3)
        root.addWidget(bcard)

        root.addStretch()

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = MotionButton(tr('Отмена'))
        cancel_btn.clicked.connect(self.reject)
        ok_btn = MotionButton(tr('Импортировать снимок'))
        ok_btn.setObjectName('primaryButton')
        ok_btn.clicked.connect(self._do_import)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        root.addLayout(btns)

    def _browse_ts(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr('Выберите файл временных рядов'), '', 'CSV / JSONL (*.csv *.jsonl *.ndjson);;All (*.*)'
        )
        if path:
            self.ts_edit.setText(path)

    def _browse_szl(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr('Выберите файл буфера SZL xyA0'), '', 'SZL Binary / Hex (*.bin *.szl *.hex *.txt);;All (*.*)'
        )
        if path:
            self.szl_edit.setText(path)

    def _do_import(self) -> None:
        ts_path = self.ts_edit.text().strip() or None
        szl_path = self.szl_edit.text().strip() or None
        if not ts_path and not szl_path:
            QMessageBox.warning(
                self,
                tr('Офлайн-импорт диагностики ПЛК (L0)'),
                tr('Выберите хотя бы один файл: временные ряды (CSV / JSONL) или буфер SZL xyA0.'),
            )
            return
        pack_id = str(self.pack_combo.currentData() or '')
        station_txt = self.station_edit.text().strip()
        binding = {
            'controller_id': self.ctrl_id_edit.text().strip() or 'CPU_OFFLINE_01',
            'project_pack_id': pack_id,
            'station_id': station_txt or ('station_0' if pack_id else ''),
            'program_instance_id': 'program_0' if pack_id else '',
            'model': self.model_edit.text().strip(),
            'serial_number': self.serial_edit.text().strip(),
            'station_name': station_txt,
            'rack': int(self.rack_spin.value()),
            'slot': int(self.slot_spin.value()),
        }
        try:
            self.imported_result = live_snapshots.import_offline_recording(
                self.store_root,
                timeseries_path=ts_path,
                szl_path=szl_path,
                binding=binding,
                label=self.label_edit.text().strip(),
                source=str(self.source_combo.currentData() or 'IMPORT'),
                cpu_clock=self.cpu_clock_edit.text().strip() or None,
            )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('Офлайн-импорт диагностики ПЛК (L0)'), str(exc))
            return
        self.accept()


class LiveDiagnosticsView(QWidget):
    """Stage L0 offline PLC diagnostics explorer (immutable snapshots, uninterpolated charts, SZL xyA0)."""

    def __init__(self, workspace: Path, tasks, *, store_root_provider=None, projects_provider=None, parent=None):
        super().__init__(parent)
        self.workspace = Path(workspace).resolve()
        self.tasks = tasks
        self._store_root_provider = store_root_provider
        self._projects_provider = projects_provider
        self._snapshots: list[dict[str, Any]] = []
        self._current_report: dict[str, Any] | None = None
        self._signal_checks: dict[str, QCheckBox] = {}
        self._load_gen = 0

        self.setObjectName('liveDiagnosticsView')
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # Compact offline action bar
        top_bar = QFrame()
        top_bar.setObjectName('kitStorageBar')
        trow = QHBoxLayout(top_bar)
        trow.setContentsMargins(10, 6, 10, 6)
        trow.setSpacing(8)

        offline_pill = QLabel(tr('Офлайн · L0'))
        offline_pill.setObjectName('statusPill')
        offline_pill.setProperty('tone', 'ready')
        offline_pill.setToolTip(tr('Полностью автономный режим без сетевого обмена с ПЛК и без STEP 7.'))
        trow.addWidget(offline_pill)

        self.import_file_btn = MotionButton(tr('Импорт записи / SZL…'))
        self.import_file_btn.setObjectName('primaryButton')
        self.import_file_btn.clicked.connect(self.open_import_dialog)
        trow.addWidget(self.import_file_btn)

        self.import_folder_btn = MotionButton(tr('Импорт папки снимка…'))
        self.import_folder_btn.setObjectName('kitSecondaryButton')
        self.import_folder_btn.clicked.connect(self.import_snapshot_folder)
        trow.addWidget(self.import_folder_btn)

        self.demo_btn = MotionButton(tr('Учебный снимок'))
        self.demo_btn.setObjectName('smallGhost')
        self.demo_btn.setToolTip(tr('Создать синтетический офлайн-снимок с графиками, разрывом и буфером SZL xyA0'))
        self.demo_btn.clicked.connect(self.create_demo_snapshot)
        trow.addWidget(self.demo_btn)

        trow.addStretch()

        self.refresh_btn = MotionButton(tr('Обновить'))
        self.refresh_btn.setObjectName('smallGhost')
        self.refresh_btn.clicked.connect(self.refresh)
        trow.addWidget(self.refresh_btn)
        root.addWidget(top_bar)

        # Master-Detail splitter: snapshots list | provenance + charts + SZL
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        left_wrap = QWidget()
        ll = QVBoxLayout(left_wrap)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(6)
        self.list_caption = QLabel(tr('Сохранённые офлайн-снимки'))
        self.list_caption.setObjectName('backupSectionCaption')
        ll.addWidget(self.list_caption)

        self.snapshot_table = QTableWidget(0, 3, self)
        self.snapshot_table.setObjectName('liveSnapshotTable')
        self.snapshot_table.setHorizontalHeaderLabels([tr('Контроллер / снимок'), tr('Источник'), 'UTC'])
        self.snapshot_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.snapshot_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.snapshot_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.snapshot_table.setShowGrid(False)
        self.snapshot_table.verticalHeader().hide()
        self.snapshot_table.verticalHeader().setDefaultSectionSize(34)
        shdr = self.snapshot_table.horizontalHeader()
        shdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        shdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        shdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.snapshot_table.currentCellChanged.connect(self._on_snapshot_row_changed)
        ll.addWidget(self.snapshot_table, 1)
        left_wrap.setMinimumWidth(320)
        self.splitter.addWidget(left_wrap)

        right_wrap = QWidget()
        rl = QVBoxLayout(right_wrap)
        rl.setContentsMargins(6, 0, 0, 0)
        rl.setSpacing(8)

        # Provenance & binding summary card
        self.meta_card = QFrame()
        self.meta_card.setObjectName('card')
        ml = QVBoxLayout(self.meta_card)
        ml.setContentsMargins(12, 8, 12, 8)
        ml.setSpacing(4)

        top_meta = QHBoxLayout()
        self.snap_title = QLabel(tr('Выберите или импортируйте офлайн-снимок ПЛК'))
        self.snap_title.setObjectName('backupInspectorTitle')
        top_meta.addWidget(self.snap_title, 1)
        self.source_pill = QLabel('—')
        self.source_pill.setObjectName('statusPill')
        self.source_pill.setProperty('tone', 'neutral')
        top_meta.addWidget(self.source_pill)
        self.binding_pill = QLabel('—')
        self.binding_pill.setObjectName('statusPill')
        self.binding_pill.setProperty('tone', 'neutral')
        top_meta.addWidget(self.binding_pill)
        ml.addLayout(top_meta)

        self.meta_detail = QLabel(
            tr('Импортируйте CSV/JSONL временные ряды, сырой буфер SZL xyA0 или готовую папку снимка factory-live-snapshot-v1.')
        )
        self.meta_detail.setObjectName('muted')
        self.meta_detail.setWordWrap(True)
        ml.addWidget(self.meta_detail)
        rl.addWidget(self.meta_card)

        # Explicit separate warning banners for corruption vs gaps (Acceptance L01 / L02)
        self.corruption_banner = QLabel('')
        self.corruption_banner.setObjectName('notice')
        self.corruption_banner.setWordWrap(True)
        self.corruption_banner.hide()
        rl.addWidget(self.corruption_banner)

        self.gap_banner = QLabel('')
        self.gap_banner.setObjectName('notice')
        self.gap_banner.setWordWrap(True)
        self.gap_banner.hide()
        rl.addWidget(self.gap_banner)

        # Tabs: Time-Series Charts | SZL xyA0 Diagnostic Buffer
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_timeseries_tab(), tr('Графики временных рядов'))
        self.tabs.addTab(self._build_szl_tab(), tr('Диагностический буфер SZL (xyA0)'))
        rl.addWidget(self.tabs, 1)

        self.splitter.addWidget(right_wrap)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setSizes([350, 860])
        root.addWidget(self.splitter, 1)

    def _resolve_store_root(self) -> Path:
        if callable(self._store_root_provider):
            cand = self._store_root_provider()
            if cand:
                return Path(cand).resolve()
        return (self.workspace / 'state' / 'live_store').resolve()

    def _build_timeseries_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self.signal_bar_host = QWidget()
        self.signal_bar = QHBoxLayout(self.signal_bar_host)
        self.signal_bar.setContentsMargins(0, 0, 0, 0)
        self.signal_bar.setSpacing(8)
        sig_scroll = QScrollArea()
        sig_scroll.setWidgetResizable(True)
        sig_scroll.setFrameShape(QFrame.Shape.NoFrame)
        sig_scroll.setFixedHeight(32)
        sig_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sig_scroll.setWidget(self.signal_bar_host)
        ctrl.addWidget(sig_scroll, 1)

        for lbl, slot in (
            ('←', lambda: self.chart.pan_by(-1)),
            ('→', lambda: self.chart.pan_by(1)),
            ('-', lambda: self.chart.zoom_out()),
            ('+', lambda: self.chart.zoom_in()),
            (tr('Сброс'), lambda: self.chart.reset_view()),
        ):
            btn = QPushButton(lbl)
            btn.setObjectName('backupSegBtn')
            btn.clicked.connect(slot)
            ctrl.addWidget(btn)
        layout.addLayout(ctrl)

        self.chart = TimeSeriesChartWidget(page)
        layout.addWidget(self.chart, 1)

        self.ts_footer = QLabel('')
        self.ts_footer.setObjectName('muted')
        self.ts_footer.setWordWrap(True)
        layout.addWidget(self.ts_footer)
        return page

    def _build_szl_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        self.szl_header_label = QLabel(tr('Буфер SZL xyA0 в выбранном снимке отсутствует.'))
        self.szl_header_label.setObjectName('muted')
        self.szl_header_label.setWordWrap(True)
        layout.addWidget(self.szl_header_label)

        self.szl_search = QLineEdit()
        self.szl_search.setPlaceholderText(tr('Фильтр событий SZL по коду (0x...), классу или описанию…'))
        self.szl_search.setClearButtonEnabled(True)
        self.szl_search.textChanged.connect(self._filter_szl_table)
        layout.addWidget(self.szl_search)

        self.szl_table = QTableWidget(0, 6, page)
        self.szl_table.setObjectName('liveSzlTable')
        self.szl_table.setHorizontalHeaderLabels([
            '#',
            tr('Код события'),
            tr('Время S7 (BCD)'),
            tr('Описание'),
            'Info 1 / 2 / 3',
            tr('Сырые байты (20 Б)'),
        ])
        self.szl_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.szl_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.szl_table.setShowGrid(False)
        self.szl_table.verticalHeader().hide()
        self.szl_table.verticalHeader().setDefaultSectionSize(30)
        hdr = self.szl_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.szl_table.setColumnWidth(4, 145)
        self.szl_table.setColumnWidth(5, 130)
        layout.addWidget(self.szl_table, 1)
        return page

    @staticmethod
    def _set_pill(pill: QLabel, text: str, tone: str) -> None:
        pill.setText(text)
        if pill.property('tone') != tone:
            pill.setProperty('tone', tone)
            style = pill.style()
            if style is not None:
                style.unpolish(pill)
                style.polish(pill)

    def refresh(self, select_dir: str | None = None) -> None:
        store = self._resolve_store_root()
        self._snapshots = live_snapshots.list_live_snapshots(store)
        with QSignalBlocker(self.snapshot_table):
            self.snapshot_table.setRowCount(len(self._snapshots))
            target_row = 0
            for idx, item in enumerate(self._snapshots):
                name_txt = f"{item['label']} ({item['controller_id']})"
                src_lbl = tr(_SOURCE_LABELS.get(item['source'], (item['source'], 'neutral'))[0])
                full_utc = str(item.get('pc_utc') or '')[:19].replace('T', ' ')
                short_utc = full_utc[5:16] if len(full_utc) >= 16 and full_utc[4] == '-' else full_utc
                it0 = QTableWidgetItem(name_txt)
                it0.setData(Qt.ItemDataRole.UserRole, item['snapshot_dir'])
                it0.setToolTip(f"{name_txt}\n{full_utc}\n{item['snapshot_dir']}")
                it2 = QTableWidgetItem(short_utc)
                it2.setToolTip(full_utc)
                self.snapshot_table.setItem(idx, 0, it0)
                self.snapshot_table.setItem(idx, 1, QTableWidgetItem(src_lbl))
                self.snapshot_table.setItem(idx, 2, it2)
                if select_dir and Path(item['snapshot_dir']).resolve() == Path(select_dir).resolve():
                    target_row = idx
        if self._snapshots:
            self.snapshot_table.selectRow(target_row)
            self._load_snapshot_dir(self._snapshots[target_row]['snapshot_dir'])
        else:
            self._current_report = None
            self.chart.set_data(None)
            self.szl_table.setRowCount(0)
            self.corruption_banner.hide()
            self.gap_banner.hide()

    def _on_snapshot_row_changed(self, row: int, _col: int, _prev_r: int, _prev_c: int) -> None:
        if 0 <= row < self.snapshot_table.rowCount():
            item = self.snapshot_table.item(row, 0)
            if item is not None:
                sdir = item.data(Qt.ItemDataRole.UserRole)
                if sdir:
                    self._load_snapshot_dir(str(sdir))

    def _load_snapshot_dir(self, snapshot_dir: str) -> None:
        self._load_gen += 1
        gen = self._load_gen

        def _work():
            return live_snapshots.inspect_live_snapshot(snapshot_dir)

        def _done(report: dict[str, Any]):
            if gen != self._load_gen:
                return
            self._render_report(report)

        def _fail(err: str):
            if gen != self._load_gen:
                return
            self.corruption_banner.setText(tr('Ошибка чтения снимка: {error}').format(error=str(err)))
            self.corruption_banner.show()

        self.tasks.start(_work, _done, _fail)

    def _render_report(self, report: dict[str, Any]) -> None:
        self._current_report = report
        m = report['manifest']
        b = m.get('binding') or {}
        ts = report['timeseries']
        szl = report['szl']

        self.snap_title.setText(f"{m.get('label') or m['controller_id']} · {m['snapshot_id']}")
        src_lbl, src_tone = _SOURCE_LABELS.get(m.get('source', 'IMPORT'), (m.get('source', ''), 'neutral'))
        self._set_pill(self.source_pill, tr(src_lbl), src_tone)
        bind_lbl, bind_tone = _BINDING_LABELS.get(b.get('binding_status', 'UNBOUND'), ('—', 'neutral'))
        self._set_pill(self.binding_pill, tr(bind_lbl), bind_tone)

        rack_slot = f"Rack {b['rack']} / Slot {b['slot']}" if b.get('rack') is not None and b.get('slot') is not None else '—'
        cpu_clk = m.get('cpu_clock') or tr('не зафиксированы')
        meta_parts = [
            f"CPU: {b.get('model') or '—'} ({b.get('serial_number') or '—'}, {rack_slot})",
            f"{tr('Время ПК (UTC)')}: {m.get('pc_utc') or '—'}",
            f"{tr('Часы CPU')}: {cpu_clk}",
            f"{tr('Декодер')}: {m.get('decoder_version') or '—'}",
        ]
        self.meta_detail.setText('  ·  '.join(meta_parts))

        # Separate corruption banner vs gap banner (Acceptance L01 / L02)
        corrupt_msgs: list[str] = [iss['message'] for iss in report.get('issues') or ()]
        if szl.get('decoded') and szl['decoded'].get('defects'):
            for d in szl['decoded']['defects']:
                corrupt_msgs.append(d['message'])
        if corrupt_msgs:
            self.corruption_banner.setText(tr('Обнаружены повреждения / дефекты: ') + ' | '.join(corrupt_msgs))
            self.corruption_banner.show()
        else:
            self.corruption_banner.hide()

        gaps = ts.get('gaps') or []
        if gaps:
            seq_gaps = sum(1 for g in gaps if g['kind'] != 'CORRUPTED_BANK_GAP')
            bank_gaps = sum(1 for g in gaps if g['kind'] == 'CORRUPTED_BANK_GAP')
            self.gap_banner.setText(
                tr('Обнаружены разрывы данных (пропуски не интерполируются): разрывов нумерации — {seq_gaps}, пропусков из-за повреждённых банков — {bank_gaps}.').format(
                    seq_gaps=seq_gaps, bank_gaps=bank_gaps
                )
            )
            self.gap_banner.show()
        else:
            self.gap_banner.hide()

        # Rebuild signal checkboxes
        while self.signal_bar.count():
            item = self.signal_bar.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._signal_checks.clear()
        for sig in ts.get('signals') or ():
            name = sig['name']
            cb = QCheckBox(name)
            cb.setChecked(True)
            cb.toggled.connect(lambda checked, sname=name: self.chart.set_signal_visible(sname, checked))
            self._signal_checks[name] = cb
            self.signal_bar.addWidget(cb)
        self.signal_bar.addStretch()

        self.chart.set_data(ts)
        if ts.get('available'):
            self.ts_footer.setText(
                tr('Банков проверено: {valid} из {total} · Точек: {samples} · Непрерывных сегментов: {segs} · Разрывов: {gaps}').format(
                    valid=ts['banks_valid'],
                    total=ts['banks_total'],
                    samples=len(ts['samples']),
                    segs=len(ts['segments']),
                    gaps=len(gaps),
                )
            )
        else:
            self.ts_footer.setText(tr('В выбранном снимке отсутствуют записи временных рядов.'))

        # Populate SZL xyA0 table
        decoded = szl.get('decoded')
        if decoded:
            hdr = decoded['header']
            self.szl_header_label.setText(
                tr('SZL {szl_id} ({framing}) · Объявлено записей: {decl} · Декодировано: {dec} · Неизвестных кодов: {unk} · Целостность: {integrity} · SHA-256: {sha}').format(
                    szl_id=hdr.get('szl_id_hex') or 'RAW',
                    framing=hdr.get('framing') or '—',
                    decl=decoded['declared_count'],
                    dec=decoded['decoded_count'],
                    unk=decoded['unknown_event_count'],
                    integrity=decoded['integrity'],
                    sha=decoded['raw_sha256'][:16] + '…',
                )
            )
            evs = decoded.get('events') or []
            self.szl_table.setRowCount(len(evs))
            for r_idx, ev in enumerate(evs):
                self.szl_table.setItem(r_idx, 0, QTableWidgetItem(str(ev['index'])))
                self.szl_table.setItem(r_idx, 1, QTableWidgetItem(ev['event_id_hex']))
                ts_txt = ev['timestamp_iso'] if ev['timestamp_valid'] else f"! {ev['timestamp_issue']} ({ev['timestamp_raw_hex']})"
                self.szl_table.setItem(r_idx, 2, QTableWidgetItem(ts_txt))
                desc = ev['summary']
                if ev.get('direction'):
                    desc += f" [{ev['direction']}]"
                desc_item = QTableWidgetItem(desc)
                desc_item.setToolTip(desc)
                info_txt = f"{ev['info1_hex']} / {ev['info2_hex']} / {ev['info3_hex']}"
                info_item = QTableWidgetItem(info_txt)
                info_item.setToolTip(info_txt)
                raw_item = QTableWidgetItem(ev['raw_hex'])
                raw_item.setToolTip(ev['raw_hex'])
                self.szl_table.setItem(r_idx, 3, desc_item)
                self.szl_table.setItem(r_idx, 4, info_item)
                self.szl_table.setItem(r_idx, 5, raw_item)
        else:
            self.szl_header_label.setText(tr('Буфер SZL xyA0 в выбранном снимке отсутствует.'))
            self.szl_table.setRowCount(0)
        self._filter_szl_table()

    def _filter_szl_table(self) -> None:
        q = self.szl_search.text().strip().casefold()
        for r in range(self.szl_table.rowCount()):
            if not q:
                self.szl_table.setRowHidden(r, False)
                continue
            hit = any(
                q in (self.szl_table.item(r, c).text().casefold() if self.szl_table.item(r, c) else '')
                for c in range(self.szl_table.columnCount())
            )
            self.szl_table.setRowHidden(r, not hit)

    def open_import_dialog(self) -> None:
        projects = list(self._projects_provider()) if callable(self._projects_provider) else []
        dlg = ImportLiveRecordingDialog(self._resolve_store_root(), projects=projects, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.imported_result:
            self.refresh(select_dir=dlg.imported_result['snapshot_dir'])

    def import_snapshot_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr('Выберите папку снимка factory-live-snapshot-v1'))
        if not folder:
            return
        try:
            report = live_snapshots.import_snapshot_folder(self._resolve_store_root(), folder, allow_corrupted=True)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('Импорт папки снимка…'), str(exc))
            return
        self.refresh(select_dir=report['snapshot_dir'])

    def create_demo_snapshot(self) -> None:
        try:
            res = live_snapshots.create_synthetic_demo_snapshot(self._resolve_store_root())
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('Учебный снимок'), str(exc))
            return
        self.refresh(select_dir=res['snapshot_dir'])

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
            QEvent.Type.ApplicationPaletteChange,
        ) and hasattr(self, 'chart'):
            self.chart.update()
