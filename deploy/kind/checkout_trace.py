"""Find a defense checkout in the structured logs of the executor pods."""

import argparse
import json
import subprocess
from uuid import UUID

from defense import KUBE, cluster_env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request_id", type=UUID, help="X-Request-ID from the checkout response")
    key = str(parser.parse_args().request_id)
    with cluster_env() as env:
        logs = subprocess.check_output(
            [*KUBE, "logs", "-l", "app=executor", "-c", "executor", "--tail=-1"],
            env=env, text=True, encoding="utf-8",
        )
    matches = []
    for line in logs.splitlines():
        if key not in line or not line.startswith("{"):
            continue
        event = json.loads(line)
        if event.get("msg") == "invocation" and event.get("idempotency_key") == key:
            matches.append({
                "request_id": key, "time": event["time"], "tenant": event["tenant_id"],
                "hook": event["hook"], "module_hash": event["module_hash"],
                "config_version": event["config_version"], "executor": event["executor_id"],
                "outcome": event["outcome"], "reason": event.get("reason"),
                "duration_ms": event["duration"] / 1_000_000,
            })
    if not matches:
        parser.exit(1, f"No executor invocation found for {key} in the current defense pods.\n")
    print(json.dumps(matches, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
