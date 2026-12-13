import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from hub_core.timing import phase_times
class TimingTests(unittest.TestCase):
 def test_separate_gpu_from_cpu_and_reservation(self):
  r=phase_times(gpu_wall_s=13.47,transfer_s=7.2,inference_s=5.1,cpu_preload_s=10.9,requested_s=15)
  self.assertEqual(r['gpu_other_s'],1.17)
  self.assertEqual(r['requested_gpu_s'],15)
  self.assertEqual(r['cpu_preload_s'],10.9)
 def test_missing_fields_never_invent_billing(self):
  r=phase_times(gpu_wall_s=2,transfer_s=None,inference_s=1,cpu_preload_s=0,requested_s=15)
  self.assertIsNone(r['gpu_other_s'])
  self.assertNotIn('billed_s',r)
 def test_negative_and_nonfinite_dropped(self):
  r=phase_times(gpu_wall_s=float('nan'),transfer_s=-2,inference_s=1,cpu_preload_s=0,requested_s=15)
  self.assertIsNone(r['gpu_wall_s']);self.assertIsNone(r['cuda_transfer_s'])
