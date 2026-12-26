"""Deterministic two-connection projection races; only synthetic temporary jobs."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coordinator.cli import demo_request
from coordinator.files import read_json, within
from coordinator.lock import ExecutionLock
from coordinator.store import JobStore


class ProjectionConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace=Path(self.tmp.name)
        self.first=JobStore(self.workspace)
        self.addCleanup(self.first.db.close)
        self.identifier=demo_request()['request_id']
        doc=demo_request()
        doc['request_id']=self.identifier
        self.first.accept(doc)
        self.second=JobStore(self.workspace)
        self.addCleanup(self.second.db.close)

    def projection(self):
        return read_json(within(self.workspace,f'state/jobs/status/{self.identifier}.json'))

    def pending(self,kind='status',identifier=None):
        return self.first.db.execute('SELECT 1 FROM json_projections WHERE kind=? AND id=?',
                                     (kind,identifier or self.identifier)).fetchone() is not None

    def guard(self):
        guard=ExecutionLock(self.workspace)
        guard.path=within(self.workspace,'state/jobs/projection.lock')
        return guard

    def test_busy_projection_guard_preserves_pending_without_native_lock(self):
        with self.guard():
            result=self.second.progress(self.identifier,processed=2)
            self.assertTrue(self.pending())
            self.assertNotIn('processed',self.projection()['details'])
            self.assertEqual(result['details']['processed'],2)
        # A held native lock does not impede JSON publication.
        with ExecutionLock(self.workspace):
            self.first.replay_projections()
        self.assertFalse(self.pending())
        self.assertEqual(self.projection()['details']['processed'],2)

    def test_new_progress_during_old_write_is_republished_instead_of_lost(self):
        original=self.first._write_projection
        raced=[]
        def write(kind,identifier,value):
            if kind=='status' and not raced:
                raced.append(True)
                self.second.progress(self.identifier,processed=9)
                self.assertTrue(self.pending())
            return original(kind,identifier,value)
        with patch.object(self.first,'_write_projection',side_effect=write):
            self.first.progress(self.identifier,processed=1)
        actual=self.projection()
        self.assertEqual(actual['details']['processed'],9)
        self.assertEqual(actual['seq'],self.second.status(self.identifier)['seq'])
        self.assertFalse(self.pending())

    def test_crash_after_stale_write_keeps_newer_pending_for_restart(self):
        original=self.first._write_projection
        def write(kind,identifier,value):
            if kind=='status':
                self.second.progress(self.identifier,processed=10)
                original(kind,identifier,value)
                raise RuntimeError('synthetic process interruption')
            return original(kind,identifier,value)
        with patch.object(self.first,'_write_projection',side_effect=write):
            with self.assertRaisesRegex(RuntimeError,'synthetic'):
                self.first.progress(self.identifier,processed=1)
        self.assertTrue(self.pending())
        with JobStore(self.workspace) as restarted:
            restarted.replay_projections()
        self.assertEqual(self.projection()['details']['processed'],10)
        self.assertFalse(self.pending())

    def test_pause_update_cannot_be_acknowledged_as_old_payload(self):
        original=self.first._write_projection
        raced=[]
        def write(kind,identifier,value):
            if kind=='pause' and not raced:
                raced.append(True)
                self.second.pause_queue(self.identifier,'NEW_REASON')
            return original(kind,identifier,value)
        with patch.object(self.first,'_write_projection',side_effect=write):
            self.first.pause_queue(self.identifier,'OLD_REASON')
        actual=read_json(within(self.workspace,'state/jobs/pauses/queue.json'))
        self.assertEqual(actual['reason'],'NEW_REASON')
        self.assertFalse(self.pending('pause','queue'))

    def test_pause_clear_racing_old_write_is_published_as_null(self):
        original=self.first._write_projection
        raced=[]
        def write(kind,identifier,value):
            if kind=='pause' and not raced:
                raced.append(True)
                self.second.clear_queue_pause()
            return original(kind,identifier,value)
        with patch.object(self.first,'_write_projection',side_effect=write):
            self.first.pause_queue(self.identifier,'OLD_REASON')
        self.assertIsNone(read_json(within(self.workspace,'state/jobs/pauses/queue.json')))
        self.assertFalse(self.pending('pause','queue'))

    def test_failed_file_write_retains_pending_for_retry(self):
        with patch.object(self.first,'_write_projection',return_value=False):
            self.first.progress(self.identifier,processed=3)
        self.assertTrue(self.pending())
        self.first.replay_projections()
        self.assertEqual(self.projection()['details']['processed'],3)
        self.assertFalse(self.pending())


if __name__=='__main__':
    unittest.main()
