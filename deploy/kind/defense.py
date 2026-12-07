"""Serve or reset the semester demo on the local wasmhooks-m3 kind cluster."""

import argparse
import base64
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from run import command, forward, HERE, provision
from scenario import CLUSTER, CONTEXT, HOOK, ROOT, SHOPS, checkout_result, register_binding, request, wait_for


NAMESPACE = "wasmhooks-defense"
KUBE = ["kubectl", "--context", CONTEXT, "--namespace", NAMESPACE]
WEB = ROOT / "web"


@contextmanager
def cluster_env(*, provisioning=False):
    with TemporaryDirectory(prefix="wasmhooks-defense-") as directory:
        config = Path(directory) / "kubeconfig"
        env = {**os.environ, "KUBECONFIG": str(config)}
        if not provisioning:
            config.write_text(command(["kind", "get", "kubeconfig", "--name", CLUSTER],
                                      capture=True, env=env) + "\n", encoding="utf-8")
        yield env


def reset(env, cp, shop):
    installation = command([*KUBE, "get", "secret", "m3-installation", "-o",
                            "jsonpath={.data.SHOP_API_KEY}"], capture=True, env=env)
    key = base64.b64decode(installation).decode()
    base = cp + "/api/v1"
    spec = json.loads((ROOT / "examples/demo/snapshot.json").read_text(encoding="utf-8"))["hooks"][0]
    del spec["def_version"]
    status, _ = request("POST", base + "/hooks", key, spec, statuses=(201, 409))
    if status == 409:
        del spec["name"]
        request("PUT", base + "/hooks/" + HOOK, key, spec)
    token = request("POST", shop + "/api/v1/shops/merchant-a/console-sessions", statuses=(201,))[1]["token"]
    command([*KUBE, "exec", "-i", "deployment/control-plane", "-c", "control-plane", "--", "python", "-"],
            env=env, stdin=(HERE / "reset_merchant.py").read_text(encoding="utf-8"))
    versions = request("GET", f"{base}/tenant/hooks/{HOOK}/modules", token)[1]["items"]
    if versions:
        raise ValueError("merchant-a has leftover versions")
    wasm = (ROOT / "dataplane/testdata/wasm/discount.wasm").read_bytes()
    register_binding(base, key, "merchant-b", wasm, 25)

    def initial_checkouts():
        for tenant, outcome, percent in (("merchant-a", "no_handler", 0), ("merchant-b", "ok", 25)):
            product = SHOPS[tenant][0]
            body = {"customer_id": "c-loyal", "items": [{"product_id": product, "quantity": 1}]}
            result = request("POST", f"{shop}/api/v1/shops/{tenant}/checkout", body=body)[1]
            discount = result["discount"]
            if discount["outcome"] != outcome or discount["percent"] != percent:
                # The gateway and executor can still hold the previous snapshot.
                return False
            checkout_result(tenant, percent, result)
        return True

    wait_for("initial merchant checkouts", 45, initial_checkouts)
    print("Reset verified: merchant-a 450.00 RUB (no_handler), merchant-b 667.50 RUB (25%).", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    start = actions.add_parser("start", help="build, provision, reset and serve until Ctrl+C")
    start.add_argument("--port", type=int, default=3100, help="loopback port of the Next.js storefront")
    start.add_argument("--skip-build", action="store_true", help="reuse existing local application images")
    start.add_argument("--skip-load", action="store_true", help="reuse images previously loaded into kind")
    actions.add_parser("reset", help="restore both demo checkouts and clear merchant-a's uploaded versions")
    args = parser.parse_args()
    starting = args.action == "start"
    next_cli = WEB / "node_modules/next/dist/bin/next"
    if starting and (not next_cli.is_file() or not shutil.which("node")):
        parser.error("install Node.js 22+ and run npm ci in web/ first")
    with cluster_env(provisioning=starting) as env, ExitStack() as stack:
        if starting:
            provision(args, env, namespace_name=NAMESPACE)
        cp = stack.enter_context(forward("control-plane", 8000, env, kube=KUBE))
        shop = stack.enter_context(forward("demo-shop", 8000, env, kube=KUBE))
        reset(env, cp, shop)
        if starting:
            web_env = {**os.environ, "CONTROL_PLANE_URL": cp, "DEMO_SHOP_URL": shop,
                       "NEXT_PUBLIC_API_MOCKING": "disabled"}
            subprocess.run(["node", str(next_cli), "dev", "--turbopack", "--hostname", "127.0.0.1",
                            "--port", str(args.port)], cwd=WEB, env=web_env, check=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
