from __future__ import annotations

import argparse
import os
import time

from factory_rfq.bootstrap import build_runtime


def main() -> None:
    parser = argparse.ArgumentParser(description="Process queued text-only RFQ trial messages.")
    parser.add_argument("--once", action="store_true", help="Process at most one message.")
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument("--worker-id", help="Stable identity for this Worker process.")
    args = parser.parse_args()
    if args.poll_seconds <= 0:
        parser.error("--poll-seconds must be positive")
    if args.worker_id is not None:
        if not args.worker_id.strip():
            parser.error("--worker-id must not be empty")
        os.environ["FACTORY_TRIAL_WORKER_ID"] = args.worker_id.strip()

    runtime = build_runtime()
    try:
        while True:
            processed = runtime.trial_orchestrator.run_once()
            if args.once:
                return
            if processed is None:
                time.sleep(args.poll_seconds)
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
