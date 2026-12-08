"""Payload-free per-job phase timing (not an HF quota/billing receipt)."""
from __future__ import annotations
from math import isfinite


def phase_times(*, gpu_wall_s: float, transfer_s: float | None,
                inference_s: float | None, cpu_preload_s: float,
                requested_s: int) -> dict[str, float | int | None]:
    def clean(value: float | None) -> float | None:
        if value is None:
            return None
        try:
            result = float(value)
        except (ValueError, TypeError, OverflowError):
            return None
        return round(result, 3) if isfinite(result) and result >= 0 else None

    wall, transfer, infer, preload = (clean(x) for x in
        (gpu_wall_s, transfer_s, inference_s, cpu_preload_s))
    overhead = None if None in (wall, transfer, infer) else round(max(0.0, wall - transfer - infer), 3)
    return {'requested_gpu_s': max(0, int(requested_s)),
            'gpu_wall_s': wall, 'cuda_transfer_s': transfer,
            'inference_s': infer, 'gpu_other_s': overhead,
            'cpu_preload_s': preload}
