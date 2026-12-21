"""为 V21 生成 three.js 车间演示数据（兼容 DSH workshop_3d 引擎）。"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.supply_config import SupplyConfig
from src.supply_scenario_v21 import build_v21
from src.supply_simulator import SupplySimulator

STATUS_LIST = ["idle", "to_pickup", "loading", "to_dropoff", "unloading",
               "charging", "faulted", "waiting_traffic"]
STATUS_MAP = {name: i for i, name in enumerate(STATUS_LIST)}
STAGE_KEYS = ["turning", "hobbing", "broaching", "deburring", "washing", "inspection"]
STAGE_LABELS = ["工序1", "工序2", "工序3", "工序4", "工序5", "工序6"]
STAGE_COLORS = ["#4a9be8", "#57c07a", "#a97fdd", "#e0a34a", "#43c2c2", "#dd6f80"]
MACHINE_STATE = {"idle": 0, "idle_no_order": 0, "ready_at_horizon": 0,
                 "processing": 1, "output_full": 2, "waiting_material": 3,
                 "faulted": 4}


def stage_of(spec):
    product = next(iter(spec.processing_times_s))
    return int(product.split("_")[0][2:]) - 1


def stage_of_dict(station):
    product = next(iter(station["processing_times_s"]))
    return int(product.split("_")[0][2:]) - 1


RACK_SPECS = []
FLAG_V26 = False
FLAG_V32 = False
V32_LANES = []
MAKESPAN_TIME = [0.0]
RACKS = [
    {"id": "RACK_TOP", "label": "仓库横货架1",
     "cells": [[x, y] for x in range(4, 17) for y in (4, 5)]},
    {"id": "RACK_BOTTOM", "label": "仓库横货架2",
     "cells": [[x, y] for x in range(4, 17) for y in (33, 34)]},
] + [{"id": f"RACK_V{i}", "label": f"仓库竖货架{i}", "rot": 1.5708,
      "cells": [[x, y] for y in range(9, 30)]}
     for i, x in enumerate((5, 8, 11, 14), start=1)] + [
    {"id": "DOOR_1", "label": "仓库门1", "stage": 7, "scale": 1.0, "cells": [[18, 6]]},
    {"id": "DOOR_2", "label": "仓库门2", "stage": 7, "scale": 1.0, "cells": [[18, 7]]},
    {"id": "DOOR_3", "label": "仓库门3", "stage": 7, "scale": 1.0, "cells": [[18, 36]]},
    {"id": "DOOR_4", "label": "仓库门4", "stage": 7, "scale": 1.0, "cells": [[18, 37]]},
]


def geometry(config):
    machines = []
    services = {}
    for s in config["stations"]:
        x, y = s["position"]
        if FLAG_V32:
            y0 = 2 if y < 16 else 18
            if y == y0 + 5:
                my, in_y = y0 + 3, y0 + 2
            else:
                my, in_y = y0 + 9, y0 + 11
            cells = [[x, my], [x + 1, my], [x, my + 1], [x + 1, my + 1]]
            in_id, out_id = f"{s['station_id']}:in", f"{s['station_id']}:out"
            services[in_id] = [x, in_y]
            services[out_id] = [x, y]
            stage = stage_of_dict(s)
            machines.append({"id": s["station_id"], "stage": stage,
                             "label": s["label"], "cells": cells,
                             "scale": 1.0,
                             "inBuf": in_id, "outBuf": out_id})
            continue
        if FLAG_V26:
            cells = [[x + 1, y]]
        else:
            cells = [[x, y], [x + 1, y], [x, y + 1], [x + 1, y + 1]]
        in_id, out_id = f"{s['station_id']}:in", f"{s['station_id']}:out"
        services[in_id] = [x - 1, y]
        services[out_id] = [x + 2, y]
        stage = stage_of_dict(s)
        if FLAG_V26:
            scale = 0.5
        else:
            scale = {16: 0.72, 4: 1.15, 6: 0.95, 2: 1.35}.get(
            sum(1 for q in config["stations"] if stage_of_dict(q) == stage), 0.9)
        machines.append({"id": s["station_id"], "stage": stage,
                         "label": s["label"], "cells": cells,
                         "scale": scale,
                         "inBuf": in_id, "outBuf": out_id})
    for rack in RACKS:
        xs = [c[0] for c in rack["cells"]]
        ys = [c[1] for c in rack["cells"]]
        in_id, out_id = rack["id"] + ":in", rack["id"] + ":out"
        services[in_id] = [min(xs) - 1, min(ys)]
        services[out_id] = [max(xs) + 1, min(ys)]
        if not RACK_SPECS:
            machines.append({"id": rack["id"], "stage": 6, "label": rack["label"],
                             "rot": rack.get("rot", 0.0),
                             "scale": rack.get("scale", 1.0),
                             "cells": rack["cells"], "inBuf": in_id, "outBuf": out_id})
    grid = config["grid"]
    obstacles = {tuple(o) for o in grid["obstacles"]}
    buffer_cells = set()
    if FLAG_V32:
        for name, pos in services.items():
            if name.endswith(":in") or name.endswith(":out"):
                buffer_cells.add(tuple(pos))
    roads = []
    for x in range(grid["width"]):
        for y in range(grid["height"]):
            if (x, y) not in obstacles and (x, y) not in buffer_cells:
                roads.append([x, y])
    chargers = [{"id": i, "pos": [c["position"][0], c["position"][1]], "queue": []}
                for i, c in enumerate(config["chargers"])]
    return {
        "cols": grid["width"], "rows": grid["height"], "cell": 1.0,
        "layoutMode": "lanes",
        "stages": [{"key": STAGE_KEYS[i], "label": STAGE_LABELS[i],
                    "machine": STAGE_LABELS[i], "count": 0,
                    "color": STAGE_COLORS[i], "processTime": 0} for i in range(6)],
        "roads": roads, "machines": machines, "services": services,
        "junctions": {}, "chargers": chargers,
        "parking": [[v["home_position"][0], v["home_position"][1]]
                    for v in config["vehicles"]],
        "rackSpecs": RACK_SPECS,
        "lanes": V32_LANES,
        "repairs": [],
    }


def capture(sim, prev_positions):
    amrs = []
    for vid, v in sim.vehicles.items():
        status = STATUS_MAP.get(v.state, 0)
        prev = prev_positions.get(vid)
        x, y = float(v.position[0]), float(v.position[1])
        heading = 0.0
        if prev is not None:
            dx, dy = x - prev[0], y - prev[1]
            if abs(dx) + abs(dy) > 1e-6:
                heading = math.atan2(dy, dx)
            else:
                heading = prev[2]
        prev_positions[vid] = (x, y, heading)
        target = [x, y]
        amrs.append([x, y, heading, status,
                     1 if v.cargo_quantity else 0,
                     round(sim._soc_pct(v), 1),
                     1 if v.state in ("loading", "unloading") else 0,
                     1 if v.state == "faulted" else 0,
                     target[0], target[1]])
    machines = []
    for s in sim.stations.values():
        state = MACHINE_STATE.get(s.state, 0)
        progress = 0.5
        if s.state == "processing" and s.finishes_at_s:
            product = next(iter(s.spec.processing_times_s))
            total = max(1e-6, float(s.spec.processing_times_s[product]))
            remaining = max(0.0, s.finishes_at_s - sim.time_s)
            progress = min(1.0, max(0.0, 1.0 - remaining / total))
        machines.append([state, round(progress, 3),
                         sum(s.inventory.values()) / 10.0,
                         sum(s.output.values()) / 10.0])
    for _ in RACKS:
        machines.append([0, 0.0, 0.0, 0.0])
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
    if total_orders and finished_orders == total_orders and MAKESPAN_TIME[0] <= 0:
        MAKESPAN_TIME[0] = round(sim.time_s, 1)
    makespan = MAKESPAN_TIME[0]
    pending = sum(1 for r in sim.requests.values() if r.outstanding > 0)
    raw = sum(sum(slot["on_hand"].values()) for slot in sim.warehouse_slots.values())
    m = sim.metrics()
    k = [released, finished, wip_orders, pending, makespan, raw,
         round(m.get("traffic_wait_s", 0.0), 1), released_urgent, wip_urgent,
         total_orders, total_urgent, finished_orders, finished_urgent]
    return {"t": round(sim.time_s, 1), "a": amrs, "m": machines, "k": k}


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--real", action="store_true")
    ap.add_argument("--v24", action="store_true")
    ap.add_argument("--v25", action="store_true")
    ap.add_argument("--v24r", action="store_true")
    ap.add_argument("--v26", action="store_true")
    ap.add_argument("--v32", action="store_true")
    ap.add_argument("--amr", type=int, default=0)
    ap.add_argument("--horizon", type=float, default=1800.0)
    ap.add_argument("--out", default="outputs/workshop_3d_v21/data/workshop_data.js")
    ap.add_argument("--pad-amr", type=int, default=0)
    args = ap.parse_args()
    horizon = args.horizon
    frame_dt = 5.0
    global RACKS, RACK_SPECS, FLAG_V26, FLAG_V32, V32_LANES
    if args.v32:
        from src.supply_scenario_v32 import build_v32
        FLAG_V32 = True
        RACK_SPECS = [
            {"x0": 4, "x1": 16, "y0": 4, "y1": 5},
            {"x0": 4, "x1": 16, "y0": 33, "y1": 34},
            {"x0": 5, "x1": 5, "y0": 9, "y1": 29},
            {"x0": 8, "x1": 8, "y0": 9, "y1": 29},
            {"x0": 11, "x1": 11, "y0": 9, "y1": 29},
            {"x0": 14, "x1": 14, "y0": 9, "y1": 29},
        ]
        RACKS = ([{"id": f"RACK_{i}", "label": "仓库货架", "stage": 6,
                   "cells": [[x, y] for x in range(r["x0"], r["x1"] + 1)
                              for y in range(r["y0"], r["y1"] + 1)]}
                  for i, r in enumerate(RACK_SPECS)]
                 + [{"id": f"DOOR_{i}", "label": "仓库门", "stage": 7, "scale": 1.0,
                     "cells": [[16, y]]} for i, y in enumerate((2, 5, 35, 38), start=1)])
        lanes = []
        for x0 in (22, 40, 58, 76):
            for y0 in (2, 18):
                lanes += [
                    ["ring", x0, y0, x0 + 18, y0 + 2],
                    ["ring", x0, y0 + 12, x0 + 18, y0 + 14],
                    ["ring", x0, y0, x0 + 2, y0 + 14],
                    ["ring", x0 + 16, y0, x0 + 18, y0 + 14],
                    ["central", x0 + 2, y0 + 6, x0 + 16, y0 + 8],
                ]
                for gx in (4, 8, 12):
                    lanes.append(["aisle", x0 + gx, y0 + 2, x0 + gx + 2, y0 + 6])
                    lanes.append(["aisle", x0 + gx, y0 + 8, x0 + gx + 2, y0 + 12])
        V32_LANES = lanes
        config, _ = build_v32(101, horizon_s=horizon, amr_count=args.amr or 20,
                              units_scale=2, dispatch_policy="nearest_vehicle")
    elif args.v26:
        from src.supply_scenario_v26 import build_v26
        FLAG_V26 = True
        RACK_SPECS = [
            {"x0": 4, "x1": 16, "y0": 4, "y1": 5},
            {"x0": 4, "x1": 16, "y0": 33, "y1": 34},
            {"x0": 5, "x1": 5, "y0": 9, "y1": 29},
            {"x0": 8, "x1": 8, "y0": 9, "y1": 29},
            {"x0": 11, "x1": 11, "y0": 9, "y1": 29},
            {"x0": 14, "x1": 14, "y0": 9, "y1": 29},
        ]
        RACKS = ([{"id": f"RACK_{i}", "label": "仓库货架", "stage": 6,
                   "cells": [[x, y] for x in range(r["x0"], r["x1"] + 1)
                              for y in range(r["y0"], r["y1"] + 1)]}
                  for i, r in enumerate(RACK_SPECS)]
                 + [{"id": f"DOOR_{i}", "label": "仓库门", "stage": 7, "scale": 1.0,
                     "cells": [[16, y]]} for i, y in enumerate((2, 5, 35, 38), start=1)])
        config, _ = build_v26(101, horizon_s=horizon, amr_count=10,
                              units_scale=2, dispatch_policy="nearest_vehicle")
    elif args.v24r:
        from src.supply_scenario_v24 import build_v24
        RACK_SPECS = [
            {"x0": 4, "x1": 16, "y0": 4, "y1": 5},
            {"x0": 4, "x1": 16, "y0": 33, "y1": 34},
            {"x0": 5, "x1": 5, "y0": 9, "y1": 29},
            {"x0": 8, "x1": 8, "y0": 9, "y1": 29},
            {"x0": 11, "x1": 11, "y0": 9, "y1": 29},
            {"x0": 14, "x1": 14, "y0": 9, "y1": 29},
        ]
        RACKS = ([{"id": f"RACK_{i}", "label": "仓库货架", "stage": 6,
                   "cells": [[x, y] for x in range(r["x0"], r["x1"] + 1)
                              for y in range(r["y0"], r["y1"] + 1)]}
                  for i, r in enumerate(RACK_SPECS)]
                 + [{"id": f"DOOR_{i}", "label": "仓库门", "stage": 7, "scale": 1.0,
                     "cells": [[16, y]]} for i, y in enumerate((2, 5, 35, 38), start=1)])
        config, _ = build_v24(101, horizon_s=horizon, amr_count=10,
                              units_scale=2, dispatch_policy="nearest_vehicle")
    elif args.v25:
        from src.supply_scenario_v25 import build_v25, RACKS as V25_RACKS, DOORS as V25_DOORS
        RACK_SPECS = [{"x0": min(c[0] for c in r["cells"]), "x1": max(c[0] for c in r["cells"]),
                       "y0": min(c[1] for c in r["cells"]), "y1": max(c[1] for c in r["cells"])}
                      for r in V25_RACKS]
        RACKS = ([{"id": r["id"], "label": "仓库货架", "stage": 6,
                   "rot": r.get("rot", 0.0),
                   "cells": [list(c) for c in r["cells"]]} for r in V25_RACKS]
                 + [{"id": d["id"], "label": "仓库门", "stage": 7,
                     "scale": 1.0, "cells": [list(c) for c in d["cells"]]}
                    for d in V25_DOORS])
        config, _ = build_v25(101, horizon_s=horizon, amr_count=10,
                              dispatch_policy="nearest_vehicle")
    elif args.v24:
        from src.supply_scenario_v24 import build_v24
        config, _ = build_v24(101, horizon_s=horizon, amr_count=10,
                              units_scale=2, dispatch_policy="nearest_vehicle")
    else:
        config, _ = build_v21(101, horizon_s=horizon, urgent_jobs=None, amr_count=20,
                              units_scale=2, amr_speed=1.2, dispatch_policy="nearest_vehicle")
    config["start_min_wip"] = 1
    config["count_after_start_only"] = True
    if args.real or args.v32:
        slots = None
    else:
        slots = {
        0: [(x, y) for x in (26, 32, 38, 44) for y in (9, 12, 15, 18)],
        1: [(x, y) for x in (26, 32, 38, 44) for y in (24, 27, 30, 33)],
        2: [(58, 9), (64, 9), (58, 12), (64, 12)],
        3: [(58, 24), (64, 24), (58, 27), (64, 27)],
        4: [(74, 9), (80, 9), (86, 9), (74, 12), (80, 12), (86, 12)],
        5: [(74, 24), (80, 24)],
    }
    if slots is not None:
        by_stage = {}
        for st in config["stations"]:
            by_stage.setdefault(stage_of_dict(st), []).append(st)
        for stage, items in by_stage.items():
            for st, pos in zip(items, slots[stage]):
                st["position"] = [pos[0], pos[1]]
        config["grid"]["obstacles"] = []
    MAKESPAN_TIME[0] = 0.0
    sim = SupplySimulator(SupplyConfig.from_dict(config))
    prev = {}
    frames = [capture(sim, prev)]
    while not sim.done:
        sim.run(min(sim.time_s + frame_dt, horizon))
        frames.append(capture(sim, prev))
    stations = list(sim.stations.values())
    stage_time = {}
    for s in stations:
        stage_time.setdefault(stage_of(s.spec), float(next(iter(s.spec.processing_times_s.values()))))
    if args.pad_amr:
        homes = [(3, 3), (17, 3), (3, 38), (17, 38)]
        for frame in frames:
            while len(frame["a"]) < args.pad_amr:
                hx, hy = homes[len(frame["a"]) % 4]
                frame["a"].append([hx, hy, 0.0, 0, 0, 100.0, 0, 0, hx, hy])
    meta = {"title": "V21 产仓配一体化车间 AMR 集群三维仿真",
            "rule": "nearest", "productionMode": "flow", "seconds": horizon,
            "startTime": 0.0, "frameDt": frame_dt, "cell": 1.0,
            "numAmrs": args.pad_amr or len(config["vehicles"]), "numChargers": len(config["chargers"]),
            "faults": True, "statusList": STATUS_LIST, "machineStates":
            ["idle", "processing", "blocked", "starved", "fault"],
            "machineOrder": [s.spec.station_id for s in stations] + [r["id"] for r in RACKS],
            "stages": [{"key": STAGE_KEYS[i], "label": STAGE_LABELS[i],
                        "machine": STAGE_LABELS[i],
                        "count": sum(1 for s in stations if stage_of(s.spec) == i),
                        "color": STAGE_COLORS[i],
                        "processTime": stage_time.get(i, 0.0)}
                       for i in range(6)]}
    data = {"meta": meta, "layout": geometry(config), "frames": frames}
    out = ROOT / args.out
    out.write_text("window.WORKSHOP_DATA=" + json.dumps(data, ensure_ascii=False) + ";\n",
                   encoding="utf-8")
    print(json.dumps({"output": str(out), "frames": len(frames),
                      "size_mb": round(out.stat().st_size / 1e6, 2)}, ensure_ascii=False))


if __name__ == "__main__":
    main()



