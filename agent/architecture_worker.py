"""Poll the local architecture queue as a separate Worker process."""
import argparse
import json
import sys
from time import sleep

import httpx


def poll(client, worker, skills):
    response = client.post("/architecture/work", json={"worker": worker, "skills": skills})
    if response.status_code == 204:
        return None
    response.raise_for_status()
    result = response.json()
    return {"task_id": result["task_id"], "status": result["status"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", required=True)
    parser.add_argument("--skill", choices=["knowledge", "code"], action="append", required=True)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port.")
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", timeout=45, trust_env=False) as client:
        try:
            while True:
                try:
                    result = poll(client, args.worker, args.skill)
                    if result is not None:
                        print(json.dumps(result), flush=True)
                except httpx.HTTPError as error:
                    print(type(error).__name__, file=sys.stderr)
                    if args.once:
                        return 1
                if args.once:
                    return 0
                sleep(1)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
