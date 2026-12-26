"""Visible Qt acceptance for v0.4. Reads projects and history without starting export."""
import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import Qt, QEventLoop, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from factory_desktop.ui.window import MainWindow


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.workspace=args.workspace.resolve()
    args.output=args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    def stage(value):
        with (args.output/'visible-smoke-stages.log').open('a',encoding='utf-8') as stream:
            stream.write(value+'\n')
    stage('application')
    app = QApplication.instance() or QApplication([])
    app.setStyle('Fusion')
    if os.name == 'nt':
        QFontDatabase.addApplicationFont(os.path.join(os.environ['WINDIR'], 'Fonts', 'arial.ttf'))
    stage('construct-window')
    window = MainWindow(args.workspace, auto_load=False)
    stage('show-window')
    window.set_animations(False)
    window.show()
    started = time.monotonic()
    window.refresh()
    stage('reading-catalog')
    until = time.monotonic() + 120
    loop=QEventLoop()
    window.tasks.idle.connect(loop.quit)
    timeout=QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    timeout.start(120000)
    loop.exec()
    timeout.stop()
    window.tasks.idle.disconnect(loop.quit)
    assert not window.loading and not window.tasks.active, window.local_log[-3:]
    assert window.project_model.rows, 'Select a workspace with at least one project.'
    stage('catalog-ready')
    seconds = round(time.monotonic()-started, 3)
    report = {'platform': app.platformName(), 'kind': 'WINDOWS_GUI' if app.platformName() == 'windows' else 'OFFLINE_GUI',
              'catalog_seconds': seconds, 'projects': len(window.project_model.rows),
              'native_exports_started': 0, 'steps': [], 'screenshots': []}
    try:
        index = window.project_proxy.index(0, 0)
        window.project_table.scrollTo(index)
        app.processEvents()
        stage('mouse-click')
        QTest.mouseClick(window.project_table.viewport(), Qt.MouseButton.LeftButton,
                         pos=window.project_table.visualRect(index).center())
        stage('mouse-click-returned')
        assert len(window.selected_projects()) == 1, 'Mouse click must toggle project checkbox.'
        selected = window.selected_projects()[0]
        report['steps'].append('mouse_checkbox')
        window.project_search.setText('случайная_строка_для_проверки')
        assert not window.project_proxy.visible_projects()
        assert len(window.selected_projects()) == 1
        report['steps'].append('search_preserves_hidden_selection')
        window.project_search.clear()
        other = next(name for name in ('TIA','Simatic Manager','WinCC','STARTER') if name != selected['environment'])
        window.environment_filter.setCurrentText(other)
        assert not window.selected_projects()
        window.environment_filter.setCurrentText('Все')
        assert not window.selected_projects()
        report['steps'].append('environment_discards_incompatible_selection')
        for column in range(1, 5):
            window.project_table.sortByColumn(column, Qt.SortOrder.DescendingOrder)
            window.project_table.sortByColumn(column, Qt.SortOrder.AscendingOrder)
        window.project_table.sortByColumn(1, Qt.SortOrder.AscendingOrder)
        report['steps'].append('four_column_sort_both_directions')
        for source_row, record in enumerate(window.project_model.visible_rows):
            if record.get('components') and '_parent' not in record:
                index = window.project_proxy.mapFromSource(window.project_model.index(source_row, 1))
                window.project_table.setCurrentIndex(index)
                count = window.project_model.rowCount()
                QTest.keyClick(window.project_table, Qt.Key.Key_Right)
                assert window.project_model.rowCount() > count
                assert window.project_table.currentIndex().isValid()
                QTest.keyClick(window.project_table, Qt.Key.Key_Left)
                assert window.project_model.rowCount() == count
                report['steps'].append('known_components_keyboard_expand_collapse')
                break
        stage('rendering-themes')
        for theme in ('dark', 'light'):
            window.set_theme(theme)
            for width,height in ((1366,768),(1920,1080)):
                window.resize(width,height)
                app.processEvents()
                QTest.qWait(30)
                screenshot = args.output/f'windows-projects-{theme}-{width}.png'
                assert window.grab().save(str(screenshot))
                report['screenshots'].append(str(screenshot))
        stage('navigation')
        window.nav.setCurrentRow(1)
        assert window.pages.currentIndex() == 3
        assert window.overall_progress_bar is not window.progress_bar
        window.nav.setCurrentRow(3)
        assert window.pages.currentIndex() == 7
        window.resize(1366,768)
        app.processEvents()
        screenshot = args.output/'windows-settings-light-1366.png'
        assert window.grab().save(str(screenshot))
        report['screenshots'].append(str(screenshot))
        window.nav.setCurrentRow(0)
        report['steps'].append('four_page_navigation_and_two_progress_bars')
        report['passed'] = True
    finally:
        window.set_theme('dark')
        window.set_animations(True)
        window.close()
        while window.tasks.active and time.monotonic() < until:
            app.processEvents()
            QTest.qWait(20)
        (args.output/'WINDOWS_GUI_SMOKE.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
