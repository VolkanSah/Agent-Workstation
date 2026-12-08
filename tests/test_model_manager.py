import sys
import unittest
from pathlib import Path
from types import SimpleNamespace, ModuleType
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(1,str(Path(__file__).resolve().parents[2] / 'hf-agent-space'))
from hub_core import model_manager as mm

class ModelManagerTests(unittest.TestCase):
 def test_default_never_imports_weights_or_cuda(self):
  with patch.object(mm,'get_config',return_value=SimpleNamespace(startup_cuda_model='',zerogpu=True,allow_gpu=True)):
   self.assertEqual(mm.startup_stage()['state'],'disabled')
 def test_wrong_runtime_skips(self):
  with patch.object(mm,'get_config',return_value=SimpleNamespace(startup_cuda_model='a/b',zerogpu=False,allow_gpu=True)):
   self.assertEqual(mm.startup_stage()['state'],'skipped')
 def test_opt_in_stages_only_verified_cached_pipe(self):
  from contextlib import nullcontext
  pipe=SimpleNamespace(device='cpu')
  moves=[]; pipe.to=lambda device: moves.append(device)
  models=ModuleType('models');models.get_cached_pipe=lambda name:pipe
  models.model_inference_lock=lambda name:nullcontext()
  models.preload_image_model=lambda name,actor:moves.append('cpu')
  models.mark_emulated_cuda_ready=lambda name,value:moves.append('metadata')
  storage=ModuleType('storage');storage.ensure_free_space=lambda:None
  torch=ModuleType('torch');torch.cuda=SimpleNamespace(is_available=lambda:True)
  cfg=SimpleNamespace(startup_cuda_model='a/b',zerogpu=True,allow_gpu=True)
  with patch.object(mm,'get_config',return_value=cfg),patch.dict(sys.modules,{'models':models,'torch':torch}):
   # storage is already imported by model_manager: patch only its function.
   with patch('storage.ensure_free_space',return_value=None):
    self.assertEqual(mm.startup_stage()['state'],'staged')
  self.assertEqual(moves,['cpu','cuda','metadata'])
 def test_failure_does_not_claim_success(self):
  cfg=SimpleNamespace(startup_cuda_model='a/b',zerogpu=True,allow_gpu=True)
  models=ModuleType('models');models.model_inference_lock=lambda name:None
  with patch.object(mm,'get_config',return_value=cfg),patch.dict(sys.modules,{'models':models}):
   with patch('storage.ensure_free_space',side_effect=RuntimeError('secret payload')):
    result=mm.startup_stage()
  self.assertEqual(result['state'],'failed')
  self.assertNotIn('secret payload',str(result))
