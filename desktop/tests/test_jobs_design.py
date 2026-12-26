"""Approved Jobs geometry and current identity, using in-memory fixture snapshots."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPoint,Qt
from PySide6.QtWidgets import QApplication
from coordinator.progress import batch_progress
from factory_desktop.ui.window import MainWindow
from factory_desktop.ui.theme import palette


def fixture_progress():
    rows=[]
    for index,(name,state) in enumerate((('КМ16 · линия упаковки','RUNNING'),('КМ5','QUEUED'),('КМ8','PARTIAL'))):
        rows.append(dict(job_id=str(index),name=name,state=state,execution_kind='SIMULATED',
                         position=index+1,entry_id=str(index),pending_resume=False,source_path='fixture/'+name,
                         details=dict(processed=2,total=4,remaining=2,current_object='FB42',phase='RUNNING')))
    snapshot=dict(rows=rows,control=dict(mode='running',current_job_id='0',started_utc=None,finished_utc=None,error=None))
    progress=batch_progress(rows);progress.update(operator=snapshot,managed=True,name='Очередь выгрузки',rows=rows)
    return snapshot,progress,[]


class JobsDesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.save=patch.object(MainWindow,'save_ui_settings',return_value=None);self.save.start();self.addCleanup(self.save.stop)
        self.window=MainWindow(Path(self.tmp.name),auto_load=False)
        self.window.resize(1366,768);self.window.set_animations(False)
        self.window.refresh_progress=lambda:None
        self.window.show_page(3);self.window.show()
        self.window.apply_operator_progress(fixture_progress());self.app.processEvents()
        self.addCleanup(self.window.close)

    def test_full_width_cards_are_stacked_and_keep_thin_tracks(self):
        w=self.window
        first=w.overall_progress_bar.mapTo(w.queue_cards,QPoint(0,0))
        second=w.progress_bar.mapTo(w.queue_cards,QPoint(0,0))
        self.assertGreater(second.y(),first.y())
        self.assertGreater(w.overall_progress_bar.width(),w.queue_cards.width()*.90)
        self.assertEqual(w.overall_progress_bar.height(),9)
        self.assertEqual(w.progress_bar.height(),4)

    def test_history_keeps_both_progress_cards_visible(self):
        self.window.job_tabs.setCurrentIndex(1);self.app.processEvents()
        self.assertTrue(self.window.queue_cards.isVisible())
        self.assertTrue(self.window.overall_progress_bar.isVisible())
        self.assertTrue(self.window.progress_bar.isVisible())
        self.assertTrue(self.window.queue_pause_button.isVisible())

    def test_queue_actions_are_below_table_in_one_strip(self):
        w=self.window
        bottom=w.job_table.mapTo(w.pages,QPoint(0,w.job_table.height())).y()
        for button in (w.queue_pause_button,w.queue_skip_button,w.queue_clear_button):
            self.assertGreaterEqual(button.mapTo(w.pages,QPoint()).y(),bottom)
        self.assertIs(w.queue_pause_button.parentWidget(),w.queue_clear_button.parentWidget())

    def test_selection_does_not_replace_current_card_or_claimed_identity(self):
        w=self.window;title=w.progress_title.text()
        w.job_table.setCurrentIndex(w.job_proxy.index(1,0));self.app.processEvents()
        self.assertEqual(w.progress_title.text(),title)
        self.assertEqual([row['job_id'] for row in w.job_model.rows if row.get('claimed')],['0'])

    def test_active_accent_survives_selecting_another_row_in_both_themes(self):
        w=self.window
        for theme in ('dark','light'):
            w.set_theme(theme);w.job_table.setCurrentIndex(w.job_proxy.index(1,0));self.app.processEvents()
            image=w.job_table.viewport().grab().toImage()
            active=w.job_table.visualRect(w.job_proxy.index(0,0));selected=w.job_table.visualRect(w.job_proxy.index(1,0))
            colors=palette(theme)
            self.assertEqual(image.pixelColor(active.x()+1,active.center().y()).name().upper(),colors['accent'].upper())
            self.assertEqual(image.pixelColor(active.x()+10,active.center().y()).name().upper(),colors.get('jobs_active',colors['selected']).upper())
            self.assertNotEqual(image.pixelColor(selected.x()+10,selected.center().y()),image.pixelColor(active.x()+10,active.center().y()))

    def test_table_is_read_only_compact_and_numeric_headers_align_right(self):
        from PySide6.QtWidgets import QAbstractItemView
        w=self.window
        self.assertEqual(w.job_table.verticalHeader().defaultSectionSize(),46)
        self.assertEqual(w.job_table.editTriggers(),QAbstractItemView.EditTrigger.NoEditTriggers)
        self.assertTrue(w.job_model.headerData(4,Qt.Orientation.Horizontal,Qt.ItemDataRole.TextAlignmentRole)&Qt.AlignmentFlag.AlignRight)

    def test_unknown_tia_progress_is_indeterminate_and_internal_paths_are_tooltips(self):
        snapshot,progress,history=fixture_progress()
        row=snapshot['rows'][0]
        row.update(execution_kind='NATIVE',source_format='TIA_PORTAL',exact_version='17')
        row['details'].update(tia_native_run='fixture',current_object='/Project/Devices[0]/Items[2]/Blocks[7]')
        progress.update(batch_progress(snapshot['rows']))
        self.window.apply_operator_progress((snapshot,progress,history));self.app.processEvents()
        self.assertEqual(self.window.progress_bar.maximum(),0)
        self.assertNotIn('Items[',self.window.progress_details.text())
        self.assertNotIn('Items[',self.window.worker_status_label.text())

    def test_com_wait_is_visible_in_card_table_and_global_status(self):
        snapshot,progress,history=fixture_progress()
        row=snapshot['rows'][0]
        row['worker_status']='Довыгрузка · ожидание Siemens COM (00:00:12)'
        progress.update(batch_progress(snapshot['rows']))
        progress['current']['worker_status']=row['worker_status']
        self.window.apply_operator_progress((snapshot,progress,history))
        self.assertIn('ожидание Siemens COM',self.window.current_stage.text())
        self.assertIn('ожидание Siemens COM',self.window.job_model.rows[0]['queue_stage'])
        self.assertIn('ожидание Siemens COM',self.window.worker_status_label.text())

    def test_queued_current_shows_pause_reason_without_export_animation(self):
        snapshot,progress,history=fixture_progress()
        row=snapshot['rows'][0]
        row.update(state='QUEUED',details={})
        progress.update(batch_progress(snapshot['rows']))
        from factory_desktop.services.export_progress import queue_pause_status
        progress['queue_pause_message']=queue_pause_status(dict(reason='CLASSIC_NATIVE_DISABLED',retry_utc=None),snapshot['rows'],'')
        self.window.apply_operator_progress((snapshot,progress,history));self.app.processEvents()
        self.assertIn('Classic отключена',self.window.current_stage.text())
        self.assertIn('Classic отключена',self.window.job_model.rows[0]['queue_stage'])
        self.assertIn('Classic отключена',self.window.worker_status_label.text())
        self.assertEqual(self.window.progress_bar.maximum(),100)
        self.assertFalse(self.window.progress_bar._animated)
        self.assertFalse(self.window.overall_progress_bar._animated)
        self.assertFalse(self.window.current_dot.live)

    def test_active_tracks_use_jobs_mockup_colors_in_both_themes(self):
        from factory_desktop.ui.jobs_progress import JobsProgressBar
        bar=JobsProgressBar(9,self.window);bar.resize(600,9)
        self.addCleanup(bar.close)
        for theme in ('dark','light'):
            self.window.set_theme(theme)
            bar.set_segments([dict(job_id='active',state='RUNNING',counts=dict(total=10,remaining=5)),
                              dict(job_id='wait',state='QUEUED')],'active')
            self.assertEqual(bar.grab().toImage().pixelColor(20,4).name(),'#489f9f')
            bar.set_segments([dict(job_id='active',state='RUNNING'),dict(job_id='wait',state='QUEUED')],'active')
            with patch('factory_desktop.ui.motion.motion_enabled',return_value=False):
                self.assertEqual(bar.grab().toImage().pixelColor(160,4).name(),'#459d9f')
            bar.segments=None;bar.show_busy()
            with patch('factory_desktop.ui.motion.motion_enabled',return_value=False):
                self.assertEqual(bar.grab().toImage().pixelColor(300,4).name(),'#459d9f')


if __name__=='__main__':unittest.main()
