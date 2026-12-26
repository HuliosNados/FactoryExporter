"""Operator-visible v0.5.5 corrections, isolated in-memory UI snapshots."""
import os,tempfile,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from factory_desktop.ui.window import MainWindow
from factory_desktop.ui.jobs_progress import JobsProgressBar
from test_jobs_design import fixture_progress

class V055UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.settings=patch.object(MainWindow,'save_ui_settings',return_value=None);self.settings.start();self.addCleanup(self.settings.stop)
        self.w=MainWindow(Path(self.tmp.name),auto_load=False);self.w.refresh_progress=lambda:None
        self.w.set_animations(False);self.w.resize(1366,768);self.w.show_page(3);self.w.show()
        self.w.apply_operator_progress(fixture_progress());self.app.processEvents();self.addCleanup(self.w.close)
    def choose(self,n):
        self.w.job_table.setCurrentIndex(self.w.job_proxy.index(n,0));self.app.processEvents()
    def test_selection_shows_processed_repeat_remove_and_waiting_remove(self):
        self.choose(2)
        self.assertTrue(self.w.job_repeat_button.isVisible())
        self.assertTrue(self.w.job_remove_button.isVisible())
        self.choose(1)
        self.assertFalse(self.w.job_repeat_button.isVisible())
        self.assertTrue(self.w.job_remove_button.isVisible())
        self.choose(0)
        self.assertFalse(self.w.job_repeat_button.isVisible());self.assertFalse(self.w.job_remove_button.isVisible())
    def test_pending_resume_is_not_removable_or_repeatable(self):
        snap,progress,history=fixture_progress();snap['rows'][2]['pending_resume']=True
        self.w.apply_operator_progress((snap,progress,history));self.choose(2)
        self.assertFalse(self.w.job_repeat_button.isVisible());self.assertFalse(self.w.job_remove_button.isVisible())
    def test_jump_scrolls_without_destroying_other_selection(self):
        self.choose(1);selected=self.w.job_proxy.record(self.w.job_table.currentIndex())['job_id']
        self.w.jump_to_current_job();self.app.processEvents()
        self.assertEqual(self.w.job_proxy.record(self.w.job_table.currentIndex())['job_id'],selected)
        self.assertEqual(self.w.job_table.focus_job_id,'0')
        QTest.qWait(410)
        self.assertIsNone(self.w.job_table.focus_job_id)
    def test_completed_queue_has_nonmodal_breakdown_and_addition_hides_it(self):
        snap,progress,history=fixture_progress()
        for row,state in zip(snap['rows'],('SUCCEEDED','PARTIAL','FAILED')):row['state']=state
        snap['control'].update(mode='idle',current_job_id=None,started_utc='2026-11-20T01:00:00+00:00',finished_utc='2026-11-20T02:02:03+00:00')
        from coordinator.progress import batch_progress
        progress.update(batch_progress(snap['rows']));self.w.apply_operator_progress((snap,progress,history));self.app.processEvents()
        panel=getattr(self.w,'queue_completion_panel',None)
        self.assertIsNotNone(panel)
        self.assertTrue(panel.isVisible())
        self.assertEqual(self.w.overall_progress_title.text(),'Очередь обработана')
        self.assertIn('01:02:03',self.w.overall_progress_summary.text())
        self.assertEqual(sum(self.w._queue_result_counts.values()),3)
        snap['rows'][1]['state']='QUEUED';progress.update(batch_progress(snap['rows']))
        self.w.apply_operator_progress((snap,progress,history));self.app.processEvents()
        self.assertFalse(panel.isVisible());self.assertEqual(snap['control']['mode'],'idle')
    def test_adaptive_track_uses_width_and_counts_paused_as_unfinished(self):
        bar=JobsProgressBar(9);bar.resize(1000,9)
        rows=[dict(job_id=str(n),state='SUCCEEDED') for n in range(5)]
        bar.set_segments(rows,None)
        self.assertEqual(getattr(bar,'layout_mode',lambda:'missing')(),'segmented')
        bar.set_segments(rows*20,None)
        self.assertEqual(bar.layout_mode(),'continuous')
        bar.resize(80,9);bar.set_segments(rows,None);self.assertEqual(bar.layout_mode(),'continuous')
        rows[0].update(state='CANCELLED',pending_resume=True);bar.set_segments(rows,None)
        self.assertEqual(bar.segments[0][0],'waiting')
    def test_theme_reveal_is_nonblocking_and_respects_reduced_motion(self):
        self.choose(1);index=self.w.job_table.currentIndex();size=self.w.size()
        self.w.set_animations(True)
        with patch('factory_desktop.ui.motion._system_motion_enabled',return_value=True):self.w.toggle_theme()
        reveal=getattr(self.w,'_theme_reveal',None)
        self.assertIsNotNone(reveal)
        self.assertTrue(reveal.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertEqual(reveal.animation.duration(),700)
        self.assertEqual(self.w.job_table.currentIndex(),index);self.assertEqual(self.w.size(),size)
        self.w.set_animations(False);self.assertIsNone(getattr(self.w,'_theme_reveal',None))
        self.w.toggle_theme();self.assertIsNone(getattr(self.w,'_theme_reveal',None))
    def test_theme_circle_reveals_actual_controls_and_falls_back_without_snapshot(self):
        self.w.set_animations(True)
        with patch('factory_desktop.ui.motion._system_motion_enabled',return_value=True):self.w.toggle_theme()
        reveal=self.w._theme_reveal;self.assertIsNotNone(reveal)
        reveal.animation.pause();reveal._advance(.65);reveal.hide();self.app.processEvents()
        expected=self.w.grab().toImage();reveal.show();self.app.processEvents();actual=self.w.grab().toImage()
        button=self.w.sidebar_theme_button
        point=button.mapTo(self.w,button.rect().topLeft())
        from PySide6.QtCore import QRect
        rect=QRect(point,button.size()).adjusted(2,2,-2,-2)
        self.assertEqual(actual.copy(rect),expected.copy(rect))
        reveal.finish()
        with patch.object(self.w,'grab',side_effect=MemoryError):self.w.toggle_theme()
        self.assertIsNone(self.w._theme_reveal)

    def test_theme_reveal_handles_hidpi_capture_latency_and_settings_shows_windows_hint(self):
        from factory_desktop.ui import theme_reveal
        self.assertGreaterEqual(theme_reveal.FIRST_CAPTURE_BUDGET_SECONDS, 0.50)
        self.assertGreaterEqual(theme_reveal.TOTAL_CAPTURE_BUDGET_SECONDS, 0.90)
        self.w.set_animations(True)

        # Simulate a HiDPI laptop where each grab() takes 0.20s (0.40s total, previously dropped at 0.12s/0.25s).
        fake_now = [10.0]
        real_grab = self.w.grab
        def slow_grab():
            result = real_grab()
            fake_now[0] += 0.20
            return result
        with patch('factory_desktop.ui.motion._system_motion_enabled', return_value=True), \
             patch.object(self.w, 'grab', side_effect=slow_grab), \
             patch('factory_desktop.ui.theme_reveal.time.monotonic', side_effect=lambda: fake_now[0]):
            self.w.toggle_theme()
        self.assertIsNotNone(self.w._theme_reveal)
        self.w._theme_reveal.finish()

        # Genuinely stalled capture (>0.90s) still falls back cleanly to instant theme change.
        fake_now[0] = 20.0
        def stalled_grab():
            result = real_grab()
            fake_now[0] += 0.60
            return result
        with patch('factory_desktop.ui.motion._system_motion_enabled', return_value=True), \
             patch.object(self.w, 'grab', side_effect=stalled_grab), \
             patch('factory_desktop.ui.theme_reveal.time.monotonic', side_effect=lambda: fake_now[0]):
            self.w.toggle_theme()
        self.assertIsNone(self.w._theme_reveal)

        # Settings screen surfaces a muted hint when Windows animation effects are turned off.
        with patch('factory_desktop.ui.motion._system_motion_enabled', return_value=False):
            self.w._refresh_animations_hint()
            self.assertFalse(self.w.animations_system_hint.isHidden())
            self.assertIn('Windows', self.w.animations_system_hint.text())
        with patch('factory_desktop.ui.motion._system_motion_enabled', return_value=True):
            self.w._refresh_animations_hint()
            self.assertTrue(self.w.animations_system_hint.isHidden())
    def test_confirmed_object_name_is_used_and_raw_route_stays_in_tooltip(self):
        from factory_desktop.ui.jobs_v01 import display_row
        row=dict(job_id='x',state='RUNNING',execution_kind='NATIVE',source_format='TIA_PORTAL',
                 details=dict(current_object='/Project/Devices[0]/Items[7]',current_object_path='/Project/Devices[0]/Items[7]',current_object_name='Экран дозирования'))
        shown=display_row(row)
        self.assertEqual(shown['stage_detail'],'Экран дозирования')
        self.assertIn('Items[7]',shown['_tooltips']['queue_stage'])
        del row['details']['current_object_name'];self.assertNotIn('Items[',display_row(row)['stage_detail'])
    def test_active_background_transitions_without_changing_selected_project(self):
        self.choose(2);self.w.set_animations(True)
        snap,progress,history=fixture_progress()
        snap['rows'][0]['state']='SUCCEEDED';snap['rows'][1]['state']='RUNNING';snap['control']['current_job_id']='1'
        with patch('factory_desktop.ui.motion._system_motion_enabled',return_value=True):
            self.w.apply_operator_progress((snap,progress,history))
            animation=self.w.job_table.active_animation
            self.assertEqual(animation.duration(),250)
            animation.setCurrentTime(125)
            strength=self.w.job_table.active_strength('1',True)
            self.assertGreater(strength,0);self.assertLess(strength,1)
            animation.setCurrentTime(250)
            self.assertEqual(self.w.job_table.active_strength('1',True),1)
        self.assertEqual(self.w.job_proxy.record(self.w.job_table.currentIndex())['job_id'],'2')

if __name__=='__main__':unittest.main()
