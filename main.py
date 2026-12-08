"""Local entry point: Gradio UI or CLI.

Examples:
    python main.py
    python main.py --cli health
    python main.py --cli submit --duration 3 --steps 3
    python main.py --cli jobs
    python main.py --cli attach <job_id>
    python main.py --cli stop <job_id>
    python main.py --cli audit
    python main.py --cli verify
"""
from __future__ import annotations

import sys

from studio.service import bootstrap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    service = bootstrap()

    if argv and argv[0] == "--cli":
        from studio.adapters.cli import run_cli

        return run_cli(service, argv[1:])

    from studio.adapters.gradio_app import build_app

    demo = build_app(service)
    demo.launch()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
