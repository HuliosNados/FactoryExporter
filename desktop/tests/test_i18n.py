"""Comprehensive tests for 5-language i18n engine, locale catalogs, and MainWindow switching."""
from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup  # noqa: F401
from PySide6.QtWidgets import QApplication

from factory_desktop.i18n import (
    LANGUAGE_CODES,
    LANGUAGE_SHORT,
    SUPPORTED_LANGUAGES,
    current_language,
    detect_system_language,
    init_language,
    install_qt_i18n,
    normalize_language,
    reload_catalogs,
    set_language,
    tr,
    tr_plc_lang,
)
from factory_desktop.ui.window import MainWindow
from tools.public_distribution import PRIVATE_PATTERNS

LOCALES_DIR = Path(__file__).resolve().parents[1] / 'factory_desktop' / 'locales'
CYRILLIC_RE = re.compile(r'[А-Яа-яЁё]')
BRACE_RE = re.compile(r'\{[^{}]*\}')


class I18nCatalogTests(unittest.TestCase):
    def tearDown(self):
        set_language('ru')

    def test_locale_catalogs_complete_and_clean(self):
        self.assertEqual(LANGUAGE_CODES, ('ru', 'en', 'de', 'zh', 'es'))
        self.assertEqual(len(SUPPORTED_LANGUAGES), 5)

        catalogs = {}
        for code in LANGUAGE_CODES:
            path = LOCALES_DIR / f'{code}.json'
            self.assertTrue(path.is_file(), f'Missing locale catalog: {path}')
            raw = path.read_text(encoding='utf-8-sig')
            for pattern in PRIVATE_PATTERNS:
                self.assertIsNone(pattern.search(raw), f'Private pattern matched in {path.name}')
            data = json.loads(raw)
            self.assertIsInstance(data, dict)
            catalogs[code] = data

        base_keys = set(catalogs['en'])
        self.assertGreaterEqual(len(base_keys), 2600)
        for code in ('en', 'de', 'zh', 'es'):
            self.assertEqual(set(catalogs[code]), base_keys, f'Key mismatch in {code}.json')
            for key, value in catalogs[code].items():
                self.assertIsNone(
                    CYRILLIC_RE.search(value),
                    f'Cyrillic leak in {code}.json: {key!r} -> {value!r}',
                )
                self.assertNotIn(
                    'copilot',
                    value.lower(),
                    f'Legacy Copilot term in {code}.json: {key!r} -> {value!r}',
                )
                self.assertEqual(
                    sorted(BRACE_RE.findall(key)),
                    sorted(BRACE_RE.findall(value)),
                    f'Placeholder mismatch in {code}.json: {key!r} -> {value!r}',
                )

    def test_patterns_json_valid_and_format_safe(self):
        path = LOCALES_DIR / 'patterns.json'
        self.assertTrue(path.is_file())
        raw = path.read_text(encoding='utf-8-sig')
        for pattern in PRIVATE_PATTERNS:
            self.assertIsNone(pattern.search(raw), 'Private pattern matched in patterns.json')

        rules = json.loads(raw)
        self.assertIsInstance(rules, list)
        self.assertGreaterEqual(len(rules), 390)
        for idx, entry in enumerate(rules):
            compiled = re.compile(entry['regex'])
            dummy = [f'ARG{i}' for i in range(compiled.groups)]
            for code in ('en', 'de', 'zh', 'es'):
                self.assertIn(code, entry, f'Rule {idx} missing {code}')
                template = entry[code]
                self.assertIsNone(CYRILLIC_RE.search(template), f'Cyrillic in rule {idx} ({code}): {template!r}')
                self.assertNotIn('copilot', template.lower(), f'Copilot in rule {idx} ({code}): {template!r}')
                formatted = template.format(*dummy)
                self.assertIsInstance(formatted, str)

    def test_system_language_detection_and_normalization(self):
        self.assertEqual(normalize_language('ru_RU'), 'ru')
        self.assertEqual(normalize_language('en-US'), 'en')
        self.assertEqual(normalize_language('en_IN'), 'en')
        self.assertEqual(normalize_language('de-AT'), 'de')
        self.assertEqual(normalize_language('zh-CN'), 'zh')
        self.assertEqual(normalize_language('es_MX'), 'es')
        self.assertIsNone(normalize_language('hi_IN'))
        self.assertIsNone(normalize_language('fr_FR'))
        self.assertIsNone(normalize_language(''))

        for os_locale, expected in (
            ('ru_RU', 'ru'),
            ('de_DE', 'de'),
            ('zh_CN', 'zh'),
            ('es_ES', 'es'),
            ('en_IN', 'en'),
            ('hi_IN', 'en'),
            ('ja_JP', 'en'),
        ):
            with patch('factory_desktop.i18n.QLocale.system') as mock_q, \
                 patch('factory_desktop.i18n.locale.getlocale', return_value=(os_locale, 'UTF-8')):
                mock_q.return_value.name.return_value = os_locale
                self.assertEqual(detect_system_language(), expected, os_locale)

    def test_plc_language_abbreviations_by_locale(self):
        self.assertEqual((tr_plc_lang('AWL', 'ru'), tr_plc_lang('LAD', 'ru'), tr_plc_lang('FBD', 'ru')), ('AWL', 'LAD', 'FBD'))
        self.assertEqual((tr_plc_lang('AWL', 'en'), tr_plc_lang('LAD', 'en'), tr_plc_lang('FBD', 'en')), ('STL', 'LAD', 'FBD'))
        self.assertEqual((tr_plc_lang('AWL', 'de'), tr_plc_lang('LAD', 'de'), tr_plc_lang('FBD', 'de')), ('AWL', 'KOP', 'FUP'))
        self.assertEqual((tr_plc_lang('AWL', 'zh'), tr_plc_lang('LAD', 'zh'), tr_plc_lang('FBD', 'zh')), ('STL', 'LAD', 'FBD'))
        self.assertEqual((tr_plc_lang('AWL', 'es'), tr_plc_lang('LAD', 'es'), tr_plc_lang('FBD', 'es')), ('STL', 'LAD', 'FBD'))

    def test_a1_terminology_and_composite_translation(self):
        reload_catalogs()
        expected_index = {
            'ru': 'Поисковый индекс',
            'en': 'Search Index',
            'de': 'Suchindex',
            'zh': '搜索索引',
            'es': 'Índice de búsqueda',
        }
        expected_library = {
            'ru': 'Библиотека проектов',
            'en': 'Project Library',
            'de': 'Projektbibliothek',
            'zh': '项目库',
            'es': 'Biblioteca de proyectos',
        }
        expected_queue = {
            'ru': 'Очередь выгрузки',
            'en': 'Export Queue',
            'de': 'Export-Warteschlange',
            'zh': '导出队列',
            'es': 'Cola de exportación',
        }
        composite_samples = [
            'Размещено объектов: 6 · Переводы ru-RU: 6/6 · Габариты не указаны; показана область объектов',
            'Проектов: 5 · систем: 1 · RAW-версий: 5 · PDF: 0 · ZIP 4.0 КБ (содержимое 3.41 МБ)',
            '--- Предыдущая версия (DRIVE_PARAMS.csv)',
            '+++ Выбранная версия (DRIVE_PARAMS.csv)',
            'Изменено параметров: 4 | Добавлено: 0 | Удалено: 0 | Без изменений: 15',
            '@@ Привод: Conveyor_G120C / Control_Unit @@',
        ]
        for code in LANGUAGE_CODES:
            set_language(code)
            self.assertEqual(tr('Индекс Copilot'), expected_index[code])
            self.assertEqual(tr('Каталог RAW-пакетов'), expected_library[code])
            self.assertEqual(tr('Задания'), expected_queue[code])
            if code != 'ru':
                for sample in composite_samples:
                    out = tr(sample)
                    self.assertIsNone(CYRILLIC_RE.search(out), f'Composite leak ({code}): {sample!r} -> {out!r}')


class MainWindowI18nTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        install_qt_i18n(cls.app)

    def tearDown(self):
        set_language('ru')

    def test_mainwindow_language_persistence_and_live_switching(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / 'Workspace'
            (workspace / 'config').mkdir(parents=True)
            set_language('ru')
            window = MainWindow(workspace=workspace, auto_load=False)

            def _cleanup_window():
                window.close()
                window.deleteLater()
                self.app.processEvents()

            self.addCleanup(_cleanup_window)
            window.resize(980, 680)
            window.show()
            self.app.processEvents()

            for code in ('en', 'de', 'zh', 'es', 'ru'):
                window.set_language(code, emit=False)
                self.app.processEvents()
                self.assertEqual(current_language(), code)
                self.assertEqual(window.sidebar_language_button.text(), LANGUAGE_SHORT[code])
                self.assertEqual(window.language_combo.currentData(), code)
                # Canonical filter key 'Все' must remain intact regardless of display translation.
                self.assertEqual(window.environment_filter.itemData(0), 'Все')
                self.assertEqual(window._selected_environment(), 'Все')
                # Language persists cleanly to desktop_settings.json
                saved = json.loads((workspace / 'config' / 'desktop_settings.json').read_text(encoding='utf-8'))
                self.assertEqual(saved.get('language'), code)
                # Sidebar nav labels remain non-empty and free of Cyrillic for non-Russian locales.
                for key, button in window.nav.buttons.items():
                    label = button.text().strip()
                    self.assertTrue(label, f'Empty sidebar label for {key} in {code}')
                    if code != 'ru':
                        self.assertIsNone(CYRILLIC_RE.search(label), f'Sidebar Cyrillic leak ({code}/{key}): {label!r}')

            # Verify init_language restores persisted language on next launch even with auto_detect=True
            window.set_language('de', emit=False)
            set_language('ru')
            self.assertEqual(init_language(workspace, auto_detect=True), 'de')


if __name__ == '__main__':
    unittest.main()
