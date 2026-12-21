"""V16：6 道工序、16 个工位（WS01–WS16）、12 种零部件、料箱与 250kg 载重。

命名按参考论文的"工位（WSxx）"口径；6 道工序只是工艺分组，不用齿轮工序名。

BOM 来源：用户提供的 BOM.xls（Sheet1），工位 1–6 指工序步骤：
  工序1: 零件1×9(H1/H2/H3), 零件2×6(H2/H3)
  工序2: 零件1×4(H1), 零件3×2(H1/H2), 零件4×5(H1/H2/H3)
  工序3: 零件1×4(H1/H2), 零件5×7(H2/H3), 零件6×7(H3)
  工序4: 零件7×6(H3), 零件8×9(H1/H2/H3)
  工序5: 零件9×3(H2), 零件10×7(H1/H3)
  工序6: 零件11×2(H1/H2), 零件12×6(H1/H2/H3)
"""
from __future__ import annotations

import random

GRID_W, GRID_H = 38, 19
CELL_M = 1.0

# 6 道工序（工艺分组），设备数量 4/4/2/2/2/2 = 16 个工位
STAGES = (
    {"label": "工序1", "machines": 4, "process_s": 109.0},
    {"label": "工序2", "machines": 4, "process_s": 95.0},
    {"label": "工序3", "machines": 2, "process_s": 18.0},
    {"label": "工序4", "machines": 2, "process_s": 22.0},
    {"label": "工序5", "machines": 2, "process_s": 60.0},   # 原 420s 批量，简化为 60s/件
    {"label": "工序6", "machines": 2, "process_s": 30.0},
)

# 零件 -> (名称, 单件重量kg, 每箱件数)；每箱不超过 25kg
PARTS = {
    1: ("多功能小件", 0.4, 50),
    2: ("小齿轮坯", 1.2, 20),
    3: ("轴套", 2.5, 10),
    4: ("端盖", 3.0, 8),
    5: ("垫片组", 1.8, 13),
    6: ("法兰", 4.0, 6),
    7: ("大齿轮坯", 6.0, 4),
    8: ("齿圈", 8.0, 3),
    9: ("轴承座", 5.0, 5),
    10: ("密封环", 2.2, 11),
    11: ("主轴", 12.0, 2),
    12: ("箱体", 15.0, 1),
}

# BOM：工序 -> 零件 -> (用于哪些型号, 每件产品用量)
BOM = {
    1: {1: (("H1", "H2", "H3"), 9), 2: (("H2", "H3"), 6)},
    2: {1: (("H1",), 4), 3: (("H1", "H2"), 2), 4: (("H1", "H2", "H3"), 5)},
    3: {1: (("H1", "H2"), 4), 5: (("H2", "H3"), 7), 6: (("H3",), 7)},
    4: {7: (("H3",), 6), 8: (("H1", "H2", "H3"), 9)},
    5: {9: (("H2",), 3), 10: (("H1", "H3"), 7)},
    6: {11: (("H1", "H2"), 2), 12: (("H1", "H2", "H3"), 6)},
}

MODELS = ("H1", "H2", "H3")
UNITS_PER_MODEL = {"H1": 4, "H2": 3, "H3": 3}

MACHINE_X = (14, 18, 22, 26, 30, 34)
MACHINE_Y = (3, 6, 9, 12)


def _layout(machine_counts=None):
    counts = list(machine_counts) if machine_counts else [s["machines"] for s in STAGES]
    if len(counts) != len(STAGES) or any(c < 1 or c > 24 for c in counts):
        raise ValueError("machine_counts 必须为 6 个 1–24 的整数")
    rows = MACHINE_Y if max(counts) <= len(MACHINE_Y) else tuple(3 + 3 * i for i in range(max(counts)))
    free = set()
    for x in range(3, 13):
        for y in range(2, 16):
            free.add((x, y))
    # V18：货架横向布置（三排横货架，取货点在上下两侧）
    racks = set()
    for y0 in (4, 7, 10):
        for y in (y0, y0 + 1):
            for x in range(4, 12):
                racks.add((x, y))
    free -= racks
    free.add((3, 15))

    for x0 in MACHINE_X:
        for x in (x0 - 1, x0 + 2):
            for y in range(2, 16):
                free.add((x, y))
    for y in (2, 5, 8, 11, 14, 15):
        for x in range(13, 37):
            free.add((x, y))

    machines = []
    for stage_index, stage in enumerate(STAGES):
        x0 = MACHINE_X[stage_index]
        for k in range(counts[stage_index]):
            y0 = rows[k]
            for x in range(x0, x0 + 2):
                for y in range(y0, y0 + 2):
                    free.discard((x, y))
            machines.append({
                "machine_id": "",
                "stage_index": stage_index,
                "x0": x0, "y0": y0, "w": 2, "h": 2,
                "buffer": (x0 - 1, y0),
            })

    for x in range(3, 37):
        for y in (16, 17):
            free.add((x, y))
    for x in (13, 17, 21, 25, 29, 33):
        free.add((x, 15))

    homes = [(12, 16), (13, 16), (14, 16)]
    chargers = [(3, 16), (36, 16), (18, 16), (24, 16)]
    for cell in homes + chargers:
        free.add(cell)
    return free, racks, machines, chargers, homes


def build_v16(seed: int = 101, horizon_s: float = 2400.0, amr_count: int = 3,
              urgent_jobs: int = 0, dispatch_policy: str = "global_lexicographic",
              machine_counts=None, wip_capacity=None, wip_target=None, wip_initial=0,
              stage_times=None, stage_stagger=0.0, lane_control=False, units_scale=1,
              demand_boost: float = 1.0, urgent_count_range=(2, 3),
              urgent_units_range=(1, 1), urgent_due_range=(480, 720)):
    counts = list(machine_counts) if machine_counts else [s["machines"] for s in STAGES]
    times = list(stage_times) if stage_times else [s["process_s"] for s in STAGES]
    if len(times) != len(STAGES) or any(t <= 0 for t in times):
        raise ValueError("stage_times 必须为 6 个正数")
    free, racks, machines, chargers, homes = _layout(counts)
    obstacles = [[x, y] for x in range(GRID_W) for y in range(GRID_H) if (x, y) not in free]

    # 统一编号：WS01–WS16
    for index, machine in enumerate(machines, start=1):
        machine["machine_id"] = f"WS{index:02d}"

    materials = []
    for pid, (label, weight, bin_pieces) in PARTS.items():
        materials.append({"material_id": f"P{pid}", "label": f"零件{pid}-{label}",
                          "unit": "piece", "weight_kg": weight, "bin_pieces": bin_pieces})
    for k in range(1, len(STAGES)):
        materials.append({"material_id": f"wip_{k}", "label": f"工序{k}半成品",
                          "unit": "piece", "weight_kg": 2.0, "bin_pieces": 1})

    products = []
    for stage_index in range(1, len(STAGES) + 1):
        for model in MODELS:
            requirements = {}
            if stage_index > 1:
                requirements[f"wip_{stage_index - 1}"] = 1
            for pid, (models, qty) in BOM[stage_index].items():
                if model in models:
                    requirements[f"P{pid}"] = qty
            products.append({"product_id": f"op{stage_index}_{model}",
                             "label": f"{STAGES[stage_index - 1]['label']}-{model}",
                             "material_requirements": requirements})

    stations = []
    for stage_index, stage in enumerate(STAGES, start=1):
        stage_machines = [m for m in machines if m["stage_index"] == stage_index - 1]
        parts_here = {pid for pid, (models, _qty) in BOM[stage_index].items()}
        for machine in stage_machines:
            capacity, initial, reorder, target = {}, {}, {}, {}
            for pid in parts_here:
                qty = BOM[stage_index][pid][1]
                bin_pieces = PARTS[pid][2]
                capacity[f"P{pid}"] = max(bin_pieces, ((4 * qty + bin_pieces - 1) // bin_pieces) * bin_pieces)
                initial[f"P{pid}"] = ((2 * qty + bin_pieces - 1) // bin_pieces) * bin_pieces
                reorder[f"P{pid}"] = max(1, 2 * qty)
                target[f"P{pid}"] = max(bin_pieces, ((4 * qty + bin_pieces - 1) // bin_pieces) * bin_pieces)
            if stage_index > 1:
                capacity[f"wip_{stage_index - 1}"] = int(wip_capacity) if wip_capacity else 16
                initial[f"wip_{stage_index - 1}"] = min(int(wip_initial),
                                                        int(wip_capacity) if wip_capacity else 16)
                reorder[f"wip_{stage_index - 1}"] = max(1, (int(wip_target) if wip_target else 10) // 2)
                target[f"wip_{stage_index - 1}"] = int(wip_target) if wip_target else 10
            stations.append({
                "station_id": machine["machine_id"],
                "label": f'{machine["machine_id"]}（{stage["label"]}）',
                "position": list(machine["buffer"]),
                "processing_times_s": {p["product_id"]: times[stage_index - 1] for p in products
                                       if p["product_id"].startswith(f"op{stage_index}_")},
                "inventory_capacity": capacity,
                "initial_inventory": initial,
                "reorder_points": reorder,
                "target_stocks": target,
                "produces": (f"wip_{stage_index}" if stage_index < len(STAGES) else None),
                "output_capacity": 4,
            })

    # 立库：4 条巷道 × 6 个货位，每种零件 2 个货位
    # 库存按"整个时域的需求"放，避免跑一半仓库先空
    demand = {pid: 0 for pid in PARTS}
    for model in MODELS:
        for stage_index in range(1, len(STAGES) + 1):
            for pid, (models, qty) in BOM[stage_index].items():
                if model in models:
                    demand[pid] += int(UNITS_PER_MODEL[model] * qty * int(units_scale) * float(demand_boost))
    slots = []
    # 货架上下两侧的取货点：4 条横向巷道 × 6 个位置 = 24 个货位
    slot_positions = [(x, y) for y in (3, 6, 9, 12) for x in (4, 5, 7, 8, 10, 11)]
    for pid, (_label, _weight, bin_pieces) in PARTS.items():
        for j in range(2):
            index = (pid - 1) * 2 + j
            capacity = max(bin_pieces * 2, int(demand[pid] * 0.7))
            initial = min(capacity, max(bin_pieces, int(demand[pid] * 0.6)))
            slots.append({"slot_id": f"S_P{pid}_{j + 1}",
                          "position": list(slot_positions[index]),
                          "capacity_pieces": capacity,
                          "initial_inventory": {f"P{pid}": initial}})
    initial_inventory = {f"P{pid}": 0 for pid in PARTS}
    for slot in slots:
        for mid, qty in slot["initial_inventory"].items():
            initial_inventory[mid] += qty

    vehicles = [{
        "vehicle_id": f"AMR_{i + 1:02d}",
        "home_position": list(homes[i % len(homes)]),
        "capacity_pieces": 500,
        "capacity_kg": 250.0,
        "capacity_bins": 3,
        "speed_m_s": 1.2,
        "pickup_time_s": 10.0,
        "dropoff_time_s": 10.0,
        "service_jitter_s": 5.0,
    } for i in range(amr_count)]

    # 订单：每个产品单位、每道工序一张作业单，轮流分给该工序的设备
    orders = []
    order_index = 0
    offset = (seed % 13) * 2.0
    for model in MODELS:
        for unit in range(UNITS_PER_MODEL[model] * int(units_scale)):
            for stage_index in range(1, len(STAGES) + 1):
                stage_stations = [s for s in stations
                                  if any(pid.startswith(f"op{stage_index}_") for pid in s["processing_times_s"])]
                station = stage_stations[(unit + stage_index) % len(stage_stations)]
                orders.append({
                    "order_id": f"O{order_index:04d}",
                    "station_id": station["station_id"],
                    "product_id": f"op{stage_index}_{model}",
                    "quantity": 1,
                    "release_time_s": round(offset + unit * 120.0
                                            + (stage_index - 1) * (5.0 + stage_stagger), 3),
                    "due_time_s": round(offset + unit * 120.0
                                        + (stage_index - 1) * stage_stagger
                                        + 300.0 + stage_index * 150.0, 3),
                    "priority": 10 if unit == 0 and stage_index == 6 else 0,
                    "urgent": unit == 0 and stage_index == 6,
                })
                order_index += 1

    # V21：随机急单——数量 8–15、到达时刻随机、交期 300–480 s、数量 1–3 件
    if urgent_jobs is None:
        urgent_rng = random.Random(int(seed) * 100003 + 17)
        n_urgent = urgent_rng.randint(*urgent_count_range)
        arrivals = []
        while len(arrivals) < n_urgent:
            moment = urgent_rng.uniform(0.0, max(1.0, horizon_s * 0.85))
            if all(abs(moment - other) >= 120.0 for other in arrivals):
                arrivals.append(moment)
        arrivals.sort()
        for job, release in enumerate(arrivals):
            model = urgent_rng.choice(MODELS)
            units = urgent_rng.randint(*urgent_units_range)
            due_span = urgent_rng.randint(*urgent_due_range)
            for unit in range(units):
                for stage_index in range(1, len(STAGES) + 1):
                    stage_stations = [s for s in stations
                                      if any(pid.startswith(f"op{stage_index}_") for pid in s["processing_times_s"])]
                    station = urgent_rng.choice(stage_stations)
                    orders.append({
                        "order_id": f"U{job:02d}_{unit}_{stage_index}",
                        "station_id": station["station_id"],
                        "product_id": f"op{stage_index}_{model}",
                        "quantity": 1,
                        "release_time_s": round(release, 3),
                        "due_time_s": round(release + due_span + (stage_index - 1) * 30.0, 3),
                        "priority": 50,
                        "urgent": True,
                    })
    else:
        for job in range(urgent_jobs):
            release = 600.0 + job * 300.0
            model = MODELS[job % len(MODELS)]
            for stage_index in range(1, len(STAGES) + 1):
                stage_stations = [s for s in stations
                                  if any(pid.startswith(f"op{stage_index}_") for pid in s["processing_times_s"])]
                station = stage_stations[job % len(stage_stations)]
                orders.append({
                    "order_id": f"U{job:02d}_{stage_index}",
                    "station_id": station["station_id"],
                    "product_id": f"op{stage_index}_{model}",
                    "quantity": 1,
                    "release_time_s": round(offset + release, 3),
                    "due_time_s": round(offset + release + 480.0 + stage_index * 20.0, 3),
                    "priority": 50,
                    "urgent": True,
                })

    config = {
        "schema_version": 1,
        "scenario_name": f"V16_parts_seed{seed}",
        "horizon_s": horizon_s,
        "materials": materials,
        "products": products,
        "stations": stations,
        "orders": orders,
        "warehouse": {"position": [3, 14], "initial_inventory": initial_inventory, "slots": slots},
        "vehicle": vehicles[0],
        "vehicles": vehicles,
        "grid": {"width": GRID_W, "height": GRID_H, "cell_size_m": CELL_M, "obstacles": obstacles,
                 "lane_rows": ([[16, 1], [17, -1]] if lane_control else []),
                 "intersection_cells": ([[x, 16] for x in (13, 17, 21, 25, 29, 33)]
                                        + [[x, 17] for x in (13, 17, 21, 25, 29, 33)]
                                        if lane_control else [])},
        "chargers": [{"charger_id": f"CH{i + 1}", "position": list(pos),
                      "power_w": 600.0, "efficiency": 0.9} for i, pos in enumerate(chargers)],
        "battery": {"capacity_wh": 400.0, "energy_per_m_wh": 0.1, "idle_power_w": 30.0,
                    "charge_threshold_pct": 30.0, "charge_target_pct": 90.0, "reserve_pct": 10.0},
        "inbound_receipts": [],
        "faults": {"enabled": True, "mtbf_s": 3600.0, "mttr_mean_s": 900.0,
                   "mttr_sigma": 180.0, "repair_dist": "normal",
                   "mttr_min_s": 540.0, "mttr_max_s": 1260.0, "seed": 11 + seed, "keep_cargo": True},
        "machine_faults": {"enabled": True, "mtbf_min_s": 14400.0, "mtbf_max_s": 28800.0,
                           "mttr_mean_s": 600.0, "mttr_sigma": 120.0,
                           "repair_dist": "normal", "mttr_min_s": 390.0, "mttr_max_s": 810.0,
                           "seed": 13 + seed},
        "dispatch_policy": dispatch_policy,
        "order_aging_per_s": 0.05,
        "urgent_priority_boost": 20.0,
        "path_planner": "uniform",
        "parameter_sources": {
            "bom": "BOM.xls Sheet1：6 道工序 × 12 种零件，H1/H2/H3 三种型号；零件1为多功能小件，用于工序1-3。",
            "naming": "按参考论文的工位口径命名 WS01–WS16；工序1–6 只是工艺分组。",
            "layout": "6 道工序按 4/4/2/2/2/2 台设备（16 个工位），1 格宽巷道；仓库为普通货架，取货点在货架两侧。",
            "weight": "零件重量与每箱件数为仿真假设：小件 0.4–3kg、中件 4–8kg、大件 12–15kg；每箱≤25kg。",
            "vehicle": "AMR 载重 250kg、件数上限 500（重量先到先限），20s 上下料。",
            "washing": "原 420s 批量清洗简化为 60s/件。",
        },
    }
    meta = {
        "zones": {"warehouse": (3, 2, 12, 15), "production": (13, 2, 36, 15)},
        "racks": sorted(racks),
        "rack_labels": [("货架1", (7, 4)), ("货架2", (7, 7)), ("货架3", (7, 10))],
        "machines": machines,
        "chargers": chargers,
        "homes": homes[:amr_count],
    }
    return config, meta




























