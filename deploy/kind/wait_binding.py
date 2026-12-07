"""Confirm that the defense gateway and three executors have applied the selected script."""

import argparse
import base64
import hashlib
import json
import re

from defense import KUBE, cluster_env
from run import command, forward
from scenario import HOOK, ROOT, request, wait_for


def applied_versions(logs):
    versions = {}
    for line in logs.splitlines():
        if '"snapshot applied"' not in line:
            continue
        prefix, _, body = line.partition(" ")
        pod = re.fullmatch(r"\[pod/([^/]+)/[^\]]+\]", prefix)
        if pod:
            event = json.loads(body)
            if event.get("msg") == "snapshot applied":
                versions[pod[1]] = max(versions.get(pod[1], 0), event["version"])
    return versions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", help="v1, v2 or the full sha256:… of the active module")
    digest = parser.parse_args().module
    files = {"v1": "discount.wasm", "v2": "discount-v2.wasm"}
    if digest in files:
        module = ROOT / "dataplane/testdata/wasm" / files[digest]
        digest = "sha256:" + hashlib.sha256(module.read_bytes()).hexdigest()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        parser.error("expected v1, v2 or a full module hash")
    with cluster_env() as env, forward("control-plane", 8000, env, kube=KUBE) as cp:
        encoded = command([*KUBE, "get", "secret", "m3-platform", "-o",
                           "jsonpath={.data.CP_INTERNAL_TOKEN}"], capture=True, env=env)
        token = base64.b64decode(encoded).decode()

        def all_applied():
            snapshot = request("GET", cp + "/internal/v1/config/snapshot", token)[1]
            if not any(b["tenant_id"] == "merchant-a" and b["hook"] == HOOK and b["module_hash"] == digest
                       for b in snapshot["bindings"]):
                return None
            selector = "app in (gateway,executor)"
            logs = command([*KUBE, "logs", "-l", selector, "--prefix", "--all-containers=true", "--tail=-1"],
                           capture=True, env=env)
            versions = applied_versions(logs)
            if (sum(p.startswith("gateway-") for p in versions) == 1
                    and sum(p.startswith("executor-") for p in versions) == 3
                    and all(version == snapshot["version"] for version in versions.values())):
                return {"snapshot_version": snapshot["version"], "module_hash": digest, "pods": sorted(versions)}
            return None

        result = wait_for("merchant-a checkout.discount on gateway and three executors", 30, all_applied)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
