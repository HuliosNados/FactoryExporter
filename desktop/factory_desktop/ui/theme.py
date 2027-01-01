"""Unified PySide6 / Qt Widgets design tokens and QSS for Factory Exporter.

Provides a single source of truth for dark, light, and hybrid themes:
- Typography: ``"Segoe UI", Arial, sans-serif`` (13px base, 12px tables/buttons)
  and ``Consolas, "Courier New", monospace`` for paths and source/code views.
- Radius scale: 6px controls/fields/rows, 8px cards/panels/views, 9px status pills.
- Backward-compatible ``palette()`` keys (base tokens + unified ``kit_*`` aliases)
  and explicit WCAG AA status pill tokens for ``ready``, ``partial``, ``error``,
  ``running``, and ``neutral``.
"""
from pathlib import Path


FONT_UI_FAMILIES = ('Segoe UI', 'Arial', 'sans-serif')
FONT_UI = '"Segoe UI", Arial, sans-serif'
FONT_MONO_FAMILIES = ('Consolas', 'Courier New', 'monospace')
FONT_MONO = 'Consolas, "Courier New", monospace'

RADIUS_CONTROL = 6
RADIUS_CARD = 8
RADIUS_PILL = 9
RADII = {
    'control': RADIUS_CONTROL,
    'card': RADIUS_CARD,
    'pill': RADIUS_PILL,
}

STATUS_TONES = ('ready', 'partial', 'error', 'running', 'neutral')
_STATUS_TONE_ALIASES = {
    'ready': 'ready',
    'primary': 'ready',
    'ok': 'ready',
    'succeeded': 'ready',
    'complete': 'ready',
    'partial': 'partial',
    'warning': 'partial',
    'warn': 'partial',
    'error': 'error',
    'blocked': 'error',
    'failed': 'error',
    'danger': 'error',
    'running': 'running',
    'active': 'running',
    'progress': 'running',
    'busy': 'running',
    'neutral': 'neutral',
    'unknown': 'neutral',
    'queued': 'neutral',
    'idle': 'neutral',
}


def normalize_status_tone(tone):
    """Map semantic tone names and legacy aliases onto the 5 canonical pill tones.

    Parameters:
        tone: Any tone label (case-insensitive) or ``None``.

    Returns:
        One of ``STATUS_TONES`` (``ready``, ``partial``, ``error``, ``running``,
        ``neutral``). Unknown or empty inputs safely resolve to ``'neutral'``.
    """
    if tone is None:
        return 'neutral'
    key = str(tone).strip().lower()
    return _STATUS_TONE_ALIASES.get(key, 'neutral')


def status_pill_tokens(tone, colors=None):
    """Resolve background, text, and border hex colors for a status pill.

    Parameters:
        tone: Canonical status tone or legacy alias (e.g. ``'ready'``,
            ``'partial'``, ``'error'``, ``'running'``, ``'neutral'``, ``'blocked'``).
        colors: Palette dictionary from ``palette(theme)``, a theme name
            (``'dark'``, ``'light'``, or ``'hybrid'``), or ``None`` (defaults to ``'dark'``).

    Returns:
        Dict with keys ``tone``, ``bg``, ``fg``, and ``border`` containing
        ``#RRGGBB`` color strings suitable for QSS or ``QPainter``.
    """
    canonical = normalize_status_tone(tone)
    if colors is None:
        resolved = palette('dark')
    elif isinstance(colors, str):
        resolved = palette(colors)
    else:
        resolved = colors
    fallback = palette('dark')
    prefix = f'pill_{canonical}_'
    return {
        'tone': canonical,
        'bg': resolved.get(prefix + 'bg', fallback[prefix + 'bg']),
        'fg': resolved.get(prefix + 'fg', fallback[prefix + 'fg']),
        'border': resolved.get(prefix + 'border', fallback[prefix + 'border']),
    }


def palette(theme):
    """Return the workspace color tokens for the selected theme.

    All historical base keys and ``kit_*`` keys are preserved for full backward
    compatibility; duplicating ``kit_*`` entries alias the canonical base tokens
    so legacy and newer widgets share identical surfaces, borders, and text inks.
    Status pill tokens (``pill_<tone>_{bg,fg,border}``) meet WCAG AA (>= 4.5:1)
    text-to-fill contrast in both themes.

    Parameters:
        theme: ``'dark'`` for dark mode. Hybrid and other values use light tokens.

    Returns:
        Dict mapping token names to ``#RRGGBB`` hex color strings.
    """
    common = dict(accent='#00C1B6', accent_hover='#00FFB9', accent_alt='#00E6DC')
    # Jobs v0.1 uses subdued activity colors, independent of readiness badges.
    common.update(jobs_progress_active='#489f9f', jobs_progress_scan='#459d9f')
    if theme == 'dark':
        common.update(
            bg='#081423', side='#0b1b2d', panel='#10233a', button='#142b43',
            fg='#e7f1fa', secondary='#9bb2c6', muted='#6d8ba3', line='#2b4359',
            soft='#2b4359', alt='#10233a', selected='#103e47', hover='#142b43',
            nav_selected='#103e47', nav_hover='#142b43', header='#142b43',
            focus='#00E6DC', statusbar='#0b1b2d', ready='#79d9be',
            partial='#e7bd7b', unknown='#9bb2c6', blocked='#ef8a91',
            running='#7cd4f8', check='#9bb2c6', component='#0c1c2e',
            contrast='#05222a',
        )
        # Consolidate kit_* aliases onto canonical dark base tokens while
        # retaining dedicated icon, fail-safe, and card-action accents.
        common.update(
            kit_bg=common['bg'], kit_panel=common['panel'], kit_card=common['button'],
            kit_line=common['line'], kit_icon_bg=common['selected'], kit_icon='#00D8CB',
            kit_text=common['fg'], kit_secondary=common['secondary'],
            kit_partial=common['partial'], kit_safe_bg='#40391E',
            kit_error=common['blocked'], kit_action='#1A3448', kit_track=common['line'],
        )
        common.update(
            check_bg='#008f86', check_fg='#FFFFFF', jobs_active='#10373C',
            jobs_selected='#27344D', jobs_selected_border='#657b94',
        )
        # Explicit WCAG AA status pill tokens (text/fill contrast >= 6.2:1).
        common.update(
            pill_ready_bg='#103738', pill_ready_fg=common['ready'], pill_ready_border='#246b66',
            pill_partial_bg='#382c17', pill_partial_fg=common['partial'], pill_partial_border='#7b5d2b',
            pill_error_bg='#3d1d27', pill_error_fg=common['blocked'], pill_error_border='#883a47',
            pill_running_bg='#10334a', pill_running_fg=common['running'], pill_running_border='#24688f',
            pill_neutral_bg='#1a2f45', pill_neutral_fg='#c8d8e6', pill_neutral_border='#3c5771',
        )
    else:
        common.update(
            bg='#f3f7fb', side='#e6eef4', panel='#FFFFFF', button='#f0f5f9',
            fg='#172c3c', secondary='#506c80', muted='#7390a2', line='#d5e0e8',
            soft='#d5e0e8', alt='#FFFFFF', selected='#d8f3f0', hover='#f0f5f9',
            nav_selected='#d8f3f0', nav_hover='#f0f5f9', header='#f0f5f9',
            focus='#008c84', statusbar='#e6eef4', ready='#077d71',
            partial='#956420', unknown='#7390a2', blocked='#b44751',
            running='#0b5a8a', check='#7390a2', component='#f7fafc',
            contrast='#05222a', accent='#068d85', accent_hover='#07998f',
            accent_alt='#008c84',
        )
        # Consolidate kit_* aliases onto canonical light base tokens while
        # preserving locked icon/safety accents.
        common.update(
            kit_bg=common['bg'], kit_panel=common['panel'], kit_card=common['button'],
            kit_line=common['line'], kit_icon_bg=common['selected'], kit_icon='#007d75',
            kit_text=common['fg'], kit_secondary=common['secondary'],
            kit_partial=common['partial'], kit_safe_bg='#FFF3D7',
            kit_error=common['blocked'], kit_action=common['side'], kit_track=common['line'],
        )
        common.update(
            check_bg='#00675F', check_fg='#FFFFFF', jobs_active='#C6EEE9',
            jobs_selected='#DDE8F4', jobs_selected_border='#6d93ac',
        )
        # Explicit WCAG AA status pill tokens (text/fill contrast >= 6.0:1).
        common.update(
            pill_ready_bg='#dff5f0', pill_ready_fg='#06665c', pill_ready_border='#8ed2c4',
            pill_partial_bg='#fdf1dc', pill_partial_fg='#7d5214', pill_partial_border='#e0bc7e',
            pill_error_bg='#fce8ea', pill_error_fg='#9c323d', pill_error_border='#e4a3aa',
            pill_running_bg='#e0f1fb', pill_running_fg='#0b5a8a', pill_running_border='#8fc6e8',
            pill_neutral_bg='#e9f0f5', pill_neutral_fg='#3d5568', pill_neutral_border='#c3d2dd',
        )
    # Action-button colors are independent of the accent used for icons,
    # selections, indicators and charts. Keep text readable in every state.
    if theme == 'dark':
        common.update(primary_bg='#007A73', primary_fg='#FFFFFF',
                      primary_hover='#00857D', primary_pressed='#006660',
                      primary_focus=common['focus'], primary_disabled_bg=common['side'],
                      primary_disabled_fg=common['muted'])
    else:
        common.update(primary_bg='#00766F', primary_fg='#FFFFFF',
                      primary_hover='#006B65', primary_pressed='#005E58',
                      primary_focus='#172C3C', primary_disabled_bg=common['selected'],
                      primary_disabled_fg=common['secondary'])
    return common


def hud_theme(theme):
    """Resolve the palette name for the sidebar and status bar."""
    return 'dark' if theme in ('dark', 'hybrid') else 'light'


def stylesheet(theme):
    """Build the full Qt stylesheet for ``theme`` using unified design tokens.

    Parameters:
        theme: ``'dark'``, ``'light'``, or ``'hybrid'`` (unknown values fall back to light).

    Returns:
        Complete QSS string with resolved asset paths, fonts, radii, and colors.
    """
    p = palette(theme)
    p.update({f'hud_{key}': value for key, value in palette(hud_theme(theme)).items()})
    assets = Path(__file__).parent / 'assets'
    p['chevron'] = (assets / ('chevron_dark.svg' if theme == 'dark' else 'chevron_light.svg')).as_posix()
    p['checkmark'] = (assets / ('checkmark.svg' if theme == 'dark' else 'checkmark_light.svg')).as_posix()
    p['chevron_up'] = (assets / ('chevron_up_dark.svg' if theme == 'dark' else 'chevron_up_light.svg')).as_posix()
    p['font_ui'] = FONT_UI
    p['font_mono'] = FONT_MONO
    p['radius_control'] = RADIUS_CONTROL
    p['radius_card'] = RADIUS_CARD
    p['radius_pill'] = RADIUS_PILL
    return '''
    QWidget {background:%(bg)s; color:%(fg)s; font-family:%(font_ui)s; font-size:13px; font-weight:400;}
    QFrame#sidebar {background:%(hud_side)s; color:%(hud_fg)s; border-right:1px solid %(hud_soft)s;}
    QWidget#shellNavigation {background:transparent; color:%(hud_fg)s;}
    QFrame#sidebar QLabel#muted {color:%(hud_muted)s;}
    QLabel#shellGroup {background:transparent; color:%(hud_muted)s; font-size:11px; font-weight:600; padding:6px 8px 2px;}
    QPushButton#shellNavButton {text-align:left; background:transparent; color:%(hud_secondary)s; border:1px solid transparent; border-left:3px solid transparent; padding:3px 8px;}
    QPushButton#shellNavButton:hover {background:%(hud_nav_hover)s; color:%(hud_fg)s;}
    QPushButton#shellNavButton:checked {background:%(hud_nav_selected)s; color:%(hud_fg)s; border-left-color:%(hud_accent)s;}
    QPushButton#shellNavButton:focus {border-bottom-color:%(hud_focus)s;}
    QLabel#shellNavBadge {background:%(hud_pill_neutral_bg)s; border:1px solid %(hud_pill_neutral_border)s; border-radius:%(radius_pill)spx; color:%(hud_pill_neutral_fg)s; font-size:10px; font-weight:600; padding:1px 5px;}
    QWidget#shellHeader #pageTitle {font-size:21px;}
    QToolButton#shellStorageButton {padding-right:22px;}
    QListWidget#settingsSections {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx; padding:4px;}
    QListWidget#settingsSections::item {color:%(secondary)s; border-left:3px solid transparent; border-radius:%(radius_control)spx; padding:8px 5px;}
    QListWidget#settingsSections::item:hover {background:%(nav_hover)s; color:%(fg)s;}
    QListWidget#settingsSections::item:selected {background:%(nav_selected)s; border-left-color:%(accent)s; color:%(fg)s;}
    QLabel#settingsSectionTitle {background:transparent; font-size:16px; font-weight:700;}
    QLabel#settingsDescription {background:transparent; color:%(muted)s; font-size:12px;}
    QFrame#settingsCard,QFrame#environmentCard {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QFrame#settingsCard QLabel,QFrame#environmentCard QLabel,QFrame#settingsCard QCheckBox {background:transparent;}
    QLabel#settingsCardTitle {background:transparent; font-size:13px; font-weight:600;}
    QLabel#hmiCaptionPreview {background:%(component)s; border:1px solid %(soft)s; border-radius:%(radius_control)spx; padding:8px 10px; color:%(fg)s; font-family:"Consolas","Cascadia Mono",monospace; font-size:12px;}
    QLabel#settingsPathBox {background:%(component)s; border:1px solid %(line)s; border-radius:%(radius_control)spx; padding:6px 8px; color:%(fg)s; min-height:19px;}
    QFrame#actionStrip {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QFrame#actionStrip QLabel {background:transparent;}
    QFrame#actionStrip QComboBox:disabled {color:%(muted)s; background:%(component)s;}
    QFrame#scopeSelector {background:%(component)s; border:1px solid %(line)s; border-radius:%(radius_control)spx;}
    QFrame#scopeSelector:disabled {background:%(side)s; border-color:%(soft)s;}
    QFrame#scopeSelector QPushButton#scopeChip {background:transparent; color:%(muted)s; border:1px solid transparent; border-radius:%(radius_control)spx; padding:4px 9px; min-height:17px; font-size:11px; font-weight:500;}
    QFrame#scopeSelector QPushButton#scopeChip:hover:!checked:enabled {background:%(hover)s; color:%(fg)s;}
    QFrame#scopeSelector QPushButton#scopeChip:checked {background:%(selected)s; color:%(fg)s; border-color:%(accent)s; font-weight:600;}
    QFrame#scopeSelector QPushButton#scopeChip:checked:hover:enabled {background:%(selected)s; border-color:%(focus)s;}
    QFrame#scopeSelector QPushButton#scopeChip:disabled {background:transparent; color:%(muted)s; border-color:transparent;}
    QFrame#scopeSelector QPushButton#scopeChip:checked:disabled {background:%(pill_neutral_bg)s; color:%(secondary)s; border-color:%(line)s;}
    #eyebrow {background:transparent; font-size:10px; color:%(muted)s;}
    #pageTitle {font-size:25px; font-weight:700; color:%(fg)s;}
    #muted {color:%(muted)s; background:transparent;}
    QLabel[mono="true"],QLineEdit[mono="true"],QPlainTextEdit[mono="true"] {font-family:%(font_mono)s;}
    QListWidget#navigation {background:transparent; border:0; outline:0; font-size:14px; color:%(secondary)s;}
    QListWidget#navigation::item {padding:12px 13px; margin:2px 0; border-radius:%(radius_control)spx; border-left:3px solid transparent;}
    QListWidget#navigation::item:selected {background:%(nav_selected)s; color:%(fg)s; border-left:3px solid %(accent)s; font-weight:400;}
    QListWidget#navigation::item:hover:!selected {background:%(nav_hover)s; color:%(fg)s;}
    QFrame#card {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx; padding:12px;}
    QFrame#card QLabel {background:transparent;}
    #metric {background:transparent; color:%(accent)s; font-size:33px; font-weight:400;}
    #notice {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx; padding:12px; color:%(secondary)s;}
    QPushButton,QToolButton {background:%(button)s; color:%(fg)s; border:1px solid %(line)s; border-radius:%(radius_control)spx; padding:7px 12px; min-height:18px; font-size:12px;}
    QToolButton::menu-indicator {subcontrol-origin:padding; subcontrol-position:right center;}
    QMenu {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx; padding:5px;}
    QMenu::item {padding:8px 18px; border-radius:%(radius_control)spx;}
    QMenu::item:selected {background:%(selected)s; color:%(fg)s;}
    QMenu#sidebarThemeMenu,QMenu#sidebarLanguageMenu {background:%(hud_panel)s; color:%(hud_fg)s; border-color:%(hud_line)s;}
    QMenu#sidebarThemeMenu::item:selected,QMenu#sidebarLanguageMenu::item:selected {background:%(hud_hover)s; color:%(hud_fg)s;}
    QMenu#sidebarThemeMenu::item:checked,QMenu#sidebarLanguageMenu::item:checked {background:%(hud_selected)s; color:%(hud_fg)s;}
    QPushButton:focus,QToolButton:focus,QLineEdit:focus,QComboBox:focus {border:1px solid %(focus)s;}
    QPushButton:hover,QToolButton:hover {background:%(hover)s; border:1px solid %(accent)s;}
    QPushButton:pressed,QToolButton:pressed,QPushButton:checked,QToolButton:checked {background:%(selected)s; border-color:%(accent)s;}
    QPushButton:disabled,QToolButton:disabled {background:%(side)s; color:%(muted)s; border-color:%(soft)s;}
    QPushButton#primaryButton,QPushButton#primary,QToolButton#primaryButton,QToolButton#primary {background:%(primary_bg)s; color:%(primary_fg)s; border-color:%(primary_bg)s; font-weight:600;}
    QPushButton#primaryButton:hover,QPushButton#primary:hover,QToolButton#primaryButton:hover,QToolButton#primary:hover {background:%(primary_hover)s; color:%(primary_fg)s; border-color:%(primary_hover)s;}
    QPushButton#primaryButton:pressed,QPushButton#primary:pressed,QPushButton#primaryButton:checked,QPushButton#primary:checked,QToolButton#primaryButton:pressed,QToolButton#primary:pressed,QToolButton#primaryButton:checked,QToolButton#primary:checked {background:%(primary_pressed)s; color:%(primary_fg)s; border-color:%(primary_pressed)s;}
    QPushButton#primaryButton:focus,QPushButton#primary:focus,QToolButton#primaryButton:focus,QToolButton#primary:focus {border-color:%(primary_focus)s;}
    QPushButton#primaryButton:disabled,QPushButton#primary:disabled,QToolButton#primaryButton:disabled,QToolButton#primary:disabled {background:%(primary_disabled_bg)s; border-color:%(line)s; color:%(primary_disabled_fg)s;}
    QLineEdit,QComboBox,QSpinBox,QDoubleSpinBox {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_control)spx; padding:6px; min-height:19px; selection-background-color:%(selected)s; selection-color:%(fg)s;}
    QFrame#pdfToolbar {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QFrame#pdfToolbar QLabel {background:transparent;}
    QFrame#pdfToolbar QPushButton {padding:4px 8px;}
    QPushButton#pdfIconButton,QFrame#pdfToolbar QPushButton#pdfIconButton {padding:4px 0;}
    QFrame#pdfToolbar QComboBox {padding:3px 26px 3px 7px;}
    QFrame#pdfToolbar QSpinBox,QFrame#pdfToolbar QDoubleSpinBox {padding:3px 6px;}
    QFrame#pdfToolbar QPushButton#pdfOcrStatus {background:%(pill_neutral_bg)s; color:%(pill_neutral_fg)s; border-color:%(pill_neutral_border)s; border-radius:%(radius_pill)spx; font-size:11px; font-weight:600;}
    QFrame#pdfToolbar QPushButton#pdfOcrStatus[tone="running"] {background:%(pill_running_bg)s; color:%(pill_running_fg)s; border-color:%(pill_running_border)s;}
    QFrame#pdfToolbar QPushButton#pdfOcrStatus[tone="ready"] {background:%(pill_ready_bg)s; color:%(pill_ready_fg)s; border-color:%(pill_ready_border)s;}
    QFrame#pdfToolbar QPushButton#pdfOcrStatus[tone="partial"] {background:%(pill_partial_bg)s; color:%(pill_partial_fg)s; border-color:%(pill_partial_border)s;}
    QFrame#pdfToolbar QPushButton#pdfOcrStatus[tone="error"] {background:%(pill_error_bg)s; color:%(pill_error_fg)s; border-color:%(pill_error_border)s;}
    QFrame#pdfToolbar QPushButton#pdfOcrStatus:hover:enabled,QFrame#pdfToolbar QPushButton#pdfOcrStatus:focus {border-color:%(focus)s;}
    QTabWidget#pdfSidebar QTabBar::tab {padding:5px 8px; font-size:12px;}
    QTabWidget#pdfSidebar::pane {border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QPushButton#pdfSidebarClose {padding:0px; min-width:24px; max-width:24px; min-height:22px; max-height:22px;}
    QTreeWidget#pdfSearchResults QHeaderView::section {padding:5px 5px;}
    QTreeWidget#pdfSearchResults::item {min-height:0; padding:3px 4px;}
    QListWidget#pdfRevisionList {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx; outline:0;}
    QListWidget#pdfRevisionList::item {padding:6px; border-bottom:1px solid %(soft)s;}
    QListWidget#pdfRevisionList::item:selected {background:%(selected)s; color:%(fg)s;}
    QSpinBox#pdfPage::up-button,QDoubleSpinBox#pdfZoom::up-button {subcontrol-origin:border; subcontrol-position:top right; width:18px; border:0; background:transparent;}
    QSpinBox#pdfPage::down-button,QDoubleSpinBox#pdfZoom::down-button {subcontrol-origin:border; subcontrol-position:bottom right; width:18px; border:0; background:transparent;}
    QSpinBox#pdfPage::up-arrow,QDoubleSpinBox#pdfZoom::up-arrow {image:url("%(chevron_up)s"); width:10px; height:10px;}
    QSpinBox#pdfPage::down-arrow,QDoubleSpinBox#pdfZoom::down-arrow {image:url("%(chevron)s"); width:10px; height:10px;}
    QComboBox::drop-down {subcontrol-origin:padding; subcontrol-position:top right; border:0; width:28px; background:transparent;}
    QComboBox::down-arrow {image:url("%(chevron)s"); width:14px; height:14px;}
    QComboBox QAbstractItemView {background:%(panel)s; color:%(fg)s; selection-background-color:%(selected)s; selection-color:%(fg)s; border:1px solid %(line)s; outline:0;}
    QComboBox QAbstractItemView::item {min-height:26px; padding:5px 10px; border:0;}
    QTableCornerButton::section {background:%(header)s; border:0; border-bottom:1px solid %(line)s;}
    QTableView,QTreeView,QPlainTextEdit {background:%(panel)s; alternate-background-color:%(alt)s; border:1px solid %(line)s; border-radius:%(radius_card)spx; selection-background-color:%(selected)s; selection-color:%(fg)s; gridline-color:%(soft)s;}
    QTableView,QTreeView {font-size:12px;}
    QHeaderView::section {background:%(header)s; color:%(secondary)s; padding:9px 12px; border:0; border-bottom:1px solid %(line)s; font-weight:400; font-size:12px;}
    QTableView::item,QTreeView::item {padding-left:8px; padding-right:6px; border-bottom:1px solid %(soft)s;}
    QTreeWidget::item {min-height:26px; padding:4px 8px;}
    QTreeWidget#documentTable::item {min-height:34px; padding:7px 12px;}
    QLabel#documentsTitle {background:transparent; font-weight:700; font-size:19px; color:%(kit_text)s;}
    QLabel#documentsScope {background:transparent; font-size:12px; color:%(kit_secondary)s;}
    QFrame#documentDetails {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#documentDetails QLabel {background:transparent; border:0;}
    QFrame#documentDetails QLabel#documentDetailsTitle {font-weight:600; font-size:14px; color:%(kit_text)s;}
    QTableView::item:hover,QTreeView::item:hover {background:%(hover)s;}
    QTableView::item:selected,QTreeView::item:selected {background:%(selected)s; color:%(fg)s;}
    QCheckBox::indicator,QTreeView::indicator {width:16px; height:16px; border:2px solid %(check)s; border-radius:3px; background:%(component)s;}
    QCheckBox::indicator:checked,QTreeView::indicator:checked {background:%(check_bg)s; border-color:%(check_bg)s; image:url("%(checkmark)s");}
    QCheckBox::indicator:indeterminate,QTreeView::indicator:indeterminate {background:%(selected)s; border-color:%(accent)s;}
    QCheckBox {background:transparent; spacing:8px;}
    QProgressBar {border:1px solid %(line)s; border-radius:%(radius_control)spx; text-align:center; height:22px; background:%(panel)s;}
    QProgressBar::chunk {background:%(selected)s; border-radius:5px;}
    QTabBar::tab {background:%(side)s; border:1px solid %(line)s; padding:8px 16px;}
    QTabBar::tab:selected {background:%(panel)s; border-top:2px solid %(accent)s;}
    QStatusBar {background:%(hud_statusbar)s; color:%(hud_muted)s; font-size:11px; border-top:1px solid %(hud_soft)s;}
    QStatusBar::item {border:0;}
    QStatusBar QLabel#workerStatus {background:transparent; color:%(hud_secondary)s; padding:5px 12px; font-weight:400;}
    QStatusBar QLabel#shellTelemetry {background:transparent; color:%(hud_muted)s; font-size:11px; padding:0 6px;}
    QStatusBar QAbstractButton,QToolButton#sidebarThemeButton,QToolButton#sidebarLanguageButton {background:%(hud_button)s; color:%(hud_fg)s; border-color:%(hud_line)s;}
    QStatusBar QAbstractButton:hover,QToolButton#sidebarThemeButton:hover,QToolButton#sidebarLanguageButton:hover {background:%(hud_hover)s; border-color:%(hud_accent)s;}
    QStatusBar QAbstractButton:focus,QToolButton#sidebarThemeButton:focus,QToolButton#sidebarLanguageButton:focus {border-color:%(hud_focus)s;}
    QStatusBar QAbstractButton:pressed,QStatusBar QAbstractButton:checked,QToolButton#sidebarThemeButton:pressed,QToolButton#sidebarLanguageButton:pressed {background:%(hud_selected)s; border-color:%(hud_accent)s;}
    QStatusBar QAbstractButton:disabled,QToolButton#sidebarThemeButton:disabled,QToolButton#sidebarLanguageButton:disabled {background:%(hud_side)s; color:%(hud_muted)s; border-color:%(hud_soft)s;}
    QToolButton#sidebarThemeButton {padding:0; min-height:32px;}
    QToolButton#sidebarLanguageButton {padding:0 4px; min-height:32px; font-size:11px; font-weight:600;}
    QToolButton#sidebarThemeButton::menu-indicator,QToolButton#sidebarLanguageButton::menu-indicator {image:none; width:0;}
    QStatusBar QPushButton#globalStatusLink {background:transparent; color:%(hud_secondary)s; border-color:transparent; padding:0 8px; min-height:16px; font-size:11px;}
    QStatusBar QPushButton#globalStatusLink:hover {background:%(hud_hover)s; color:%(hud_fg)s;}
    QStatusBar QPushButton#globalStatusLink:focus {border-color:%(hud_focus)s;}
    QStatusBar QPushButton#globalStatusLink:disabled {background:transparent; color:%(hud_muted)s;}
    QLabel[status="ready"] {color:%(ready)s; background:transparent;}
    QLabel[status="partial"] {color:%(partial)s; background:transparent;}
    QLabel[status="running"] {color:%(running)s; background:transparent;}
    QLabel[status="unknown"],QLabel[status="neutral"] {color:%(unknown)s; background:transparent;}
    QLabel[status="blocked"],QLabel[status="error"] {color:%(blocked)s; background:transparent;}
    QSplitter::handle {background:%(bg)s; width:8px;}
    QToolTip {background:%(panel)s; color:%(fg)s; border:1px solid %(line)s; border-radius:%(radius_control)spx; padding:5px;}
    QScrollBar:vertical {background:%(panel)s; width:10px; margin:0;}
    QScrollBar:horizontal {background:%(panel)s; height:10px; margin:0;}
    QScrollBar::handle {background:%(line)s; border-radius:4px; min-height:22px; min-width:22px;}
    QScrollBar::add-line,QScrollBar::sub-line {width:0; height:0;}
    QScrollBar::add-page,QScrollBar::sub-page {background:transparent;}
    QScrollBar#pdfHorizontalScroll:horizontal {background:transparent;}
    QWidget#jobsPage {background:transparent; font-size:12px;}
    QWidget#jobsPage > QLabel#notice {padding:3px 8px;}
    QFrame#jobsProgressPanel,QFrame#jobsInspector {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QFrame#jobsProgressCard,QFrame#jobsSummaryCard,QFrame#jobsCurrentCard {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx; padding:0;}
    QFrame#jobsProgressPanel > QFrame#jobsProgressCard {background:transparent; border:0;}
    QFrame#jobsProgressCard QLabel,QFrame#jobsSummaryCard QLabel,QFrame#jobsCurrentCard QLabel {background:transparent; border:0; padding:0; color:%(secondary)s; font-size:12px;}
    QLabel#jobsTiny {color:%(muted)s; font-size:11px; background:transparent;}
    QLabel#jobsMuted {color:%(secondary)s; font-size:12px; background:transparent;}
    QLabel#jobsStrong {color:%(fg)s; font-size:13px; font-weight:600; background:transparent;}
    QFrame#jobsProgressCard QLabel#jobsStrong {color:%(fg)s; font-size:13px; font-weight:600;}
    QFrame#jobsProgressCard QLabel#jobsTiny {color:%(muted)s; font-size:11px;}
    QTabBar#jobsTabs {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx; padding:3px;}
    QTabBar#jobsTabs::tab {background:transparent; border:0; color:%(secondary)s; padding:8px 17px; font-size:13px;}
    QTabBar#jobsTabs::tab:selected {background:%(nav_selected)s; color:%(fg)s; border:0; border-radius:%(radius_control)spx;}
    QTableView#jobsTable {background:%(panel)s; alternate-background-color:%(alt)s; font-size:12px; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QTableView#jobsTable QHeaderView {font-size:11px;}
    QTableView#jobsTable QHeaderView::section {background:%(header)s; font-size:11px; padding:7px 1px; border:0; border-bottom:1px solid %(line)s; height:24px;}
    QTableView#jobsTable::item {padding:0 10px; border-bottom:1px solid %(soft)s;}
    QSplitter#jobsSplitter::handle:vertical {background:%(line)s; height:6px;}
    QSplitter#jobsSplitter::handle:vertical:hover {background:%(accent)s;}
    QToolButton#jobsInspectorToggle {background:transparent; border:1px solid transparent; padding:2px 7px; color:%(fg)s; font-weight:600;}
    QToolButton#jobsInspectorToggle:hover {background:%(hover)s; border-color:%(line)s;}
    QToolButton#jobsInspectorToggle:focus {border-color:%(focus)s;}
    QFrame#jobsInspector QScrollArea,QFrame#jobsInspector QScrollArea > QWidget > QWidget {background:%(panel)s; border:0;}
    QFrame#jobsInspector QLabel,QWidget#jobsInspectorContent {background:transparent;}
    QLabel#jobsInspectorTitle {font-size:13px; font-weight:600;}
    QLabel#jobsInspectorMeta {color:%(muted)s; font-size:11px;}
    QLabel#jobProblemHeading {color:%(secondary)s; font-weight:600;}
    QFrame#jobProblemCard,QFrame#jobRecommendationCard {background:%(component)s; border:1px solid %(line)s; border-radius:6px;}
    QFrame#jobProblemCard QLabel,QFrame#jobRecommendationCard QLabel {background:transparent;}
    QFrame#jobProblemCard QLabel[problemObject="true"] {font-weight:600;}
    QLabel#jobProblemAction {color:%(accent_alt)s;}
    QFrame#jobsInspector QPushButton {padding:3px 9px; min-height:20px;}
    QFrame#jobsActionStrip {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QFrame#jobsActionStrip QPushButton {font-size:12px; padding:4px 8px; min-height:22px;}
    QFrame#jobsActionStrip QPushButton#jobsClearButton {background:transparent; border:0; color:%(muted)s;}
    QFrame#jobsActionStrip QPushButton#jobsClearButton:hover {color:%(fg)s; background:%(hover)s;}
    QProgressBar#jobsOverallTrack {border:0; border-radius:3px; min-height:9px; max-height:9px; height:9px; background:%(button)s;}
    QProgressBar#jobsProjectTrack {border:0; border-radius:2px; min-height:4px; max-height:4px; height:4px; background:%(button)s;}
    QProgressBar#jobsOverallTrack::chunk,QProgressBar#jobsProjectTrack::chunk {background:%(accent)s; border:0; border-radius:2px;}
    QWidget#transparentContainer,QWidget#systemHead {background:transparent;}
    QWidget#libraryCatalogue QLabel,QFrame#projectPackPanel QLabel,QFrame#systemCard QLabel {background:transparent;}
    QWidget#librarySegments {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QPushButton#librarySegment {background:transparent; color:%(secondary)s; border:0; border-radius:%(radius_control)spx; padding:9px 17px; font-size:12px; font-weight:700; min-height:16px;}
    QPushButton#librarySegment:checked {background:%(selected)s; color:%(accent_alt)s;}
    QWidget#libraryCatalogue QPushButton#primaryButton {padding:10px 14px; border-radius:%(radius_control)spx; font-size:12px; min-height:16px;}
    QLineEdit#librarySearch,QComboBox#librarySort {background:%(component)s; padding:10px 12px; border:1px solid %(line)s; border-radius:%(radius_control)spx; font-size:12px; min-height:16px;}
    QLabel#libraryTiny,QLabel#systemMeta {font-size:11px; color:%(secondary)s;}
    QLabel#libraryNotice,QWidget#libraryCatalogue QLabel#libraryNotice {background:%(button)s; border:1px solid %(line)s; border-radius:%(radius_card)spx; color:%(secondary)s; padding:12px 14px; font-size:12px; min-height:36px;}
    QLabel#librarySection {font-size:13px; font-weight:700; background:transparent; padding:0; margin-bottom:5px;}
    QScrollArea#catalogueScroll,QScrollArea#catalogueScroll>QWidget>QWidget {background:%(bg)s; border:0;}
    QFrame#systemCard {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QFrame#systemCard:hover {border-color:%(check)s;}
    QLabel#systemTitle {font-size:14px; font-weight:700; color:%(fg)s;}
    QPushButton#systemTitle {font-size:14px; font-weight:700; color:%(fg)s; background:transparent; border:0; padding:0; min-height:17px; text-align:left;}
    QPushButton#systemTitle:hover {color:%(accent_alt)s;}
    QToolButton#systemExpand {background:%(button)s; border:1px solid %(line)s; border-radius:%(radius_control)spx; color:%(accent_alt)s; padding:0;}
    QPushButton#smallGhost,QPushButton#dangerButton {background:transparent; border:1px solid %(line)s; border-radius:%(radius_control)spx; padding:6px 9px; min-height:14px; font-size:12px; font-weight:600;}
    QPushButton#smallGhost:hover {background:%(hover)s; border-color:%(accent)s;}
    QPushButton#smallGhost:pressed,QPushButton#smallGhost:checked {background:%(selected)s; border-color:%(accent)s;}
    QPushButton#smallGhost:focus {border-color:%(focus)s;}
    QPushButton#smallGhost:disabled {color:%(muted)s; border-color:%(soft)s; background:transparent;}
    QPushButton#dangerButton {color:%(blocked)s;}
    QPushButton#dangerButton:hover {background:%(hover)s; border-color:%(blocked)s;}
    QPushButton#dangerButton:disabled {color:%(muted)s; border-color:%(soft)s; background:transparent;}
    QFrame#systemChildren {background:%(button)s; border:0; border-top:1px solid %(line)s; border-bottom-left-radius:%(radius_card)spx; border-bottom-right-radius:%(radius_card)spx;}
    QFrame#systemProject {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#systemProject:hover,QFrame#systemProject[match="true"] {background:%(selected)s; border:1px solid %(accent)s;}
    QFrame#systemProject QLabel,QFrame#systemProject QWidget#transparentContainer,QWidget#kitProjectIcon {background:transparent; border:0;}
    QFrame#systemProject QLabel#kitProjectTitle {font-size:13px; font-weight:600; color:%(kit_text)s;}
    QFrame#systemProject QLabel#kitProjectMeta {font-size:12px; color:%(kit_secondary)s;}
    QPushButton#kitSecondaryButton {background:%(kit_action)s; border:1px solid %(kit_line)s; border-radius:%(radius_control)spx; padding:7px 12px; font-size:12px; font-weight:600;}
    QPushButton#kitSecondaryButton[active="true"] {background:%(selected)s; border-color:%(accent)s; color:%(fg)s;}
    QPushButton#kitSecondaryButton:hover {background:%(hover)s; border-color:%(accent)s;}
    QPushButton#kitSecondaryButton:pressed,QPushButton#kitSecondaryButton:checked {background:%(selected)s; border-color:%(accent)s;}
    QPushButton#kitSecondaryButton:focus {border-color:%(focus)s;}
    QPushButton#kitSecondaryButton:disabled {background:%(side)s; color:%(muted)s; border-color:%(soft)s;}
    QFrame#shellHeader QPushButton#kitSecondaryButton {padding:5px 10px; min-height:16px;}
    QLabel#kitStatus {background:transparent; font-size:12px; color:%(kit_secondary)s;}
    QLabel#kitStatus[tone="primary"],QLabel#kitStatus[tone="ready"] {color:%(kit_icon)s;}
    QLabel#kitStatus[tone="partial"] {color:%(kit_partial)s;}
    QLabel#kitStatus[tone="error"] {color:%(kit_error)s;}
    QLabel#kitStatus[tone="running"] {color:%(running)s;}
    QLabel#kitStatus[tone="neutral"] {color:%(kit_secondary)s;}
    QFrame#versionRow QLabel#kitStatus, QFrame#systemProject QLabel#kitStatus {background:transparent;}
    QFrame#versionRow QLabel#kitStatus[tone="primary"],QFrame#systemProject QLabel#kitStatus[tone="ready"] {color:%(kit_icon)s;}
    QFrame#systemProject QLabel#kitStatus[tone="partial"] {color:%(kit_partial)s;}
    QFrame#systemProject QLabel#kitStatus[tone="error"] {color:%(kit_error)s;}
    QFrame#systemProject QLabel#kitStatus[tone="running"] {color:%(running)s;}
    QFrame#systemProject QLabel#kitStatus[tone="neutral"] {color:%(kit_secondary)s;}
    QFrame#kitLoadingWorkspace {background:%(kit_panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#kitLoadingWorkspace QLabel {background:transparent; border:0;}
    QFrame#kitLoadingWorkspace QLabel#kitLoadingTitle {font-size:18px;}
    QFrame#kitLoadingPanel {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#kitLoadingPanel QLabel {background:transparent; border:0;}
    QLabel#kitLoadingTitle {font-size:14px; font-weight:600; color:%(kit_text)s;}
    QLabel#kitLoadingDetail {font-size:12px; color:%(kit_secondary)s;}
    QFrame#kitStorageBar {background:%(kit_panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#kitStorageBar QPushButton#smallGhost,QFrame#kitStorageBar QPushButton#kitSecondaryButton {padding:4px 8px; min-height:20px;}
    QWidget#kitSourcePicker {background:transparent; border:0;}
    QToolButton#sourceChoiceButton {background:transparent; border:1px solid transparent; border-radius:%(radius_control)spx; color:%(kit_text)s; font-size:12px; padding:3px 24px 3px 8px; min-height:18px; text-align:left;}
    QToolButton#sourceChoiceButton:hover {background:%(kit_card)s; border-color:%(kit_line)s;}
    QToolButton#sourceChoiceButton:focus {background:%(kit_card)s; border-color:%(focus)s;}
    QToolButton#sourceChoiceButton::menu-indicator {image:url("%(chevron)s"); width:12px; height:12px; subcontrol-origin:padding; subcontrol-position:right center; right:7px;}
    QToolButton#removeSourceButton {background:transparent; border:1px solid transparent; border-radius:%(radius_control)spx; color:%(kit_secondary)s; padding:2px 3px; min-width:24px; max-width:26px; min-height:22px; font-size:14px; font-weight:600;}
    QToolButton#removeSourceButton:hover {background:%(kit_card)s; border-color:%(kit_line)s; color:%(kit_error)s;}
    QToolButton#removeSourceButton:disabled {background:transparent; border-color:transparent; color:%(muted)s;}
    QPushButton#sourceMenuItem {background:transparent; border:1px solid transparent; border-radius:%(radius_control)spx; color:%(kit_text)s; font-family:%(font_mono)s; font-size:12px; padding:6px 10px; min-height:18px; text-align:left;}
    QPushButton#sourceMenuItem:hover {background:%(hover)s; border-color:%(line)s;}
    QPushButton#sourceMenuItem:checked {background:%(selected)s; border-color:%(accent)s; color:%(fg)s;}
    QToolButton#sourceMenuRemove {background:transparent; border:1px solid transparent; border-radius:%(radius_control)spx; color:%(kit_secondary)s; padding:3px 7px; min-width:24px; min-height:18px; font-weight:600;}
    QToolButton#sourceMenuRemove:hover {background:%(hover)s; border-color:%(line)s; color:%(kit_error)s;}
    QLabel#kitStorageCaption {color:%(kit_secondary)s; font-size:12px; font-weight:600; background:transparent;}
    QLabel#kitStoragePath {color:%(kit_text)s; font-family:%(font_mono)s; font-size:12px; background:transparent;}
    QFrame#kitScanBanner {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QLabel#kitScanText {color:%(kit_secondary)s; font-size:12px; background:transparent;}
    QFrame#kitIndexPanel,QFrame#indexSnapshotHeader {background:%(kit_panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#indexSnapshotHeader QPushButton {padding:6px 4px; font-size:11px;}
    QFrame#indexSnapshotHeader QComboBox {font-size:11px;}
    QPushButton#indexMaintenance::menu-indicator {image:none; width:0px;}
    QFrame#kitIndexPanel QLabel, QWidget#kitIndexBody, QWidget#kitIcon {background:transparent; border:0;}
    QFrame#kitIndexPanel QLabel#kitIndexTitle {font-size:15px; font-weight:600; color:%(kit_text)s;}
    QProgressBar#kitIndexTrack {background:%(kit_track)s; border:0; border-radius:4px; min-height:8px; max-height:8px;}
    QProgressBar#kitIndexTrack::chunk {background:%(accent)s; border:0; border-radius:4px;}
    QProgressBar#kitIndexTrack[quotaState="warn"]::chunk {background:%(partial)s;}
    QProgressBar#kitIndexTrack[quotaState="limit"]::chunk {background:%(blocked)s;}
    QFrame#kitMetric {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#kitMetric[filterCard="true"] {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#kitMetric[filterCard="true"]:hover {border-color:%(accent)s;}
    QFrame#kitMetric[filterCard="true"][active="true"] {background:%(selected)s; border:1px solid %(accent)s;}
    QFrame#kitMetric QLabel#kitMetricValue {background:transparent; color:%(kit_text)s; font-size:24px; font-weight:700;}
    QFrame#kitMetric[filterCard="true"][tone="ready"] QLabel#kitMetricValue {color:%(pill_ready_fg)s;}
    QFrame#kitMetric[filterCard="true"][tone="partial"] QLabel#kitMetricValue {color:%(pill_partial_fg)s;}
    QFrame#kitMetric[filterCard="true"][tone="error"] QLabel#kitMetricValue {color:%(pill_error_fg)s;}
    QFrame#kitMetric[filterCard="true"][tone="running"] QLabel#kitMetricValue {color:%(pill_running_fg)s;}
    QFrame#kitMetric[filterCard="true"][tone="neutral"] QLabel#kitMetricValue {color:%(pill_neutral_fg)s;}
    QFrame#kitMetric QLabel#kitMetricCaption {background:transparent; color:%(kit_secondary)s; font-size:12px;}
    QScrollArea#kitOverviewScroll {background:%(kit_panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QWidget#kitOverviewBody {background:%(kit_panel)s; border:0;}
    QWidget#kitOverviewBody QLabel {background:transparent;}
    QLabel#kitOverviewTitle {color:%(kit_text)s; font-size:18px; font-weight:600;}
    QLabel#childTitle {font-size:12px; font-weight:600;}
    QLabel#childDescription {font-size:10px; color:%(secondary)s;}
    QTableView#libraryProjectTable {border:1px solid %(line)s; border-radius:%(radius_card)spx; background:%(panel)s; font-size:12px;}
    QTableView#libraryProjectTable QHeaderView::section {background:%(button)s; color:%(secondary)s; font-size:10px; font-weight:600; padding:7px 8px; border:0; border-bottom:1px solid %(line)s;}
    QSplitter#catalogueSplitter::handle:horizontal {background:%(line)s; margin:4px 3px;}
    QSplitter#catalogueSplitter::handle:horizontal:hover {background:%(accent)s;}
    QFrame#catalogueNavigation,QFrame#catalogueSystemHeader {background:%(kit_panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QLabel#catalogueSystemTitle {font-size:14px; font-weight:600; color:%(kit_text)s;}
    QListWidget#catalogueSlices,QListWidget#catalogueSystems {background:transparent; border:0; outline:0;}
    QListWidget#catalogueSlices::item,QListWidget#catalogueSystems::item {border-radius:%(radius_control)spx; padding:4px 8px;}
    QListWidget#catalogueSlices::item:hover,QListWidget#catalogueSystems::item:hover {background:%(hover)s;}
    QListWidget#catalogueSlices::item:selected,QListWidget#catalogueSystems::item:selected {background:%(selected)s; color:%(accent_alt)s;}
    QWidget#libraryCatalogue QLineEdit#librarySearch,QWidget#libraryCatalogue QComboBox#librarySort,
    QWidget#libraryCatalogue QPushButton#primaryButton {padding:6px 9px; min-height:18px;}
    QPushButton#catalogueProjectActions,QPushButton#catalogueSystemAction {padding:5px 8px; min-height:18px;}
    QPushButton#catalogueProjectActions {min-width:28px; font-size:16px;}
    QFrame#projectPackPanel {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QFrame#versionRow {background:%(button)s; border:1px solid %(line)s; border-radius:%(radius_control)spx;}
    QFrame#versionRow[selected="true"] {background:%(selected)s; border-color:%(accent)s;}
    QFrame#versionRow QLabel {background:transparent;}
    QWidget#projectTabs {background:transparent; border:0;}
    QFrame#projectDivider {background:%(line)s; border:0;}
    QPushButton#projectTab {background:%(button)s; border:1px solid %(line)s; border-radius:%(radius_control)spx; padding:7px 9px; min-height:14px; font-size:12px; font-weight:600;}
    QPushButton#projectTab:checked {background:%(selected)s; border-color:%(accent)s; color:%(accent_alt)s;}
    QLabel#projectPackTitle {font-size:19px; font-weight:700; background:transparent;}
    QLabel#projectPackMeta {font-size:11px; color:%(secondary)s; background:transparent;}
    QPushButton#breadcrumb {background:transparent; color:%(accent_alt)s; border:0; padding:0; min-height:16px; font-size:12px;}
    QTreeWidget#versionsTable {background:%(button)s; border:0; border-radius:%(radius_card)spx;}
    QTreeWidget#versionsTable::item {min-height:48px; border-bottom:1px solid %(line)s;}
    QWidget#rawPreview {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QWidget#rawPreview QLabel {background:transparent;}
    QTabBar#rawContextTabs {background:transparent; border:0; border-bottom:1px solid %(kit_line)s;}
    QTabBar#rawContextTabs::tab, QPushButton#kitNetworkTab, QPushButton#kitTiaTab {
        background:transparent; color:%(kit_secondary)s; border:0;
        border-bottom:2px solid %(kit_line)s; padding:5px 8px; min-height:20px;
    }
    QTabBar#rawContextTabs::tab:selected, QPushButton#kitNetworkTab:checked, QPushButton#kitTiaTab:checked {
        color:%(accent)s; border-bottom-color:%(accent)s; font-weight:600;
    }
    QTabBar#rawContextTabs::tab:hover, QPushButton#kitNetworkTab:hover, QPushButton#kitTiaTab:hover {color:%(kit_text)s;}
    QLabel#rawContextChip {color:%(kit_secondary)s; font-size:11px; background:transparent;}
    QLabel#rawContextBadge {background:%(kit_card)s; color:%(kit_secondary)s; font-size:11px;
        border:1px solid %(kit_line)s; border-radius:%(radius_pill)spx; padding:2px 8px;}
    QLabel#rawContextBadge[primary="true"] {background:%(selected)s; color:%(kit_text)s;
        border-color:%(accent)s; font-weight:600;}
    QLabel#rawContextBadge[mono="true"] {font-family:%(font_mono)s; color:%(kit_text)s;}
    QFrame#rawPassportCard {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#rawPassportCard QLabel {background:transparent; font-size:12px;}
    QLabel#rawPassportTitle {color:%(kit_secondary)s; font-size:11px; font-weight:700; letter-spacing:0.4px;}
    QLabel#rawPassportKey {color:%(kit_secondary)s; font-size:12px;}
    QLabel#rawPassportValue {color:%(kit_text)s; font-size:12px;}
    QLabel#rawPassportStrong {color:%(kit_text)s; font-size:12px; font-weight:600;}
    QLabel#rawPassportAccent {color:%(accent)s; font-size:12px; font-weight:700;}
    QLabel#rawPassportMono {color:%(kit_text)s; font-family:%(font_mono)s; font-size:12px;}
    QPushButton#rawPassportLink {background:transparent; border:0; color:%(accent)s; font-size:12px; font-weight:600; padding:0;}
    QPushButton#rawPassportLink:hover {text-decoration:underline;}
    QPushButton#rawTypeChip,QPushButton[rawHeaderAction="true"] {background:%(kit_action)s; border:1px solid %(kit_line)s; color:%(kit_text)s; padding:3px 8px; font-size:12px; min-height:18px;}
    QPushButton#rawTypeChip {border-radius:%(radius_pill)spx; padding:2px 6px;}
    QPushButton[rawHeaderAction="true"] {border-radius:%(radius_control)spx; padding:2px 6px; font-size:11px;}
    QWidget#rawObjectHeading QLabel#statusPill {padding:2px 6px; font-size:10px;}
    QPushButton#rawTypeChip:hover,QPushButton#rawTypeChip:focus,QPushButton[rawHeaderAction="true"]:hover,QPushButton[rawHeaderAction="true"]:focus {border-color:%(accent)s;}
    QPushButton#rawTypeChip:checked {background:%(pill_ready_bg)s; border-color:%(pill_ready_border)s; color:%(pill_ready_fg)s;}
    QPushButton#projectFilterChip {background:%(kit_action)s; border:1px solid %(kit_line)s; border-radius:%(radius_pill)spx; color:%(kit_text)s; padding:3px 8px; font-size:12px; min-height:18px;}
    QWidget#kitSourcePicker QPushButton#projectFilterChip {padding:3px 5px;}
    QPushButton#projectFilterChip:hover:enabled,QPushButton#projectFilterChip:focus {border-color:%(accent)s;}
    QPushButton#projectFilterChip:checked {background:%(pill_ready_bg)s; border-color:%(pill_ready_border)s; color:%(pill_ready_fg)s;}
    QPushButton#projectFilterChip:disabled {color:%(muted)s;}
    QSplitter#projectsSplitter::handle:horizontal {background:%(line)s;}
    QSplitter#projectsSplitter::handle:horizontal:hover {background:%(accent)s;}
    QFrame#projectInspector {background:%(kit_panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#projectInspector QLabel {background:transparent; font-size:12px;}
    QFrame#projectInspector QLabel#projectInspectorTitle {font-size:15px; font-weight:700;}
    QFrame#projectInspector QLabel#projectInspectorCaption {color:%(secondary)s; font-size:11px;}
    QLabel#projectInspectorCardTitle {font-weight:600;}
    QFrame#projectInspector QPushButton#smallGhost {padding:0; font-size:16px;}
    QFrame#projectInspector QPushButton#kitSecondaryButton,QFrame#projectInspector QPushButton#primaryButton {min-height:18px; padding:4px 8px;}
    QScrollArea#projectInspectorScroll,QScrollArea#projectInspectorScroll > QWidget {background:transparent; border:0;}
    QFrame#projectInspectorCard,QFrame#projectInspectorPathCard {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_control)spx;}
    QFrame#projectInspectorBlockerCard {background:%(pill_error_bg)s; border:1px solid %(pill_error_border)s; border-radius:%(radius_control)spx;}
    QFrame#projectInspectorBlockerCard QLabel#projectInspectorCardTitle {color:%(pill_error_fg)s;}
    QPushButton[rawHeaderAction="true"]:disabled {color:%(kit_secondary)s;}
    QFrame#kitCompareHeader {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#kitCompareHeader QLabel {background:transparent; border:0;}
    QLabel#kitCompareTitle {color:%(kit_text)s; font-size:17px; font-weight:600;}
    QLabel#kitCompareNotice {color:%(kit_secondary)s; font-size:12px;}
    QLabel#kitCompareCounter {background:transparent; color:%(kit_secondary)s; font-size:12px;}
    QPushButton#kitCompareAllBtn {background:%(kit_action)s; border:1px solid %(kit_line)s; border-radius:%(radius_control)spx; color:%(kit_secondary)s; padding:6px 12px; min-height:19px; font-size:12px; font-weight:600;}
    QPushButton#kitCompareAllBtn:hover {border-color:%(accent)s; color:%(kit_text)s;}
    QPushButton#kitCompareAllBtn:checked {background:%(selected)s; border-color:%(accent)s; color:%(fg)s;}
    QTreeWidget#kitCompareTree,QTreeWidget#backupFileCompareTree,QTreeWidget#backupEngCompareTree {background:%(kit_panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QTreeWidget#kitCompareTree::item,QTreeWidget#backupFileCompareTree::item,QTreeWidget#backupEngCompareTree::item {min-height:28px; border:0; border-bottom:1px solid %(soft)s; padding:3px 8px;}
    QPlainTextEdit#kitCompareDiff,QPlainTextEdit#backupFileCompareDiff,QPlainTextEdit#backupEngCompareDiff,QPlainTextEdit#backupSbsOld,QPlainTextEdit#backupSbsNew {background:%(panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx; font-family:%(font_mono)s; font-size:13px;}
    QFrame#backupCompactChip[filterCard="true"] {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_control)spx;}
    QFrame#backupCompactChip[filterCard="true"]:hover {border-color:%(accent)s;}
    QFrame#backupCompactChip[filterCard="true"][active="true"] {background:%(selected)s; border:1px solid %(accent)s;}
    QFrame#backupCompactChip QLabel#kitMetricValue {background:transparent; color:%(kit_text)s; font-size:15px; font-weight:700;}
    QFrame#backupCompactChip[filterCard="true"][tone="ready"] QLabel#kitMetricValue {color:%(pill_ready_fg)s;}
    QFrame#backupCompactChip[filterCard="true"][tone="partial"] QLabel#kitMetricValue {color:%(pill_partial_fg)s;}
    QFrame#backupCompactChip[filterCard="true"][tone="error"] QLabel#kitMetricValue {color:%(pill_error_fg)s;}
    QFrame#backupCompactChip[filterCard="true"][tone="running"] QLabel#kitMetricValue {color:%(pill_running_fg)s;}
    QFrame#backupCompactChip[filterCard="true"][tone="neutral"] QLabel#kitMetricValue {color:%(pill_neutral_fg)s;}
    QFrame#backupCompactChip QLabel#kitMetricCaption {background:transparent; color:%(kit_secondary)s; font-size:12px;}
    QLabel#backupSideHeader {background:%(kit_card)s; color:%(kit_secondary)s; border:1px solid %(kit_line)s; border-radius:%(radius_control)spx; padding:4px 10px; font-size:11px; font-weight:600;}
    QPushButton#backupSegBtn {background:%(kit_action)s; border:1px solid %(kit_line)s; border-radius:%(radius_control)spx; color:%(kit_secondary)s; padding:4px 9px; min-height:18px; font-size:12px; font-weight:600;}
    QPushButton#backupSegBtn:hover {border-color:%(accent)s; color:%(kit_text)s;}
    QPushButton#backupSegBtn:checked {background:%(selected)s; border-color:%(accent)s; color:%(kit_text)s;}
    QPushButton#backupSegBtn:disabled {color:%(muted)s; border-color:%(soft)s;}
    QFrame#backupInspectorPanel {background:%(kit_panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#backupInspectorPanel QLabel {background:transparent;}
    QLabel#backupInspectorTitle {color:%(kit_text)s; background:transparent; font-size:15px; font-weight:700;}
    QLabel#backupInspectorSub {color:%(kit_secondary)s; background:transparent; font-size:12px;}
    QLabel#backupSectionCaption {color:%(kit_secondary)s; background:transparent; font-size:11px; font-weight:700; letter-spacing:0.3px;}
    QFrame#kitTiaProperties {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QGraphicsView#tiaEvidenceCanvas {background:%(kit_bg)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#kitTiaProperties QLabel {background:transparent; border:0;}
    QLabel#kitTiaPropertiesTitle {color:%(kit_text)s; font-size:14px; font-weight:600;}
    QLabel#kitTiaPropertyLabel {color:%(kit_secondary)s; font-size:12px;}
    QLabel#kitTiaPropertyValue {color:%(kit_text)s; font-size:12px;}
    QFrame#kitTiaHeader {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#kitTiaHeader QLabel {background:transparent; border:0;}
    QLabel#kitTiaHeaderTitle {color:%(kit_text)s; font-size:15px; font-weight:600;}
    QLabel#kitTiaHeaderMeta {color:%(kit_secondary)s; font-size:12px;}
    QLabel#kitTiaHeaderStatus {color:%(kit_icon)s; font-size:11px;}
    QFrame#kitTiaSwitch {background:transparent; border:0; border-bottom:1px solid %(kit_line)s;}
    QWidget#kitTablePanel, QFrame#kitSourceToolbar {
        background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;
    }
    QWidget#kitTablePanel QLabel, QFrame#kitSourceToolbar QLabel {background:transparent; border:0;}
    QLabel#kitSourceTitle {color:%(kit_text)s; font-size:14px; font-weight:600;}
    QLabel#kitSourceStats {color:%(kit_secondary)s; font-size:12px;}
    QPushButton#kitNetworkZoom {background:%(kit_action)s; border:1px solid %(kit_line)s;
        border-radius:%(radius_control)spx; min-width:30px; max-width:32px; min-height:28px; padding:2px;}
    QPushButton#kitNetworkZoom:disabled {color:%(muted)s; background:%(kit_panel)s;}
    QWidget#rawTreePane QLabel#muted,QWidget#sourcePager QLabel#muted {font-size:11px;}
    QWidget#sourcePager QPushButton, QWidget#awlNavigator QPushButton {padding:3px 7px; min-height:20px;}
    QWidget#awlNavigator QComboBox {padding:3px 11px 3px 5px; min-height:20px;}
    QWidget#sourcePager QPushButton#sourcePageArrow, QWidget#awlNavigator QPushButton#sourcePageArrow {padding:3px 0;}
    QScrollArea#awlNetworkStream {background:%(kit_bg)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QWidget#awlStreamContent {background:transparent;}
    QFrame#awlNetworkSection {background:transparent; border:0; border-bottom:1px solid %(kit_line)s;}
    QFrame#awlNetworkHeader {background:%(kit_card)s; border:0; border-bottom:1px solid %(kit_line)s;}
    QFrame#awlNetworkHeader QLabel {background:transparent; border:0;}
    QPushButton#awlNetworkToggle {background:transparent; border:0; color:%(kit_secondary)s;
        min-width:20px; max-width:20px; min-height:20px; padding:0; font-size:13px;}
    QPushButton#awlNetworkToggle:hover {color:%(kit_icon)s;}
    QLabel#awlNetworkTag {color:%(kit_icon)s; font-family:Consolas,"Courier New",monospace; font-size:12px; font-weight:700;}
    QLabel#awlNetworkTitle {color:%(kit_text)s; font-size:13px; font-weight:600;}
    QLabel#awlNetworkMeta {color:%(kit_secondary)s; font-size:11px;}
    QLabel#awlNetworkBadge {background:%(pill_partial_bg)s; color:%(pill_partial_fg)s; border-radius:4px; padding:1px 6px; font-size:11px; font-weight:600;}
    QLabel#awlNetworkNote {color:%(kit_secondary)s; font-size:12px; background:transparent;}
    QPlainTextEdit#awlNetworkCode {background:%(kit_panel)s; color:%(kit_text)s; border:1px solid %(kit_line)s; border-radius:%(radius_control)spx; font-family:Consolas,"Courier New",monospace; font-size:13px;}
    QWidget#sourcePager QLineEdit,QWidget#sourcePager QSpinBox {padding:3px 6px;}
    QTreeView#rawProjectTree {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QTreeView#rawProjectTree::item {border:0; border-radius:%(radius_control)spx; padding:2px; min-height:24px;}
    QTableView#rawEngineeringTable {background:%(panel)s; border-radius:%(radius_card)spx; font-size:12px;}
    QTableView#rawEngineeringTable QHeaderView::section {padding:10px 12px 10px 24px; font-size:11px;}
    QFrame#libraryNav {border-bottom:1px solid %(line)s; background:transparent;}
    QPushButton#libraryNavTab {background:transparent; border:1px solid transparent; border-radius:%(radius_control)spx; padding:10px 15px; color:%(secondary)s;}
    QPushButton#libraryNavTab:checked {background:%(selected)s; color:%(accent)s; border-color:%(line)s;}
    QWidget#rackFace {padding:0; border:0; background:transparent;}
    QFrame#hardwareOverviewHeader {background:%(kit_panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#hardwareOverviewHeader QLabel {background:transparent; border:0;}
    QScrollArea#rackRailScroll {background:%(kit_bg)s; border:0;}
    QFrame#hardwareStationCard {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#hardwareStationCard:hover {border-color:%(kit_icon)s;}
    QFrame#hardwareStationCard QLabel {background:transparent; border:0;}
    QFrame#hardwareStationCard QLabel#kitProjectTitle {color:%(kit_text)s; font-size:15px; font-weight:600;}
    QFrame#hardwareStationCard QLabel#kitProjectMeta {color:%(kit_secondary)s; font-size:12px;}
    QFrame#rackPanel,QFrame#kitRackProperties {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#rackPanel QLabel,QFrame#kitRackProperties QLabel {background:transparent;}
    QLabel#kitRackSelected {color:%(kit_icon)s; font-size:11px; font-weight:600;}
    QFrame#moduleRail {background:%(kit_bg)s; border-top:5px solid %(kit_line)s; border-bottom:5px solid %(kit_line)s; border-radius:4px;}
    QScrollArea#rackDiagram {background:transparent; border:0;}
    QPushButton#rackModule {background:%(panel)s; border:1px solid %(line)s; border-top:4px solid %(accent)s; border-radius:%(radius_control)spx; padding:12px 8px; min-height:120px; min-width:100px; font-size:12px; text-align:left;}
    QPushButton#rackModule:hover {background:%(selected)s; border-color:%(accent)s;}
    QTreeWidget#indexTree,QTreeWidget#transferTree,QTreeWidget#sourceSelectionTree {border-radius:%(radius_card)spx; background:%(panel)s; font-size:12px;}
    QTreeWidget#indexTree::item,QTreeWidget#transferTree::item,QTreeWidget#sourceSelectionTree::item {min-height:30px; padding:4px 9px; border:0; border-bottom:1px solid %(soft)s;}
    QFrame#indexMetric {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QLabel#indexMetricValue {font-size:25px; font-weight:700;}
    QFrame#transferStrip,QFrame#transferFooter {background:%(component)s; border:1px solid %(line)s; border-radius:%(radius_control)spx;}
    QFrame#transferStrip QLabel,QFrame#transferFooter QLabel {background:transparent; border:0;}
    QFrame#archiveReview {background:%(component)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QFrame#archiveReview QLabel {background:transparent; border:0;}
    QFrame#transferCard {background:%(button)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QFrame#transferCard QLabel {background:transparent; border:0;}
    QFrame#transferCard[selected="true"] {background:%(selected)s; border:1px solid %(accent)s;}
    QLabel#transferCardStatus,QLabel#transferGuidance,QLabel#selectionSummary,QLabel#transferEmptyState {color:%(secondary)s; background:transparent;}
    QLabel#transferEmptyState {padding:14px 4px; font-size:12px;}
    QLabel#transferCardWarning {color:%(pill_partial_fg)s; font-size:11px; font-weight:600; background:transparent;}
    QFrame#transferCard[interactive="true"] {background:%(button)s; border:1px solid %(line)s;}
    QFrame#transferCard[conflictTone="ready"] {border:1px solid %(pill_ready_border)s; border-left:3px solid %(ready)s;}
    QFrame#transferCard[conflictTone="running"] {border:1px solid %(pill_running_border)s; border-left:3px solid %(running)s;}
    QFrame#transferCard[conflictTone="partial"] {border:1px solid %(pill_partial_border)s; border-left:3px solid %(partial)s;}
    QFrame#transferCard[conflictTone="error"] {border:1px solid %(pill_error_border)s; border-left:3px solid %(blocked)s;}
    QFrame#transferCard[conflictTone="neutral"] {border:1px solid %(line)s; border-left:3px solid %(pill_neutral_border)s;}
    QComboBox#transferPolicy {background:%(panel)s; border:1px solid %(line)s; padding:4px 8px; min-height:20px;}
    QComboBox#transferPolicy:hover,QComboBox#transferPolicy:focus {border:1px solid %(accent)s;}
    QLabel#transferActionLabel {color:%(secondary)s; font-size:12px; font-weight:600;}
    QLabel#indexSelectionValue {font-size:20px; font-weight:700; color:%(fg)s; background:transparent;}
    QLabel#transferStageTitle {color:%(fg)s; font-weight:600; background:transparent;}
    QLabel#rawIntegrityWarning {color:%(partial)s; background:transparent; padding:2px 0;}
    QFrame#workflowPanel {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QFrame#workflowPanel QLabel {background:transparent; border:0;}
    QDialog#libraryDialog {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx;}
    QLabel#dialogTitle {font-size:19px; font-weight:700; background:transparent;}
    QDialog#libraryDialog QLabel {background:transparent;}
    QScrollArea#notReadyScroll,QScrollArea#notReadyScroll>QWidget>QWidget {background:transparent; border:0;}
    QFrame#notReadyReasonCard {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#notReadyReasonCard QLabel {background:transparent; border:0;}
    QLabel#notReadyReasonTitle {color:%(kit_text)s; font-size:13px; font-weight:600;}
    QFrame#notReadyReasonCard QLabel#notReadyReasonBadge {background:%(pill_error_bg)s; border:1px solid %(pill_error_border)s; border-radius:%(radius_pill)spx; color:%(pill_error_fg)s; font-size:11px; font-weight:600; padding:2px 8px;}
    QLabel#notReadyProjectName {color:%(kit_text)s; font-size:12px;}
    QLabel#notReadyProjectPath {color:%(kit_secondary)s; font-family:%(font_mono)s; font-size:11px;}
    QListWidget#systemPicker {background:%(panel)s; border:0;}
    QListWidget#systemPicker::item {background:%(button)s; color:%(fg)s; border:1px solid %(line)s; border-radius:%(radius_control)spx; margin:3px 0; padding:12px 10px; font-size:12px; min-height:19px;}
    QListWidget#systemPicker::item:selected,QListWidget#systemPicker::item:selected:!active {background:%(selected)s; color:%(fg)s; border-color:%(accent)s;}
    QTreeWidget#signalTraceTree {background:%(panel)s; border:1px solid %(line)s; border-radius:%(radius_card)spx; font-size:12px; outline:0;}
    QTreeWidget#signalTraceTree::item {min-height:24px; padding:3px 6px; border:0; border-left:3px solid transparent; color:%(fg)s;}
    QTreeWidget#signalTraceTree::item:hover {background:%(hover)s; color:%(fg)s;}
    QTreeWidget#signalTraceTree::item:selected,QTreeWidget#signalTraceTree::item:selected:!active {background:%(selected)s; color:%(fg)s; border-left:3px solid %(accent)s;}
    QFrame#chatPresetCard {background:%(kit_card)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#chatPresetCard:hover {border-color:%(accent)s;}
    QFrame#chatPresetCard[selected="true"] {background:%(selected)s; border:1px solid %(accent)s;}
    QFrame#chatPresetCard QRadioButton {background:transparent; color:%(kit_text)s; font-size:13px; font-weight:600; spacing:8px;}
    QFrame#chatPresetCard QLabel#chatPresetMeta {background:transparent; border:0; color:%(kit_secondary)s; font-size:11px;}
    QFrame#chatQuotaPanel {background:%(kit_panel)s; border:1px solid %(kit_line)s; border-radius:%(radius_card)spx;}
    QFrame#chatQuotaPanel QLabel#chatQuotaHeading {background:transparent; border:0; color:%(kit_text)s; font-size:13px; font-weight:600;}
    QFrame#chatQuotaPanel QLabel#chatQuotaLabel {background:transparent; border:0; color:%(kit_secondary)s; font-size:11px; font-weight:600;}
    QFrame#chatQuotaPanel QLabel#chatQuotaValue {background:transparent; border:0; color:%(kit_text)s; font-size:11px;}
    QFrame#chatQuotaPanel QLabel#chatStructurePreview {background:%(component)s; border:1px solid %(kit_line)s; border-radius:%(radius_control)spx; color:%(kit_secondary)s; font-family:%(font_mono)s; font-size:11px; padding:7px 9px;}
    QLabel#statusPill,QFrame QLabel#statusPill,QWidget QLabel#statusPill,QLabel[pill="true"],QFrame QLabel[pill="true"] {background:%(pill_neutral_bg)s; border:1px solid %(pill_neutral_border)s; border-radius:%(radius_pill)spx; color:%(pill_neutral_fg)s; font-size:11px; font-weight:600; padding:2px 8px;}
    QLabel#statusPill[tone="ready"],QLabel#statusPill[tone="primary"],QFrame QLabel#statusPill[tone="ready"],QFrame QLabel#statusPill[tone="primary"],QWidget QLabel#statusPill[tone="ready"],QWidget QLabel#statusPill[tone="primary"],QLabel[pill="true"][tone="ready"],QLabel[pill="true"][tone="primary"],QFrame QLabel[pill="true"][tone="ready"],QFrame QLabel[pill="true"][tone="primary"] {background:%(pill_ready_bg)s; border:1px solid %(pill_ready_border)s; color:%(pill_ready_fg)s;}
    QLabel#statusPill[tone="partial"],QFrame QLabel#statusPill[tone="partial"],QWidget QLabel#statusPill[tone="partial"],QLabel[pill="true"][tone="partial"],QFrame QLabel[pill="true"][tone="partial"] {background:%(pill_partial_bg)s; border:1px solid %(pill_partial_border)s; color:%(pill_partial_fg)s;}
    QLabel#statusPill[tone="error"],QLabel#statusPill[tone="blocked"],QFrame QLabel#statusPill[tone="error"],QFrame QLabel#statusPill[tone="blocked"],QWidget QLabel#statusPill[tone="error"],QWidget QLabel#statusPill[tone="blocked"],QLabel[pill="true"][tone="error"],QLabel[pill="true"][tone="blocked"],QFrame QLabel[pill="true"][tone="error"],QFrame QLabel[pill="true"][tone="blocked"] {background:%(pill_error_bg)s; border:1px solid %(pill_error_border)s; color:%(pill_error_fg)s;}
    QLabel#statusPill[tone="running"],QFrame QLabel#statusPill[tone="running"],QWidget QLabel#statusPill[tone="running"],QLabel[pill="true"][tone="running"],QFrame QLabel[pill="true"][tone="running"] {background:%(pill_running_bg)s; border:1px solid %(pill_running_border)s; color:%(pill_running_fg)s;}
    QLabel#statusPill[tone="neutral"],QFrame QLabel#statusPill[tone="neutral"],QWidget QLabel#statusPill[tone="neutral"],QLabel[pill="true"][tone="neutral"],QFrame QLabel[pill="true"][tone="neutral"] {background:%(pill_neutral_bg)s; border:1px solid %(pill_neutral_border)s; color:%(pill_neutral_fg)s;}
    QLabel#transferStep,QFrame#workflowPanel QLabel#transferStep {background:%(button)s; border:1px solid %(line)s; border-radius:%(radius_control)spx; color:%(secondary)s; padding:4px 8px; font-size:12px;}
    QLabel#transferStep[state="active"],QFrame#workflowPanel QLabel#transferStep[state="active"] {background:%(primary_bg)s; border:1px solid %(primary_bg)s; color:%(primary_fg)s; font-weight:600;}
    QLabel#transferStep[state="done"],QFrame#workflowPanel QLabel#transferStep[state="done"] {background:%(pill_ready_bg)s; border:1px solid %(pill_ready_border)s; color:%(pill_ready_fg)s; font-weight:600;}
    QLabel#archiveVerification,QFrame#archiveReview QLabel#archiveVerification,QFrame#workflowPanel QLabel#archiveVerification {background:%(pill_neutral_bg)s; border:1px solid %(pill_neutral_border)s; border-radius:%(radius_pill)spx; color:%(pill_neutral_fg)s; font-size:11px; font-weight:600; padding:2px 8px;}
    QLabel#archiveVerification[tone="ready"],QFrame#archiveReview QLabel#archiveVerification[tone="ready"],QFrame#workflowPanel QLabel#archiveVerification[tone="ready"] {background:%(pill_ready_bg)s; border:1px solid %(pill_ready_border)s; color:%(pill_ready_fg)s;}
    QLabel#archiveVerification[tone="running"],QFrame#archiveReview QLabel#archiveVerification[tone="running"],QFrame#workflowPanel QLabel#archiveVerification[tone="running"] {background:%(pill_running_bg)s; border:1px solid %(pill_running_border)s; color:%(pill_running_fg)s;}
    QLabel#archiveVerification[tone="error"],QFrame#archiveReview QLabel#archiveVerification[tone="error"],QFrame#workflowPanel QLabel#archiveVerification[tone="error"] {background:%(pill_error_bg)s; border:1px solid %(pill_error_border)s; color:%(pill_error_fg)s;}
    QLabel#transferConflictTag,QFrame#transferCard QLabel#transferConflictTag,QFrame#archiveReview QLabel#transferConflictTag,QFrame#workflowPanel QLabel#transferConflictTag,QDialog#libraryDialog QLabel#transferConflictTag {background:%(pill_neutral_bg)s; border:1px solid %(pill_neutral_border)s; border-radius:%(radius_pill)spx; color:%(pill_neutral_fg)s; font-size:11px; font-weight:600; padding:2px 8px;}
    QLabel#transferConflictTag[tone="ready"],QFrame#transferCard QLabel#transferConflictTag[tone="ready"],QFrame#archiveReview QLabel#transferConflictTag[tone="ready"],QFrame#workflowPanel QLabel#transferConflictTag[tone="ready"],QDialog#libraryDialog QLabel#transferConflictTag[tone="ready"] {background:%(pill_ready_bg)s; border:1px solid %(pill_ready_border)s; color:%(pill_ready_fg)s;}
    QLabel#transferConflictTag[tone="running"],QFrame#transferCard QLabel#transferConflictTag[tone="running"],QFrame#archiveReview QLabel#transferConflictTag[tone="running"],QFrame#workflowPanel QLabel#transferConflictTag[tone="running"],QDialog#libraryDialog QLabel#transferConflictTag[tone="running"] {background:%(pill_running_bg)s; border:1px solid %(pill_running_border)s; color:%(pill_running_fg)s;}
    QLabel#transferConflictTag[tone="partial"],QFrame#transferCard QLabel#transferConflictTag[tone="partial"],QFrame#archiveReview QLabel#transferConflictTag[tone="partial"],QFrame#workflowPanel QLabel#transferConflictTag[tone="partial"],QDialog#libraryDialog QLabel#transferConflictTag[tone="partial"] {background:%(pill_partial_bg)s; border:1px solid %(pill_partial_border)s; color:%(pill_partial_fg)s;}
    QLabel#transferConflictTag[tone="error"],QFrame#transferCard QLabel#transferConflictTag[tone="error"],QFrame#archiveReview QLabel#transferConflictTag[tone="error"],QFrame#workflowPanel QLabel#transferConflictTag[tone="error"],QDialog#libraryDialog QLabel#transferConflictTag[tone="error"] {background:%(pill_error_bg)s; border:1px solid %(pill_error_border)s; color:%(pill_error_fg)s;}
    QLabel#transferConflictTag[tone="neutral"],QFrame#transferCard QLabel#transferConflictTag[tone="neutral"],QFrame#archiveReview QLabel#transferConflictTag[tone="neutral"],QFrame#workflowPanel QLabel#transferConflictTag[tone="neutral"],QDialog#libraryDialog QLabel#transferConflictTag[tone="neutral"] {background:%(pill_neutral_bg)s; border:1px solid %(pill_neutral_border)s; color:%(pill_neutral_fg)s;}
    ''' % p
