from __future__ import annotations

import argparse
import time

from factory_rfq.bootstrap import build_runtime


def main() -> None:
    parser = argparse.ArgumentParser(description="Process queued factory knowledge documents.")
    parser.add_argument("--once", action="store_true", help="Process at most one queued job.")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    args = parser.parse_args()
    if args.poll_seconds <= 0:
        parser.error("--poll-seconds must be positive")

    runtime = build_runtime()
    try:
        worker = runtime.knowledge_worker
        if worker is None:
            raise SystemExit("Knowledge file storage is not configured.")
        while True:
            processed = worker.run_once()
            if args.once:
                return
            if processed is None:
                time.sleep(args.poll_seconds)
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
