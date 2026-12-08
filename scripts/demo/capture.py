"""Record raw footage for the demo video from a running cluster.

Screenshots of the Grafana dashboards (and Argo CD, Prometheus alerts, the copilot report)
every few seconds, plus a 1 s timeline of nodes, remediations and pods, while one fault is
injected and remediated. Everything lands in --out with wall-clock timestamps so the video
can be cut against the real timeline. Run it from the host of a `make up` cluster:

    uv run --with playwright python scripts/demo/capture.py --out demo-out
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from playwright.sync_api import Page, sync_playwright

GRAFANA = "http://localhost:30080"
ARGOCD = "http://localhost:30081"
COPILOT = "http://localhost:30082"
PROMETHEUS = "http://localhost:30090"
DASHBOARDS = {
    "fleet": "nodemedic-fleet",
    "remediation": "nodemedic-remediation",
    "slo": "nodemedic-slo",
}
TERMINAL = ("Succeeded", "Failed", "Quarantined")


def kubectl_json(*args: str) -> dict[str, Any]:
    out = subprocess.run(
        ["kubectl", *args, "-o", "json"], capture_output=True, text=True, timeout=20, check=True
    )
    return json.loads(out.stdout)


def snapshot() -> dict[str, Any]:
    nodes = []
    for n in kubectl_json("get", "nodes")["items"]:
        labels = n["metadata"].get("labels", {})
        conds = {c["type"]: c["status"] for c in n["status"].get("conditions", [])}
        nodes.append(
            {
                "name": n["metadata"]["name"],
                "alias": labels.get("nodemedic.io/alias"),
                "pool": labels.get("nodemedic.io/pool"),
                "quarantined": labels.get("nodemedic.io/quarantined"),
                "unschedulable": bool(n["spec"].get("unschedulable")),
                "conditions": conds,
                "annotations": {
                    k: v
                    for k, v in n["metadata"].get("annotations", {}).items()
                    if k.startswith("nodemedic.io/")
                },
            }
        )
    rems = [
        {
            "name": r["metadata"]["name"],
            "node": r["spec"].get("nodeName"),
            "plan": r["spec"].get("plan"),
            "status": r.get("status", {}),
        }
        for r in kubectl_json("get", "noderemediations")["items"]
    ]
    pods = []
    for p in kubectl_json("get", "pods", "-A")["items"]:
        ns = p["metadata"]["namespace"]
        if ns in ("kube-system", "argocd", "monitoring", "local-path-storage"):
            continue
        statuses = p["status"].get("containerStatuses") or []
        pods.append(
            {
                "ns": ns,
                "name": p["metadata"]["name"],
                "node": p["spec"].get("nodeName"),
                "phase": p["status"].get("phase"),
                "ready": bool(statuses) and all(s.get("ready") for s in statuses),
                "deleting": "deletionTimestamp" in p["metadata"],
            }
        )
    return {"t": time.time(), "nodes": nodes, "remediations": rems, "pods": pods}


class Sampler(threading.Thread):
    """Writes one cluster snapshot per second to timeline.jsonl."""

    def __init__(self, path: Path) -> None:
        super().__init__(daemon=True)
        self.path = path
        self.stop = threading.Event()
        self.last: dict[str, Any] | None = None

    def run(self) -> None:
        with self.path.open("a") as fh:
            while not self.stop.is_set():
                started = time.time()
                try:
                    snap = snapshot()
                    self.last = snap
                    fh.write(json.dumps(snap) + "\n")
                    fh.flush()
                except Exception as exc:  # one missed sample is fine
                    fh.write(json.dumps({"t": started, "error": str(exc)}) + "\n")
                self.stop.wait(max(0.0, 1.0 - (time.time() - started)))


def watch(cmd: list[str], path: Path) -> subprocess.Popen[str]:
    """Run a `kubectl ... -w` and prefix each line with the wall-clock time."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def pump() -> None:
        with path.open("a") as fh:
            assert proc.stdout is not None
            for line in proc.stdout:
                fh.write(f"{time.time():.3f}\t{line}")
                fh.flush()

    threading.Thread(target=pump, daemon=True).start()
    return proc


def shoot(page: Page, folder: Path, label: str = "") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{time.time():.2f}{label}.jpg"
    with contextlib.suppress(Exception):
        page.screenshot(path=str(folder / name), type="jpeg", quality=88, timeout=15000)


def argocd_login(page: Page) -> None:
    secret = kubectl_json("-n", "argocd", "get", "secret", "argocd-initial-admin-secret")
    password = base64.b64decode(secret["data"]["password"]).decode()
    page.goto(f"{ARGOCD}/login", wait_until="networkidle")
    page.fill("input[name=username]", "admin")
    page.fill("input[name=password]", password)
    page.click("button[type=submit], button.argo-button")
    page.wait_for_url("**/applications**", timeout=30000)
    page.wait_for_timeout(4000)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("demo-out"))
    ap.add_argument("--node", default="gpu-2", help="alias of the GPU node to break")
    ap.add_argument("--fault", default="xid-79")
    ap.add_argument("--baseline", type=float, default=75, help="seconds before the fault")
    ap.add_argument("--after", type=float, default=150, help="seconds after it finishes")
    ap.add_argument("--every", type=float, default=2.5, help="seconds between rounds")
    args = ap.parse_args()
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    markers: dict[str, Any] = {"node_alias": args.node, "fault": args.fault}

    def mark(key: str, value: Any = None) -> None:
        markers[key] = time.time() if value is None else value
        (out / "markers.json").write_text(json.dumps(markers, indent=2))
        print(f"[{time.strftime('%H:%M:%S')}] {key}", flush=True)

    http = httpx.Client(timeout=10)
    for _ in range(120):
        with contextlib.suppress(Exception):
            if len(http.get(f"{GRAFANA}/api/search", params={"type": "dash-db"}).json()) >= 3:
                break
        time.sleep(5)

    sampler = Sampler(out / "timeline.jsonl")
    sampler.start()
    watchers = [
        watch(["kubectl", "get", "noderemediations", "-w"], out / "watch-remediations.log"),
        watch(
            ["kubectl", "get", "nodes", "-L", "nodemedic.io/alias", "-w"], out / "watch-nodes.log"
        ),
    ]

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1920, "height": 1080}, color_scheme="dark")
        pages: dict[str, Page] = {}
        for name, uid in DASHBOARDS.items():
            page = ctx.new_page()
            page.goto(
                f"{GRAFANA}/d/{uid}?orgId=1&kiosk&refresh=5s&from=now-12m&to=now",
                wait_until="networkidle",
                timeout=60000,
            )
            pages[name] = page

        with contextlib.suppress(Exception):
            argo = ctx.new_page()
            argocd_login(argo)
            shoot(argo, out / "argocd")
            argo.goto(f"{ARGOCD}/applications/argocd/nodemedic-root?view=tree", timeout=30000)
            argo.wait_for_timeout(5000)
            shoot(argo, out / "argocd", "-root")
            argo.close()

        alerts = ctx.new_page()
        alerts.goto(f"{PROMETHEUS}/alerts", timeout=30000)
        page_time = 0.0

        def round_of_shots() -> None:
            nonlocal page_time
            for name, page in pages.items():
                shoot(page, out / name)
            if time.time() - page_time > 10:
                with contextlib.suppress(Exception):
                    alerts.reload(timeout=15000)
                    alerts.wait_for_timeout(1500)
                    shoot(alerts, out / "alerts")
                page_time = time.time()

        def loop_for(seconds: float) -> None:
            end = time.time() + seconds
            while time.time() < end:
                started = time.time()
                round_of_shots()
                time.sleep(max(0.0, args.every - (time.time() - started)))

        mark("capture_start")
        loop_for(args.baseline)

        mark("inject")
        subprocess.run(
            [
                "nodemedic",
                "chaos",
                "inject",
                "--node",
                args.node,
                "--fault",
                args.fault,
                "--campaign",
                "demo",
            ],
            check=True,
        )
        mark("injected")

        node_name = next(
            n["name"] for n in (sampler.last or snapshot())["nodes"] if n["alias"] == args.node
        )
        mark("node_name", node_name)
        deadline = time.time() + 420
        seen: set[str] = set()
        while time.time() < deadline:
            started = time.time()
            round_of_shots()
            snap = sampler.last or {}
            for r in snap.get("remediations", []):
                if r["node"] != node_name:
                    continue
                phase = r["status"].get("phase")
                if phase and phase not in seen:
                    seen.add(phase)
                    mark(f"phase_{phase}")
                if phase in TERMINAL:
                    break
            else:
                time.sleep(max(0.0, args.every - (time.time() - started)))
                continue
            break
        mark("terminal")
        loop_for(args.after)
        mark("capture_end")

        # The copilot report for this incident (rules-only live; the LLM replays it later).
        report = None
        for _ in range(60):
            with contextlib.suppress(Exception):
                items = http.get(f"{COPILOT}/incidents", params={"node": node_name}).json()
                if items:
                    report = items[0]
                    break
            time.sleep(5)
        if report:
            (out / "incident.json").write_text(json.dumps(report, indent=2))
            inc_id = report.get("id") or report.get("incident_id")
            with contextlib.suppress(Exception):
                md = http.get(f"{COPILOT}/incidents/{inc_id}.md").text
                (out / "incident.md").write_text(md)
            rep = ctx.new_page()
            with contextlib.suppress(Exception):
                rep.goto(f"{COPILOT}/incidents/{inc_id}", timeout=30000)
                rep.wait_for_timeout(1500)
                rep.screenshot(path=str(out / "incident.png"), full_page=True)
        mark("done")
        browser.close()

    sampler.stop.set()
    sampler.join(timeout=5)
    for proc in watchers:
        proc.terminate()
    with contextlib.suppress(Exception):
        (out / "events.json").write_text(json.dumps(kubectl_json("get", "events", "-A"), indent=1))
    with contextlib.suppress(Exception):
        shutil.copy("eval/ledger/demo.jsonl", out / "ledger.jsonl")
    with contextlib.suppress(Exception):
        (out / "remediations.json").write_text(
            json.dumps(kubectl_json("get", "noderemediations"), indent=1)
        )


if __name__ == "__main__":
    main()
