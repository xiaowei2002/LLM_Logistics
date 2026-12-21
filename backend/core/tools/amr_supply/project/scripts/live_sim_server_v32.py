"""实时调度孪生服务：Python 仿真 + HTTP JSON + 三维前端。"""
from __future__ import annotations

import json
import math
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.supply_config import SupplyConfig
from src.supply_scenario_v32 import build_v32
import src.supply_attention_rules as _attn
from src.supply_attention_rules import RULES, RuleSelector, build_observation
_attn.ZONE_MODE = "module"
import torch
from src.supply_simulator import SupplySimulator

STATUS_LIST = ["idle", "to_pickup", "loading", "to_dropoff", "unloading",
               "charging", "faulted", "waiting_traffic"]
STATUS_MAP = {name: i for i, name in enumerate(STATUS_LIST)}
MACHINE_STATE = {"idle": 0, "idle_no_order": 0, "ready_at_horizon": 0,
                 "processing": 1, "output_full": 2, "waiting_material": 3,
                 "faulted": 4}


def stage_of(spec):
    product = next(iter(spec.processing_times_s))
    return int(product.split("_")[0][2:]) - 1


class Live:
    def __init__(self):
        self.lock = threading.Lock()
        self.policy = "ppo"
        self.speed = 1.0
        self.amr_count = 20
        self.demand_factor = 1.0
        self.paused = False
        self.prev = {}
        self.ppo = None
        self.last_decision = -1.0
        self.makespan = 0.0
        try:
            self.ppo = RuleSelector(hidden=128, heads=8)
            self.ppo.load_state_dict(torch.load(ROOT / "outputs/supply_v32_ppo_ep10.pt",
                                                map_location="cpu"))
            self.ppo.eval()
        except Exception as exc:
            print("ppo load failed", exc, flush=True)
        self.sim = self._build()
        self.frame = self.capture()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _build(self):
        cfg, _ = build_v32(101, horizon_s=6000.0, amr_count=self.amr_count,
                           units_scale=2, dispatch_policy="nearest_vehicle",
                           release_interval=150.0 / max(0.25, self.demand_factor))
        cfg["start_min_wip"] = 1
        cfg["count_after_start_only"] = True
        sim = SupplySimulator(SupplyConfig.from_dict(cfg))
        self.makespan = 0.0
        return sim

    def capture(self):
        sim = self.sim
        amrs = []
        for vid, v in sim.vehicles.items():
            prev = self.prev.get(vid)
            x, y = float(v.position[0]), float(v.position[1])
            heading = 0.0
            if prev is not None:
                dx, dy = x - prev[0], y - prev[1]
                heading = math.atan2(dy, dx) if abs(dx) + abs(dy) > 1e-6 else prev[2]
            self.prev[vid] = (x, y, heading)
            amrs.append([x, y, heading, STATUS_MAP.get(v.state, 0),
                         1 if v.cargo_quantity else 0, round(sim._soc_pct(v), 1),
                         1 if v.state in ("loading", "unloading") else 0,
                         1 if v.state == "faulted" else 0, x, y])
        machines = []
        for s in sim.stations.values():
            state = MACHINE_STATE.get(s.state, 0)
            progress = 0.5
            if s.state == "processing" and s.finishes_at_s:
                product = next(iter(s.spec.processing_times_s))
                total = max(1e-6, float(s.spec.processing_times_s[product]))
                progress = min(1.0, max(0.0, 1.0 - max(0.0, s.finishes_at_s - sim.time_s) / total))
            machines.append([state, round(progress, 3),
                             sum(s.inventory.values()) / 10.0,
                             sum(s.output.values()) / 10.0])
        total = sum(o.spec.quantity for o in sim.orders.values())
        finished = sum(o.completed_units for o in sim.orders.values())
        orders = list(sim.orders.values())
        released = sum(1 for o in orders if o.spec.release_time_s <= sim.time_s)
        finished_orders = sum(1 for o in orders if o.completed_units >= o.spec.quantity)
        wip_orders = sum(1 for o in orders if o.spec.release_time_s <= sim.time_s
                         and o.completed_units < o.spec.quantity)
        released_urgent = sum(1 for o in orders if o.spec.urgent and o.spec.release_time_s <= sim.time_s)
        wip_urgent = sum(1 for o in orders if o.spec.urgent and o.spec.release_time_s <= sim.time_s
                         and o.completed_units < o.spec.quantity)
        finished_urgent = sum(1 for o in orders if o.spec.urgent
                              and o.completed_units >= o.spec.quantity)
        total_orders = len(orders)
        total_urgent = sum(1 for o in orders if o.spec.urgent)
        if total_orders and finished_orders == total_orders and self.makespan <= 0:
            self.makespan = round(sim.time_s, 1)
        makespan = self.makespan
        pending = sum(1 for r in sim.requests.values() if r.outstanding > 0)
        raw = sum(sum(slot["on_hand"].values()) for slot in sim.warehouse_slots.values())
        m = sim.metrics()
        k = [released, finished, wip_orders, pending, makespan, raw,
             round(m.get("traffic_wait_s", 0.0), 1), released_urgent, wip_urgent,
             total_orders, total_urgent, finished_orders, finished_urgent]
        return {"t": round(sim.time_s, 1), "a": amrs, "m": machines, "k": k}

    def _loop(self):
        last = time.time()
        while True:
            time.sleep(0.2)
            now = time.time()
            dt = now - last
            last = now
            with self.lock:
                if self.paused or self.sim.done:
                    continue
                if self.policy == "ppo" and self.ppo is not None:
                    if self.sim.time_s - self.last_decision >= 5.0:
                        self.last_decision = self.sim.time_s
                        actions = ("npr", "mtt", "lit", "mup", "mpp",
                                   "earliest_need", "feed_starved")
                        indices = [RULES.index(a) for a in actions]
                        tokens, mask, amrs, amr_mask, globals_ = build_observation(self.sim)
                        with torch.no_grad():
                            logits, _ = self.ppo(tokens, mask, amrs, amr_mask, globals_)
                        self.sim.dynamic_policy = actions[int(torch.argmax(logits[indices]))]
                target = self.sim.time_s + dt * self.speed
                self.sim.run(min(target, self.sim.config.horizon_s))
                self.frame = self.capture()

    def command(self, payload):
        with self.lock:
            action = payload.get("action")
            if action in ("add_amr", "remove_amr", "set_amr"):
                if action == "set_amr":
                    self.amr_count = max(1, min(60, int(payload.get("count", self.amr_count))))
                else:
                    delta = 1 if action == "add_amr" else -1
                    self.amr_count = max(1, min(60, self.amr_count + delta))
                self.prev = {}
                self.last_decision = -1.0
                self.sim = self._build()
                self.frame = self.capture()
                return {"ok": True, "amr_count": self.amr_count,
                        "restarted": True}
            if action == "set_policy":
                self.policy = str(payload.get("policy") or "nearest_vehicle")
                self.prev = {}
                self.last_decision = -1.0
                self.sim = self._build()
                if self.policy != "ppo":
                    self.sim.dynamic_policy = self.policy
                self.frame = self.capture()
                return {"ok": True, "policy": self.policy, "restarted": True}
            if action == "set_demand":
                self.demand_factor = max(0.25, min(10.0, float(payload.get("factor", 1.0))))
                self.prev = {}
                self.last_decision = -1.0
                self.sim = self._build()
                self.frame = self.capture()
                return {"ok": True, "factor": self.demand_factor, "restarted": True}
            if action == "set_speed":
                self.speed = max(0.1, float(payload.get("speed", 1.0)))
                return {"ok": True, "speed": self.speed}
            if action == "pause":
                self.paused = bool(payload.get("paused"))
                return {"ok": True, "paused": self.paused}
            if action == "reset":
                self.prev = {}
                self.sim = self._build()
                self.frame = self.capture()
                return {"ok": True}
        return {"ok": False, "error": "unknown action"}


LIVE = None


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "outputs/workshop_live_v32"), **kwargs)

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/state"):
            self._json(LIVE.frame)
            return
        return super().do_GET()

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        self._json(LIVE.command(payload))

    def log_message(self, *args):
        pass


def main():
    global LIVE
    LIVE = Live()
    server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    print("live server http://127.0.0.1:8765", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

