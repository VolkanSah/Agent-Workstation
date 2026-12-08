"""Hugging Face Space entry point.

The core is pure Python; this file only builds the thin Gradio adapter.
"""
from __future__ import annotations

from studio.adapters.gradio_app import build_app
from studio.service import bootstrap

service = bootstrap()
demo = build_app(service)

# Hugging Face imports this module instead of running it as __main__, so the
# queue is configured inside build_app() and launch() is local-only. HF's
# Gradio runtime starts the global ``demo`` object itself.
if __name__ == "__main__":
    demo.launch()
