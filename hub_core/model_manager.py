"""Backend-owned optional ZeroGPU startup staging; no Gradio component owns a model.

Off by default. Called at module-root in the same Space process before Blocks.
No remote code, no public write, no GPU inference and no model loading unless
an operator explicitly sets a model ID in runtime configuration.
"""
from __future__ import annotations
from threading import current_thread, main_thread
from typing import Any

from runtime_config import get_config
from storage import OWNER_ACTOR

_STATUS: dict[str, Any] = {'state': 'disabled'}

def startup_stage() -> dict[str, Any]:
    global _STATUS
    cfg = get_config()
    model_id = cfg.startup_cuda_model
    if not model_id:
        return dict(_STATUS)
    if not cfg.zerogpu or not cfg.allow_gpu or current_thread() is not main_thread():
        _STATUS = {'state': 'skipped', 'reason': 'not_zerogpu_or_main_thread'}
        return dict(_STATUS)
    # Only internal Space configuration chooses the startup model. Never read
    # a user-selected UI value here. Prior model guard checks memory and disk.
    try:
        from models import (get_cached_pipe, mark_emulated_cuda_ready, preload_image_model,
                            model_inference_lock)
        from storage import ensure_free_space
        import torch
        ensure_free_space()
        with model_inference_lock(model_id):
            preload_image_model(model_id, actor=OWNER_ACTOR)
            pipe = get_cached_pipe(model_id)
            if pipe is None:
                raise RuntimeError('model not cached')
            if not torch.cuda.is_available():
                raise RuntimeError('CUDA emulation unavailable in root context')
            # On ZeroGPU root context, HF documents this as CUDA emulation,
            # not a real allocated inference GPU. This is an opt-in experiment.
            pipe.to('cuda')
            mark_emulated_cuda_ready(model_id, pipe)
        _STATUS = {'state': 'staged', 'model': model_id}
    except Exception as exc:
        # Keep the Studio entry point available for review, but never pretend
        # a failed staging has succeeded. No raw exception/payload in UI.
        _STATUS = {'state': 'failed', 'reason': type(exc).__name__}
    return dict(_STATUS)

def status() -> dict[str, Any]:
    return dict(_STATUS)
