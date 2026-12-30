"""Visible movement stays smooth while public progress remains factual."""
import os,tempfile,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from pathlib import Path
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from factory_desktop.ui.window import MainWindow
from factory_desktop.ui.jobs_progress import JobsProgressBar

class FrameMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.system=patch('factory_desktop.ui.motion._system_motion_enabled',return_value=True);self.system.start();self.addCleanup(self.system.stop)
        from factory_desktop.ui.motion import set_motion_enabled
        set_motion_enabled(True);self.addCleanup(lambda:set_motion_enabled(True))
    def test_target_is_immediate_but_visible_fill_passes_intermediate_positions(self):
        bar=JobsProgressBar(9);bar.resize(600,9);bar.setRange(0,100);bar.show();self.addCleanup(bar.close)
        bar.show_progress(0);bar.show_progress(80)
        self.assertEqual(bar.value(),80)
        self.assertLess(getattr(bar,'visual_fraction',lambda:1.0)(),.8)
        QTest.qWait(100)
        fraction=bar.visual_fraction();self.assertGreater(fraction,0);self.assertLess(fraction,.8)
        QTest.qWait(400);self.assertAlmostEqual(bar.visual_fraction(),.8,places=4)
    def test_segments_interpolate_and_reduced_motion_finishes_immediately(self):
        bar=JobsProgressBar(9);bar.resize(600,9);bar.show();self.addCleanup(bar.close)
        rows=[dict(job_id='a',state='QUEUED'),dict(job_id='b',state='QUEUED')]
        bar.set_segments(rows,None);rows[0]['state']='SUCCEEDED';bar.set_segments(rows,None)
        self.assertEqual(bar.segments[0][0],'done')
        self.assertLess(getattr(bar,'segment_fraction',lambda n:1.0)(0),1)
        from factory_desktop.ui.motion import set_motion_enabled
        set_motion_enabled(False)
        self.assertEqual(bar.segment_fraction(0),1)
        self.assertFalse(bar._animation.isActive())
    def test_busy_frames_are_not_limited_to_twenty_and_stop_when_hidden(self):
        bar=JobsProgressBar(4);bar.resize(600,4);bar.show_busy();bar.show();self.addCleanup(bar.close)
        frames=[]
        if hasattr(bar._animation,'frame'):bar._animation.frame.connect(lambda now:frames.append(now))
        QTest.qWait(220)
        self.assertGreater(len(frames),5)
        bar.hide();self.assertFalse(bar._animation.isActive())
    def test_theme_button_has_current_theme_tooltip_and_distinct_theme_icon(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(MainWindow,'save_ui_settings'):
            w=MainWindow(Path(folder),auto_load=False);self.addCleanup(w.close)
            w.set_theme('dark');self.assertEqual(w.sidebar_theme_button.text(),'');self.assertEqual(w.sidebar_theme_button.toolTip(),'Тема оформления: Тёмная')
            first=w.sidebar_theme_button.icon();self.assertFalse(first.isNull())
            w.set_theme('light');self.assertEqual(w.sidebar_theme_button.text(),'');self.assertEqual(w.sidebar_theme_button.toolTip(),'Тема оформления: Светлая')
            self.assertFalse(w.sidebar_theme_button.icon().isNull())
            self.assertNotEqual(first.cacheKey(),w.sidebar_theme_button.icon().cacheKey())
    def test_redundant_window_requests_are_coalesced_to_screen_frame_budget(self):
        from factory_desktop.ui.frame_motion import FrameTicker
        bar=JobsProgressBar(4);bar.show();self.addCleanup(bar.close)
        ticker=FrameTicker(bar);frames=[];ticker.frame.connect(frames.append)
        for hz,low,high in ((144,42,45),(60,17,20)):
            ticker.stop();frames.clear();ticker.start()
            with patch('factory_desktop.ui.frame_motion.screen_period',return_value=1/hz,create=True),patch('factory_desktop.ui.frame_motion.time.monotonic',side_effect=[n/1000 for n in range(300)]):
                for _ in range(300):ticker._pulse()
            self.assertGreaterEqual(len(frames),low);self.assertLessEqual(len(frames),high)
        ticker.stop()

    def test_page_transition_avoids_graphics_opacity_effect_and_busy_icon_uses_ticker(self):
        from factory_desktop.ui.ui_kit import BusyIcon
        with tempfile.TemporaryDirectory() as folder, patch.object(MainWindow, 'save_ui_settings'):
            w = MainWindow(Path(folder), auto_load=False)
            self.addCleanup(w.close)
            w.resize(1024, 700)
            w.show()
            w.show_page(3)
            self.assertIsNone(w.pages.graphicsEffect())
            w.clear_page_transition()
            icon = BusyIcon(w)
            icon.show()
            self.assertTrue(icon._ticker.isActive())
            icon.hide()
            self.assertFalse(icon._ticker.isActive())

    def test_live_export_displays_current_object_and_volume_for_native_reader(self):
        from coordinator.progress import PHASES, batch_progress
        self.assertIn('NATIVE_READER_READING', PHASES)
        self.assertIn('NATIVE_READER_WRITING', PHASES)
        with tempfile.TemporaryDirectory() as folder, patch.object(MainWindow, 'save_ui_settings'):
            w = MainWindow(Path(folder), auto_load=False)
            self.addCleanup(w.close)
            w.set_animations(False)
            w.show_page(3)
            rows = [dict(
                job_id='nr-1', name='DemoClassic', state='RUNNING', execution_kind='NATIVE',
                source_format='STEP7_CLASSIC', classic_engine='native_reader', position=1, entry_id='nr-1',
                pending_resume=False, source_path='C:/Synthetic/DemoClassic.s7p',
                details=dict(
                    phase='NATIVE_READER_WRITING', classic_native_job_path='work/classic/native_r1234567890ab',
                    current_program='CPU315', current_object='FC10',
                    processed=30, total=100, remaining=70, exported=30, errors=0, progress_unit='блоков',
                ),
            )]
            snap = dict(rows=rows, control=dict(mode='running', current_job_id='nr-1', started_utc=None, finished_utc=None, error=None))
            prog = batch_progress(rows)
            prog.update(operator=snap, managed=True, name='Очередь выгрузки', rows=rows)
            w.apply_operator_progress((snap, prog, []))
            self.assertIn('FC10', w.current_object.text())
            self.assertIn('30 из 100 блоков (30%)', w.progress_details.text())
            self.assertIn('30 / 100 блоков (30%)', w.worker_status_label.text())
            self.assertIn('FC10', w.worker_status_label.text())
            self.assertEqual(w.progress_bar.maximum(), 100)
            self.assertEqual(w.progress_bar.value(), 30)

if __name__=='__main__':unittest.main()
