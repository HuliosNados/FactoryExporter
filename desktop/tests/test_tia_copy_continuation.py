import unittest


class CopyContinuationTests(unittest.TestCase):
    def test_finished_predecessors_allow_only_paused_clean_queue(self):
        from tools.continue_authorized_tia_copies import continuation_state
        report={'selected_job_ids':['a','b'],'results':[
            {'job_id':'a','state':'PARTIAL','cleanup_proven':True},
            {'job_id':'b','state':'FAILED','cleanup_proven':True}]}
        self.assertEqual(continuation_state(report,{'mode':'paused','error':None},False),'READY')
        self.assertEqual(continuation_state(report,{'mode':'running','error':None},True),'WAIT')
        self.assertEqual(continuation_state(report,{'mode':'paused','error':'CLEANUP'},False),'MANUAL')

    def test_user_stop_never_automatically_resumes_native(self):
        from tools.continue_authorized_tia_copies import continuation_state
        for state in ('CANCELLED','INTERRUPTED'):
            report={'selected_job_ids':['a'],'results':[{'job_id':'a','state':state,'cleanup_proven':True}]}
            self.assertEqual(continuation_state(report,{'mode':'paused','error':None},False),'MANUAL')

    def test_incomplete_stopped_driver_leaves_copies_waiting(self):
        from tools.continue_authorized_tia_copies import continuation_state
        report={'selected_job_ids':['a','b'],'results':[{'job_id':'a','state':'PARTIAL','cleanup_proven':True}]}
        self.assertEqual(continuation_state(report,{'mode':'paused','error':None},False),'MANUAL')


if __name__=='__main__':unittest.main()
