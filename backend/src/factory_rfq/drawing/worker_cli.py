from __future__ import annotations

import argparse
import logging
import time

from factory_rfq.bootstrap import build_runtime

_LOGGER = logging.getLogger(__name__)


def main() -> None:
    parser = argparse.ArgumentParser(description="Process queued drawing-analysis packages.")
    parser.add_argument("--once", action="store_true", help="Process at most one queued task.")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    args = parser.parse_args()
    if args.poll_seconds <= 0:
        parser.error("--poll-seconds must be positive")

    runtime = build_runtime()
    try:
        worker = runtime.drawing_worker
        if worker is None:
            raise SystemExit("Drawing file storage is not configured.")
        while True:
            try:
                processed = worker.run_once()
            except Exception:
                _LOGGER.exception("Drawing analysis task failed.")
                if args.once:
                    raise SystemExit(1) from None
                processed = None
            if args.once:
                return
            if processed is None:
                time.sleep(args.poll_seconds)
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
