"""Pure bounded timeout planning fixtures; no adapter or Siemens invocation."""
import copy
import unittest

from coordinator.tia_continuation import plan_timeout_continuation


def cleanup(path='/Project/Devices[0]/SoftwareContainerOwner/ProgramInstance/TagFolder/TagTables[0]/Tags[2]/@Name',
            native_type='Siemens.Engineering.Hmi.Tag.Tag'):
    return dict(timed_out=True,timeout_reason='TOTAL_TIMEOUT',stopped=False,
                assigned_processes_terminated=True,job_process_ids_after=[],
                pre_registration_portal_cleanup_unknown=False,portal_cleanup_proven=True,
                active_operation=dict(phase='ATTRIBUTE_READ',native_path=path,
                                      object_record=dict(native_type=native_type)))


class TiaContinuationTests(unittest.TestCase):
    def setUp(self):
        self.request={'execution_kind':'NATIVE','source':{'format':'TIA_PORTAL','exact_version':'15.1'}}

    def plan(self,watchdog=None,**kw):
        kw.setdefault('verified_object_ids',[])
        return plan_timeout_continuation(self.request,watchdog or cleanup(),
                                         evidence_verified=True,source_unchanged=True,**kw)

    def test_existing_verified_exports_block_unsupported_identity_resume(self):
        plan=self.plan(verified_object_ids=['already-exported'])
        self.assertFalse(plan['ready'])
        self.assertEqual(plan['blocker'],'TIA_CONTINUATION_NONV13_IDENTITY_SKIP_UNSUPPORTED')
        self.assertEqual(plan['topics'],['HMI_TAGS'])
        self.assertEqual(plan['steps'],[])
        self.assertFalse(plan['identity_skip_supported'])

    def test_no_successful_prefix_allows_only_one_interrupted_topic_once(self):
        plan=self.plan()
        self.assertTrue(plan['ready'])
        self.assertEqual(plan['topics'],['HMI_TAGS'])
        self.assertEqual(len(plan['steps']),1)
        step=plan['steps'][0]
        self.assertEqual(step['traversal_scope'],'SOFTWARE')
        self.assertEqual(step['software_topic'],'HMI_TAGS')
        self.assertEqual(step['worker_total_timeout_seconds'],300)
        self.assertEqual(step['worker_open_timeout_seconds'],180)
        self.assertEqual(step['worker_operation_timeout_seconds'],60)
        self.assertEqual(plan['max_extra_native_calls'],1)
        self.assertEqual(plan['primary_timeout_seconds'],3600)

    def test_textlist_path_selects_textlists_only(self):
        plan=self.plan(cleanup('/Project/Devices[0]/ProgramInstance/TextLists[63]/@Family',
                               'Siemens.Engineering.Hmi.TextGraphicList.TextList'))
        self.assertEqual(plan['topics'],['HMI_TEXT_LISTS'])

    def test_project_graphics_has_no_supported_software_topic(self):
        plan=self.plan(cleanup('/Project/Graphics[44]/@IpAddress',
                               'Siemens.Engineering.Hmi.Globalization.MultiLingualGraphic'))
        self.assertFalse(plan['ready'])
        self.assertEqual(plan['blocker'],'TIA_CONTINUATION_INTERRUPTED_TOPIC_UNSUPPORTED')
        self.assertFalse(plan['topics'])

    def test_proven_journal_timeout_supplies_topic_but_regular_observations_do_not(self):
        watch=cleanup('/','Siemens.Engineering.Project')
        rows=[{'status':'INVENTORIED_ONLY','native_path':'/Project/BlockGroup/Blocks[2]'},
              {'status':'TIMEOUT','native_path':'/Project/ScreenFolder/Screens[3]'}]
        plan=self.plan(watch,observations=rows)
        self.assertEqual(plan['topics'],['HMI_SCREENS'])
        self.assertTrue(plan['ready'])

    def test_conflicting_interrupted_topics_are_not_fanned_out(self):
        plan=self.plan(observations=[{'status':'TIMEOUT','native_path':'/Project/TextLists[0]'}])
        self.assertFalse(plan['ready'])
        self.assertEqual(plan['blocker'],'TIA_CONTINUATION_MULTIPLE_INTERRUPTED_TOPICS')
        self.assertFalse(plan['steps'])

    def test_attempted_topic_cannot_loop(self):
        plan=self.plan(attempted_topics=['HMI_TAGS'])
        self.assertFalse(plan['ready'])
        self.assertEqual(plan['blocker'],'TIA_CONTINUATION_TOPIC_ALREADY_ATTEMPTED')

    def test_other_topic_attempt_also_exhausts_one_call_budget(self):
        self.assertEqual(self.plan(attempted_topics=['HMI_TEXT_LISTS'])['blocker'],
                         'TIA_CONTINUATION_CALL_BUDGET_EXHAUSTED')

    def test_unknown_prefix_or_observed_successes_never_assume_empty_prefix(self):
        self.assertEqual(self.plan(verified_object_ids=None)['blocker'],
                         'TIA_CONTINUATION_VERIFIED_PREFIX_UNKNOWN')
        self.assertEqual(self.plan(observations=[{'status':'EXPORTED','object_id':'prior'}])['blocker'],
                         'TIA_CONTINUATION_NONV13_IDENTITY_SKIP_UNSUPPORTED')

    def test_v13_is_not_claimed_to_be_topic_continuable(self):
        self.request['source']['exact_version']='13'
        self.assertEqual(self.plan()['blocker'],'TIA_CONTINUATION_V13_TOPIC_RESUME_UNSUPPORTED')

    def test_memory_limit_does_not_use_total_timeout_policy(self):
        watch=cleanup();watch['timeout_reason']='JOB_MEMORY_EARLY_STOP_THRESHOLD'
        self.assertEqual(self.plan(watch)['blocker'],'TIA_CONTINUATION_TOTAL_TIMEOUT_REQUIRED')

    def test_unproven_cleanup_and_user_stop_cannot_schedule_native_work(self):
        watch=cleanup();watch['portal_cleanup_proven']=False
        self.assertEqual(self.plan(watch)['blocker'],'TIA_CONTINUATION_CLEANUP_UNPROVEN')
        watch=cleanup();watch['stopped']=True
        self.assertEqual(self.plan(watch)['blocker'],'TIA_CONTINUATION_USER_STOPPED')

    def test_source_and_evidence_must_be_proven(self):
        plan=plan_timeout_continuation(self.request,cleanup(),source_unchanged=True)
        self.assertEqual(plan['blocker'],'TIA_CONTINUATION_EVIDENCE_UNVERIFIED')
        plan=plan_timeout_continuation(self.request,cleanup(),evidence_verified=True)
        self.assertEqual(plan['blocker'],'TIA_CONTINUATION_SOURCE_UNPROVEN')

    def test_inputs_are_not_mutated(self):
        watch=cleanup();before=copy.deepcopy((self.request,watch))
        self.plan(watch)
        self.assertEqual((self.request,watch),before)


if __name__=='__main__':unittest.main()
