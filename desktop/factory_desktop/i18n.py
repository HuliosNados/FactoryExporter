"""Lightweight multi-language i18n engine for Factory Exporter Desktop.

Supports five industrial-automation UI languages:
- ``ru`` — Русский
- ``en`` — English (default international fallback, including India/global)
- ``de`` — Deutsch (Siemens DACH terminology: AWL/KOP/FUP)
- ``zh`` — 中文 (简体)
- ``es`` — Español

Translations live in plain UTF-8 JSON catalogs under ``desktop/factory_desktop/locales/``
so community engineers can contribute or refine terminology without Qt build tools.
Lookup order for any non-Russian language is ``selected -> en -> ru`` so non-Russian
users never see untranslated Russian text when an English translation exists.
"""
from __future__ import annotations

from functools import lru_cache
import json
import locale
from pathlib import Path
import re

from PySide6.QtCore import QEvent, QLocale, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QDialog,
    QGroupBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QStatusBar,
    QTabBar,
    QTabWidget,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

SUPPORTED_LANGUAGES: tuple[tuple[str, str], ...] = (
    ('ru', 'Русский'),
    ('en', 'English'),
    ('de', 'Deutsch'),
    ('zh', '中文 (简体)'),
    ('es', 'Español'),
)
LANGUAGE_CODES: tuple[str, ...] = tuple(code for code, _ in SUPPORTED_LANGUAGES)
LANGUAGE_NAMES: dict[str, str] = dict(SUPPORTED_LANGUAGES)
LANGUAGE_SHORT: dict[str, str] = {
    'ru': 'RU',
    'en': 'EN',
    'de': 'DE',
    'zh': '中文',
    'es': 'ES',
}

# Standard Siemens IEC 61131-3 language tab abbreviations by locale.
PLC_LANG_LABELS: dict[str, dict[str, str]] = {
    'ru': {'AWL': 'AWL', 'LAD': 'LAD', 'FBD': 'FBD'},
    'en': {'AWL': 'STL', 'LAD': 'LAD', 'FBD': 'FBD'},
    'de': {'AWL': 'AWL', 'LAD': 'KOP', 'FBD': 'FUP'},
    'zh': {'AWL': 'STL', 'LAD': 'LAD', 'FBD': 'FBD'},
    'es': {'AWL': 'STL', 'LAD': 'LAD', 'FBD': 'FBD'},
}

_LOCALES_DIR = Path(__file__).resolve().parent / 'locales'
_CYRILLIC_RE = re.compile(r'[А-Яа-яЁё]')
_COMPOSITE_SEPARATORS = ('\n', ' · ', ' | ', ' — ', '; ', ' / ')

# Widget objectNames carrying literal user paths, IDs, or code that must never be altered.
_SKIP_LABEL_NAMES = frozenset({
    'settingsPathBox',
    'kitStoragePath',
    'notReadyProjectPath',
    'notReadyProjectName',
    'rawPassportMono',
    'chatStructurePreview',
    'hmiCaptionPreview',
    'awlNetworkCode',
    'kitCompareDiff',
})

_CURRENT_LANGUAGE = 'ru'
_CATALOGS: dict[str, dict[str, str]] = {}
_PATTERNS: dict[str, list[tuple[re.Pattern[str], str]]] = {}
_LOADED = False
_EVENT_FILTER: I18nEventFilter | None = None


def normalize_language(code: str | None) -> str | None:
    """Normalize a language tag (e.g. ``'en_US'``, ``'de-DE'``) to a supported code."""
    if not code:
        return None
    short = str(code).strip().replace('-', '_').split('_', 1)[0].lower()
    return short if short in LANGUAGE_NAMES else None


def detect_system_language() -> str:
    """Detect the best initial UI language from the OS locale (defaults to ``'en'``)."""
    candidates: list[str] = []
    try:
        candidates.append(QLocale.system().name())
    except Exception:
        pass
    try:
        sys_loc = locale.getlocale()[0]
        if sys_loc:
            candidates.append(sys_loc)
    except Exception:
        pass
    for raw in candidates:
        code = normalize_language(raw)
        if code is not None:
            return code
    return 'en'


def _load_catalogs() -> None:
    global _LOADED
    if _LOADED:
        return
    _CATALOGS.clear()
    _PATTERNS.clear()
    for code in LANGUAGE_CODES:
        path = _LOCALES_DIR / f'{code}.json'
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding='utf-8-sig'))
                if isinstance(data, dict):
                    _CATALOGS[code] = {str(k): str(v) for k, v in data.items()}
            except (OSError, ValueError):
                _CATALOGS[code] = {}
        else:
            _CATALOGS[code] = {}
    patterns_path = _LOCALES_DIR / 'patterns.json'
    if patterns_path.is_file():
        try:
            raw_patterns = json.loads(patterns_path.read_text(encoding='utf-8-sig'))
            if isinstance(raw_patterns, list):
                for code in LANGUAGE_CODES:
                    compiled: list[tuple[re.Pattern[str], str]] = []
                    for entry in raw_patterns:
                        if not isinstance(entry, dict) or 'regex' not in entry:
                            continue
                        repl = entry.get(code)
                        if repl is None and code != 'ru':
                            repl = entry.get('en')
                        if repl is None:
                            continue
                        compiled.append((re.compile(entry['regex']), str(repl)))
                    _PATTERNS[code] = compiled
        except (OSError, ValueError, re.error):
            _PATTERNS.clear()
    _LOADED = True


def reload_catalogs() -> None:
    """Force reload of JSON locale catalogs (primarily for tests)."""
    global _LOADED
    _LOADED = False
    _translate_cached.cache_clear()
    _load_catalogs()


def current_language() -> str:
    """Return the active UI language code (``ru``, ``en``, ``de``, ``zh``, or ``es``)."""
    return _CURRENT_LANGUAGE


def set_language(code: str | None) -> str:
    """Switch active UI language and clear the translation cache."""
    global _CURRENT_LANGUAGE
    resolved = normalize_language(code) or 'ru'
    if resolved != _CURRENT_LANGUAGE:
        _CURRENT_LANGUAGE = resolved
        _translate_cached.cache_clear()
    _load_catalogs()
    return _CURRENT_LANGUAGE


def init_language(workspace: Path | str | None = None, *, auto_detect: bool = False) -> str:
    """Initialize language from ``workspace/config/desktop_settings.json`` or OS locale."""
    saved: str | None = None
    if workspace is not None:
        settings_path = Path(workspace) / 'config' / 'desktop_settings.json'
        if settings_path.is_file():
            try:
                data = json.loads(settings_path.read_text(encoding='utf-8-sig'))
                saved = normalize_language(data.get('language'))
            except (OSError, ValueError, AttributeError):
                saved = None
    if saved is not None:
        return set_language(saved)
    if auto_detect:
        return set_language(detect_system_language())
    return set_language('ru')


def tr_plc_lang(tag: str, lang: str | None = None) -> str:
    """Return the locale-appropriate Siemens PLC language label (STL/AWL, LAD/KOP, FBD/FUP)."""
    code = normalize_language(lang) or _CURRENT_LANGUAGE
    return PLC_LANG_LABELS.get(code, PLC_LANG_LABELS['en']).get(tag, tag)


def _lookup_exact(text: str, lang: str) -> str | None:
    cat = _CATALOGS.get(lang)
    if cat and text in cat:
        return cat[text]
    if lang != 'ru':
        en_cat = _CATALOGS.get('en')
        if en_cat and text in en_cat:
            return en_cat[text]
    return None


def _apply_patterns(text: str, lang: str, *, allow_sep_capture: bool = True) -> str | None:
    rules = _PATTERNS.get(lang)
    if not rules:
        return None
    for regex, template in rules:
        match = regex.fullmatch(text)
        if match is not None:
            groups = match.groups()
            if not allow_sep_capture and any(
                isinstance(g, str) and (' · ' in g or ' | ' in g or '\n' in g)
                for g in groups
            ):
                continue
            # Recursively translate any Russian captured sub-phrases (e.g. stage names).
            translated_groups = [
                _translate_impl(g, lang, 2) if isinstance(g, str) and _CYRILLIC_RE.search(g) else (g or '')
                for g in groups
            ]
            try:
                return template.format(*translated_groups)
            except (IndexError, KeyError, ValueError):
                return text
    return None


def _translate_impl(text: str, lang: str, depth: int = 0) -> str:
    exact = _lookup_exact(text, lang)
    if exact is not None:
        return exact

    stripped = text.strip()
    if stripped and stripped != text:
        lead = text[:len(text) - len(text.lstrip())]
        tail = text[len(text.rstrip()):]
        inner = _lookup_exact(stripped, lang)
        if inner is not None:
            return lead + inner + tail

    # For Russian, only apply explicit terminology overrides (never split/reformat).
    if lang == 'ru':
        if depth < 2 and stripped:
            pat = _apply_patterns(stripped, 'ru')
            if pat is not None:
                lead = text[:len(text) - len(text.lstrip())]
                tail = text[len(text.rstrip()):]
                return lead + pat + tail
        return text

    # Non-Russian languages: skip pure ASCII/symbols unless explicitly in catalog above.
    if not _CYRILLIC_RE.search(text):
        return text

    # First try patterns whose captured groups do not swallow UI joiners (' · ', ' | ', '\n').
    pat = _apply_patterns(text, lang, allow_sep_capture=False)
    if pat is not None:
        return pat
    if stripped and stripped != text:
        lead = text[:len(text) - len(text.lstrip())]
        tail = text[len(text.rstrip()):]
        pat = _apply_patterns(stripped, lang, allow_sep_capture=False)
        if pat is not None:
            return lead + pat + tail

    if depth < 3:
        for sep in _COMPOSITE_SEPARATORS:
            if sep in text:
                parts = text.split(sep)
                translated = [_translate_impl(part, lang, depth + 1) for part in parts]
                if any(new != old for new, old in zip(translated, parts)):
                    candidate = sep.join(translated)
                    if not _CYRILLIC_RE.search(candidate):
                        return candidate
                    # Fall through to unrestricted patterns if composite split left Cyrillic,
                    # otherwise keep the partial composite improvement.
                    fallback = _apply_patterns(text, lang, allow_sep_capture=True)
                    if fallback is not None and not _CYRILLIC_RE.search(fallback):
                        return fallback
                    return candidate

    pat = _apply_patterns(text, lang, allow_sep_capture=True)
    if pat is not None:
        return pat
    if stripped and stripped != text:
        lead = text[:len(text) - len(text.lstrip())]
        tail = text[len(text.rstrip()):]
        pat = _apply_patterns(stripped, lang, allow_sep_capture=True)
        if pat is not None:
            return lead + pat + tail
    return text


@lru_cache(maxsize=8192)
def _translate_cached(text: str, lang: str) -> str:
    return _translate_impl(text, lang, 0)


def tr(text: str, **kwargs) -> str:
    """Translate ``text`` into the active UI language, optionally formatting ``kwargs``."""
    if not isinstance(text, str) or not text:
        return text
    _load_catalogs()
    translated = _translate_cached(text, _CURRENT_LANGUAGE)
    if kwargs:
        try:
            return translated.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            try:
                return text.format(**kwargs)
            except (KeyError, ValueError, IndexError):
                return translated
    return translated


def tr_multiline(text: str) -> str:
    """Translate multi-line text line by line (useful for diff headers & reports)."""
    if not isinstance(text, str) or not text:
        return text
    if _CURRENT_LANGUAGE == 'ru':
        return text
    _load_catalogs()
    return '\n'.join(
        _translate_cached(line, _CURRENT_LANGUAGE) if _CYRILLIC_RE.search(line) else line
        for line in text.split('\n')
    )


def _should_skip_widget(widget: QWidget) -> bool:
    if isinstance(widget, (QPlainTextEdit, QTextEdit)):
        return True
    name = widget.objectName()
    if name in _SKIP_LABEL_NAMES:
        return True
    if widget.property('mono') is True or widget.property('noTranslate') is True:
        return True
    return False


_SINGLE_AMP_RE = re.compile(r'(?<!&)&(?!&)')


def qt_escape_mnemonic(text: str) -> str:
    """Escape literal ``&`` to ``&&`` for Qt widgets that treat ``&`` as a shortcut mnemonic."""
    if not text or '&' not in text:
        return text
    return _SINGLE_AMP_RE.sub('&&', text)


def _tr_tracked(widget: QObject, prop_key: str, current: str, *, escape_amp: bool = False) -> str | None:
    """Resolve source Russian text for ``widget`` and return updated text if changed."""
    src_prop = f'_i18n_src_{prop_key}'
    out_prop = f'_i18n_out_{prop_key}'
    orig = widget.property(src_prop)
    last = widget.property(out_prop)
    if orig is None or (last is not None and current != last):
        if _CURRENT_LANGUAGE == 'ru':
            # In Russian mode, only rewrite if a non-Russian translation was previously stored.
            if orig is None:
                return None
            if last is not None and current != last:
                widget.setProperty(src_prop, None)
                widget.setProperty(out_prop, None)
                return None
        else:
            if not current or not _CYRILLIC_RE.search(current):
                if escape_amp and current and _SINGLE_AMP_RE.search(current):
                    escaped = qt_escape_mnemonic(current)
                    if escaped != current:
                        widget.setProperty(out_prop, escaped)
                        return escaped
                return None
            orig = current
            widget.setProperty(src_prop, orig)
    if not isinstance(orig, str) or not orig:
        return None
    new_val = tr(orig)
    if escape_amp:
        new_val = qt_escape_mnemonic(new_val)
    if new_val != current:
        widget.setProperty(out_prop, new_val)
        return new_val
    return None


def _translate_tree_item(item: QTreeWidgetItem) -> None:
    src_role = int(Qt.ItemDataRole.UserRole) + 41
    out_role = int(Qt.ItemDataRole.UserRole) + 42
    for col in range(item.columnCount()):
        text = item.text(col)
        orig = item.data(col, src_role)
        last = item.data(col, out_role)
        if orig is None or (last is not None and text != last):
            if _CURRENT_LANGUAGE != 'ru' and text and _CYRILLIC_RE.search(text):
                orig = text
                item.setData(col, src_role, orig)
            else:
                orig = None
        if isinstance(orig, str) and orig:
            new_text = tr(orig)
            if new_text != text:
                item.setText(col, new_text)
                item.setData(col, out_role, new_text)
        tip = item.toolTip(col)
        if _CURRENT_LANGUAGE != 'ru' and tip and _CYRILLIC_RE.search(tip):
            new_tip = tr(tip)
            if new_tip != tip:
                item.setToolTip(col, new_tip)
    for idx in range(item.childCount()):
        _translate_tree_item(item.child(idx))


def translate_widget(widget: QWidget) -> None:
    """Translate visible static strings on a single Qt widget (reversible across all 5 languages)."""
    if widget is None or _should_skip_widget(widget):
        return
    try:
        title = widget.windowTitle()
        if title:
            new_title = _tr_tracked(widget, 'title', title)
            if new_title is not None:
                widget.setWindowTitle(new_title)
        tip = widget.toolTip()
        if tip:
            new_tip = _tr_tracked(widget, 'tip', tip)
            if new_tip is not None:
                widget.setToolTip(new_tip)

        if isinstance(widget, QLabel):
            text = widget.text()
            if text:
                new_text = _tr_tracked(widget, 'text', text)
                if new_text is not None:
                    widget.setText(new_text)
        elif isinstance(widget, QAbstractButton):
            text = widget.text()
            if text:
                new_text = _tr_tracked(widget, 'text', text, escape_amp=True)
                if new_text is not None:
                    widget.setText(new_text)
        elif isinstance(widget, QGroupBox):
            text = widget.title()
            if text:
                new_text = _tr_tracked(widget, 'gtitle', text)
                if new_text is not None:
                    widget.setTitle(new_text)
        elif isinstance(widget, QLineEdit):
            ph = widget.placeholderText()
            if ph:
                new_ph = _tr_tracked(widget, 'ph', ph)
                if new_ph is not None:
                    widget.setPlaceholderText(new_ph)
        elif isinstance(widget, QComboBox):
            src_role = int(Qt.ItemDataRole.UserRole) + 41
            out_role = int(Qt.ItemDataRole.UserRole) + 42
            for idx in range(widget.count()):
                text = widget.itemText(idx)
                orig = widget.itemData(idx, src_role)
                last = widget.itemData(idx, out_role)
                if orig is None or (last is not None and text != last):
                    if _CURRENT_LANGUAGE != 'ru' and text and _CYRILLIC_RE.search(text):
                        orig = text
                        widget.setItemData(idx, orig, src_role)
                    else:
                        orig = None
                if isinstance(orig, str) and orig:
                    new_text = tr(orig)
                    if new_text != text:
                        widget.setItemText(idx, new_text)
                        widget.setItemData(idx, new_text, out_role)
        elif isinstance(widget, QListWidget):
            src_role = int(Qt.ItemDataRole.UserRole) + 41
            out_role = int(Qt.ItemDataRole.UserRole) + 42
            for idx in range(widget.count()):
                item = widget.item(idx)
                if item is None:
                    continue
                text = item.text()
                orig = item.data(src_role)
                last = item.data(out_role)
                if orig is None or (last is not None and text != last):
                    if _CURRENT_LANGUAGE != 'ru' and text and _CYRILLIC_RE.search(text):
                        orig = text
                        item.setData(src_role, orig)
                    else:
                        orig = None
                if isinstance(orig, str) and orig:
                    new_text = tr(orig)
                    if new_text != text:
                        item.setText(new_text)
                        item.setData(out_role, new_text)
        elif isinstance(widget, (QTabWidget, QTabBar)):
            tab_srcs = widget.property('_i18n_tabs_src')
            tab_outs = widget.property('_i18n_tabs_out')
            if not isinstance(tab_srcs, list) or len(tab_srcs) != widget.count():
                tab_srcs = [None] * widget.count()
                tab_outs = [None] * widget.count()
            changed = False
            for idx in range(widget.count()):
                text = widget.tabText(idx)
                orig = tab_srcs[idx]
                last = tab_outs[idx]
                if orig is None or (last is not None and text != last):
                    if _CURRENT_LANGUAGE != 'ru' and text and _CYRILLIC_RE.search(text):
                        orig = text
                        tab_srcs[idx] = orig
                    else:
                        orig = None
                if isinstance(orig, str) and orig:
                    new_text = qt_escape_mnemonic(tr(orig))
                    if new_text != text:
                        widget.setTabText(idx, new_text)
                        tab_outs[idx] = new_text
                        changed = True
                elif text and _SINGLE_AMP_RE.search(text):
                    escaped = qt_escape_mnemonic(text)
                    if escaped != text:
                        widget.setTabText(idx, escaped)
                        tab_outs[idx] = escaped
                        changed = True
            if changed or any(s is not None for s in tab_srcs):
                widget.setProperty('_i18n_tabs_src', tab_srcs)
                widget.setProperty('_i18n_tabs_out', tab_outs)
        elif isinstance(widget, QTreeWidget):
            header = widget.headerItem()
            if header is not None:
                _translate_tree_item(header)
            for idx in range(widget.topLevelItemCount()):
                _translate_tree_item(widget.topLevelItem(idx))
        elif isinstance(widget, QMenu):
            for action in widget.actions():
                text = action.text()
                if text:
                    new_text = _tr_tracked(action, 'text', text, escape_amp=True)
                    if new_text is not None:
                        action.setText(new_text)
        elif isinstance(widget, QStatusBar):
            msg = widget.currentMessage()
            if _CURRENT_LANGUAGE != 'ru' and msg and _CYRILLIC_RE.search(msg):
                new_msg = tr(msg)
                if new_msg != msg:
                    widget.showMessage(new_msg)
    except RuntimeError:
        pass


def retranslate_widget_tree(root: QWidget) -> None:
    """Recursively translate ``root`` and all descendant Qt widgets."""
    if root is None:
        return
    translate_widget(root)
    for child in root.findChildren(QWidget):
        translate_widget(child)


class I18nEventFilter(QObject):
    """Non-invasive Qt event filter ensuring dynamically created dialogs/widgets are translated."""

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._busy = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if _CURRENT_LANGUAGE == 'ru' or self._busy:
            return False
        etype = event.type()
        if etype in (
            QEvent.Type.Show,
            QEvent.Type.Polish,
            QEvent.Type.WindowTitleChange,
            QEvent.Type.ToolTipChange,
        ) and isinstance(watched, QWidget):
            self._busy = True
            try:
                if isinstance(watched, (QDialog, QMenu)) and etype == QEvent.Type.Show:
                    retranslate_widget_tree(watched)
                else:
                    translate_widget(watched)
            finally:
                self._busy = False
        return False


def install_qt_i18n(app: QApplication | None = None) -> I18nEventFilter | None:
    """Install the singleton i18n event filter on the active ``QApplication``."""
    global _EVENT_FILTER
    instance = app or QApplication.instance()
    if instance is None:
        return None
    if _EVENT_FILTER is None:
        _EVENT_FILTER = I18nEventFilter(instance)
        instance.installEventFilter(_EVENT_FILTER)
    return _EVENT_FILTER
