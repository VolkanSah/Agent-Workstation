import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from hub_core.owner_monitor import owner_monitor

class MonitorTests(unittest.TestCase):
    def test_owner_only_and_no_sensitive_fields(self):
        jobs=[{'job_id':'j1','kind':'cpu','status':'running','phase':'work',
               'log':'private','pid':123,'path':'/data/secret'}]
        events=[{'event':'access_denied','token':'secret'}]
        for actor in (None,SimpleNamespace(is_owner=False,can_admin=False),
                      SimpleNamespace(is_owner=True,can_admin=False)):
            with self.assertRaises(PermissionError):
                owner_monitor(actor,jobs=jobs,audit_events=events)
        result=owner_monitor(SimpleNamespace(is_owner=True,can_admin=True),jobs=jobs,audit_events=events)
        self.assertEqual(result['jobs'],[{'job_id':'j1','kind':'cpu','status':'running','phase':'work'}])
        self.assertEqual(result['access_denied_recent'],1)
        self.assertNotIn('secret',str(result))
