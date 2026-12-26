"""UX 07.1 unit tests: unified theme tokens, contrast, QSS scale, and status pills.

Uses strictly synthetic captions and offscreen Qt rendering; no Siemens runtime
or workspace data is required.
"""
import os
import re
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import qt_cleanup  # noqa: F401 - ensures clean Qt teardown in test runner
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QTableView, QVBoxLayout, QWidget

from factory_desktop.ui.theme import (
    FONT_MONO,
    FONT_UI,
    RADII,
    RADIUS_CARD,
    RADIUS_CONTROL,
    RADIUS_PILL,
    STATUS_TONES,
    normalize_status_tone,
    palette,
    status_pill_tokens,
    stylesheet,
)
from factory_desktop.ui.ui_kit import paint_status_pill


LEGACY_PALETTE_KEYS = frozenset({
    'accent', 'accent_hover', 'accent_alt',
    'jobs_progress_active', 'jobs_progress_scan',
    'bg', 'side', 'panel', 'button', 'fg', 'secondary', 'muted',
    'line', 'soft', 'alt', 'selected', 'hover', 'nav_selected', 'nav_hover',
    'header', 'focus', 'statusbar', 'ready', 'partial', 'unknown', 'blocked',
    'check', 'component', 'contrast',
    'kit_bg', 'kit_panel', 'kit_card', 'kit_line', 'kit_icon_bg', 'kit_icon',
    'kit_text', 'kit_secondary', 'kit_partial', 'kit_safe_bg', 'kit_error',
    'kit_action', 'kit_track',
    'check_bg', 'jobs_active', 'jobs_selected', 'jobs_selected_border',
    'primary_bg', 'primary_fg', 'primary_hover', 'primary_pressed',
    'primary_focus', 'primary_disabled_fg',
})

HEX_COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')


def relative_luminance(hex_color):
    """Return WCAG 2.1 relative luminance for a ``#RRGGBB`` hex color."""
    channels = [int(hex_color[i:i + 2], 16) / 255.0 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
    return sum(weight * val for weight, val in zip((0.2126, 0.7152, 0.0722), linear))


def contrast_ratio(color_a, color_b):
    """Return WCAG 2.1 contrast ratio (>= 1.0) between two ``#RRGGBB`` colors."""
    low, high = sorted((relative_luminance(color_a), relative_luminance(color_b)))
    return (high + 0.05) / (low + 0.05)


class ThemePaletteTokensTests(unittest.TestCase):
    """Verify backward-compatible keys, consolidated kit_* aliases, and contrast."""

    def test_all_legacy_and_pill_keys_exist_as_valid_hex_in_both_themes(self):
        for theme in ('dark', 'light'):
            colors = palette(theme)
            with self.subTest(theme=theme):
                missing = LEGACY_PALETTE_KEYS - set(colors)
                self.assertEqual(missing, set())
                self.assertIn('running', colors)
                for tone in STATUS_TONES:
                    for part in ('bg', 'fg', 'border'):
                        self.assertIn(f'pill_{tone}_{part}', colors)
                for key, value in colors.items():
                    self.assertRegex(value, HEX_COLOR_RE, f'{theme}.{key}={value!r}')
        self.assertEqual(palette('unknown-theme'), palette('light'))

    def test_kit_tokens_consolidate_onto_base_palette_in_both_themes(self):
        alias_pairs = (
            ('kit_bg', 'bg'),
            ('kit_panel', 'panel'),
            ('kit_card', 'button'),
            ('kit_line', 'line'),
            ('kit_icon_bg', 'selected'),
            ('kit_text', 'fg'),
            ('kit_secondary', 'secondary'),
            ('kit_partial', 'partial'),
            ('kit_error', 'blocked'),
            ('kit_track', 'line'),
        )
        for theme in ('dark', 'light'):
            colors = palette(theme)
            for kit_key, base_key in alias_pairs:
                with self.subTest(theme=theme, kit_key=kit_key, base_key=base_key):
                    self.assertEqual(colors[kit_key], colors[base_key])

    def test_status_pills_and_core_text_meet_wcag_aa_contrast(self):
        for theme in ('dark', 'light'):
            colors = palette(theme)
            for surface in ('panel', 'button'):
                for ink in ('fg', 'secondary'):
                    with self.subTest(theme=theme, surface=surface, ink=ink):
                        self.assertGreaterEqual(contrast_ratio(colors[surface], colors[ink]), 4.5)
            for tone in STATUS_TONES:
                tokens = status_pill_tokens(tone, colors)
                with self.subTest(theme=theme, tone=tone):
                    self.assertGreaterEqual(contrast_ratio(tokens['bg'], tokens['fg']), 4.5)
                    self.assertNotEqual(tokens['bg'].lower(), tokens['border'].lower())

    def test_tone_normalization_and_token_fallbacks(self):
        self.assertEqual(normalize_status_tone('READY'), 'ready')
        self.assertEqual(normalize_status_tone('primary'), 'ready')
        self.assertEqual(normalize_status_tone('warning'), 'partial')
        self.assertEqual(normalize_status_tone('blocked'), 'error')
        self.assertEqual(normalize_status_tone('active'), 'running')
        self.assertEqual(normalize_status_tone('unknown'), 'neutral')
        self.assertEqual(normalize_status_tone(None), 'neutral')
        self.assertEqual(normalize_status_tone('unrecognized-tone'), 'neutral')

        dark_ready = status_pill_tokens('ready', 'dark')
        light_ready = status_pill_tokens('ready', 'light')
        self.assertNotEqual(dark_ready['bg'], light_ready['bg'])
        self.assertEqual(status_pill_tokens('error', {}), status_pill_tokens('error', 'dark'))


class ThemeStylesheetTests(unittest.TestCase):
    """Verify unified typography, harmonized radius scale, and QSS pill rules."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_typography_and_radius_scale_are_harmonized(self):
        self.assertEqual(RADII, {'control': 6, 'card': 8, 'pill': 9})
        for theme in ('dark', 'light'):
            qss = stylesheet(theme)
            colors = palette(theme)
            with self.subTest(theme=theme):
                self.assertIn(f'font-family:{FONT_UI}; font-size:13px;', qss)
                self.assertIn('QTableView,QTreeView {font-size:12px;}', qss)
                self.assertIn(f'font-family:{FONT_MONO};', qss)
                self.assertNotIn('font-family:Arial;', qss)
                self.assertNotIn('font-family:Consolas,Arial;', qss)
                self.assertIn(f'border-radius:{RADIUS_CONTROL}px;', qss)
                self.assertIn(f'border-radius:{RADIUS_CARD}px;', qss)
                self.assertIn(f'border-radius:{RADIUS_PILL}px;', qss)
                for stray in ('border-radius:10px', 'border-radius:12px', 'border-radius:14px'):
                    self.assertNotIn(stray, qss)
                for tone in STATUS_TONES:
                    self.assertIn(f'QLabel#statusPill[tone="{tone}"]', qss)
                    self.assertIn(f'background:{colors[f"pill_{tone}_bg"]}', qss)
                    self.assertIn(f'color:{colors[f"pill_{tone}_fg"]}', qss)

    def test_qt_resolves_fonts_and_status_pill_inside_card_in_both_themes(self):
        for theme in ('dark', 'light'):
            colors = palette(theme)
            host = QWidget()
            self.addCleanup(host.close)
            layout = QVBoxLayout(host)
            card = QFrame(host)
            card.setObjectName('card')
            card_layout = QVBoxLayout(card)
            pill = QLabel('Выполняется', card)
            pill.setObjectName('statusPill')
            pill.setProperty('tone', 'running')
            pill.setFixedSize(110, 22)
            button = QPushButton('Проверить', card)
            table = QTableView(card)
            mono = QLabel('synthetic/path/project.ap17', card)
            mono.setProperty('mono', True)
            for child in (pill, button, table, mono):
                card_layout.addWidget(child)
            layout.addWidget(card)
            host.setStyleSheet(stylesheet(theme))
            host.resize(320, 220)
            host.show()
            self.app.processEvents()

            with self.subTest(theme=theme):
                self.assertEqual(host.font().family(), 'Segoe UI')
                self.assertEqual(host.font().pixelSize(), 13)
                self.assertEqual(button.font().pixelSize(), 12)
                self.assertEqual(table.font().pixelSize(), 12)
                self.assertEqual(mono.font().family(), 'Consolas')
                # Ensure panel-scoped transparent QLabel rules do not erase pill fill.
                grabbed = pill.grab().toImage()
                sample = grabbed.pixelColor(4, grabbed.height() // 2)
                self.assertEqual(sample.name().lower(), colors['pill_running_bg'].lower())


class PaintStatusPillTests(unittest.TestCase):
    """Verify QPainter status pill rendering across tones, themes, and edge cases."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _render_canvas(self, bg_hex, width=220, height=44):
        image = QImage(width, height, QImage.Format.Format_ARGB32)
        image.fill(QColor(bg_hex))
        return image

    def test_paints_all_five_tones_with_theme_tokens_in_dark_and_light(self):
        captions = {
            'ready': 'Готов',
            'partial': 'Частично',
            'error': 'Ошибка',
            'running': 'Выполняется',
            'neutral': 'Ожидание',
        }
        for theme in ('dark', 'light'):
            colors = palette(theme)
            seen_fills = set()
            for tone in STATUS_TONES:
                with self.subTest(theme=theme, tone=tone):
                    image = self._render_canvas(colors['panel'])
                    cell = QRect(12, 8, 190, 28)
                    painter = QPainter(image)
                    try:
                        drawn = paint_status_pill(painter, cell, captions[tone], tone, colors)
                    finally:
                        painter.end()

                    self.assertFalse(drawn.isEmpty())
                    self.assertTrue(QRectF(cell).contains(drawn))
                    self.assertAlmostEqual(drawn.height(), 20.0, places=1)

                    expected_bg = QColor(colors[f'pill_{tone}_bg']).name().lower()
                    seen_fills.add(expected_bg)
                    # Interior padding point (left + 4px, vertical center) must show pill fill.
                    interior = image.pixelColor(int(drawn.left()) + 4, int(drawn.center().y()))
                    self.assertEqual(interior.name().lower(), expected_bg)

                    # Pixels outside the pill must remain the untouched cell background.
                    outside = image.pixelColor(2, 2)
                    self.assertEqual(outside.name().lower(), colors['panel'].lower())
            self.assertEqual(len(seen_fills), len(STATUS_TONES))

    def test_preserves_painter_state_and_supports_dot_and_alignment(self):
        colors = palette('dark')
        image = self._render_canvas(colors['panel'], width=260, height=48)
        cell = QRect(10, 6, 240, 36)
        original_pen = QPen(QColor('#123456'), 2.5)
        original_brush = QColor('#654321')
        original_font = QFont('Consolas')
        original_font.setPixelSize(16)

        painter = QPainter(image)
        try:
            painter.setPen(original_pen)
            painter.setBrush(original_brush)
            painter.setFont(original_font)
            no_dot = paint_status_pill(painter, cell, 'Активен', 'running', colors, align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            with_dot = paint_status_pill(painter, cell, 'Активен', 'running', colors, show_dot=True, align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.assertEqual(painter.pen().color().name().lower(), '#123456')
            self.assertAlmostEqual(painter.pen().widthF(), 2.5, places=2)
            self.assertEqual(painter.brush().color().name().lower(), '#654321')
            self.assertEqual(painter.font().pixelSize(), 16)
        finally:
            painter.end()

        self.assertGreater(with_dot.width(), no_dot.width())
        self.assertAlmostEqual(no_dot.left(), QRectF(cell).left(), places=1)
        self.assertAlmostEqual(with_dot.right(), QRectF(cell).right(), places=1)
        self.assertTrue(QRectF(cell).contains(with_dot))
        # Dot center (left + padding_x + 3px) renders in the pill foreground ink.
        dot_pixel = image.pixelColor(int(with_dot.left()) + 11, int(with_dot.center().y()))
        self.assertEqual(dot_pixel.name().lower(), colors['pill_running_fg'].lower())

    def test_clamps_width_height_and_skips_empty_inputs(self):
        colors = palette('light')
        image = self._render_canvas(colors['panel'], width=120, height=32)
        painter = QPainter(image)
        try:
            empty_text = paint_status_pill(painter, QRect(4, 4, 100, 24), '   ', 'ready', colors)
            empty_rect = paint_status_pill(painter, QRect(4, 4, 0, 24), 'Готов', 'ready', colors)
            self.assertTrue(empty_text.isEmpty())
            self.assertTrue(empty_rect.isEmpty())

            narrow = QRect(6, 4, 52, 14)
            clamped = paint_status_pill(
                painter,
                narrow,
                'Очень длинный синтетический статус проверки',
                'partial',
                'light',
                max_width=48,
            )
            self.assertFalse(clamped.isEmpty())
            self.assertLessEqual(clamped.width(), 48.0)
            self.assertLessEqual(clamped.height(), 14.0)
            self.assertTrue(QRectF(narrow).contains(clamped))
        finally:
            painter.end()


if __name__ == '__main__':
    unittest.main()
