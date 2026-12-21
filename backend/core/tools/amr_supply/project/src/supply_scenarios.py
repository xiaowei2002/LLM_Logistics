"""可复现算例生成器（V05）。

同一 seed + 同一 profile 总是产出同一份订单流、来料和车队配置，
这样"配对多种子比较"才成立：不同策略跑的是同一批订单，差异只来自派单。
"""
from __future__ import annotations

import math
import random

PROFILES: dict[str, dict] = {
    # 小算例：跑得快，用来做接口与守恒验证。
    "smoke": {
        "horizon_s": 600.0,
        "grid": (16, 9),
        "stations": [("W1", (14, 2), "part_A", 30.0), ("W2", (14, 6), "part_B", 40.0)],
        "vehicles": [("AMR_01", (1, 3), 4, 1.0), ("AMR_02", (1, 5), 4, 1.15)],
        "order_rate_per_s": 1 / 40.0,
        "quantity_range": (2, 4),
        "due_slack_s": 260.0,
        "due_per_unit_s": 20.0,
        "urgent_prob": 0.1,
        "receipt_interval_s": 300.0,
        "receipt_quantity": 20,
        "station_capacity": 6,
        "station_initial": 3,
        "station_reorder": 2,
        "station_target": 5,
        "capacity_a": 60,
        "capacity_b": 60,
        "initial_a": 20,
        "initial_b": 20,
        "aging": 0.05,
        "urgent_boost": 20.0,
    },
    # 主实验：6 个工位、3 台车、需求接近车队与工位能力，能产生排队与缺料。
    "loaded": {
        "horizon_s": 1200.0,
        "grid": (17, 11),
        "stations": [
            ("W1", (15, 1), "part_A", 30.0),
            ("W2", (15, 4), "part_A", 32.0),
            ("W3", (15, 7), "part_A", 28.0),
            ("W4", (15, 2), "part_B", 40.0),
            ("W5", (15, 5), "part_B", 42.0),
            ("W6", (15, 8), "part_B", 38.0),
        ],
        "vehicles": [("AMR_01", (1, 3), 3, 1.0), ("AMR_02", (1, 5), 3, 1.15), ("AMR_03", (1, 7), 2, 1.0)],
        "order_rate_per_s": 1 / 26.0,
        "quantity_range": (2, 5),
        "due_slack_s": 240.0,
        "due_per_unit_s": 25.0,
        "urgent_prob": 0.12,
        "receipt_interval_s": 240.0,
        "receipt_quantity": 30,
        "station_capacity": 6,
        "station_initial": 3,
        "station_reorder": 2,
        "station_target": 5,
        "capacity_a": 200,
        "capacity_b": 200,
        "initial_a": 60,
        "initial_b": 60,
        "aging": 0.05,
        "urgent_boost": 20.0,
    },
    # V06：电量/充电与故障。布局与 loaded 相同，另加两个充电位、电池模型和随机故障。
    "energy": {
        "horizon_s": 1200.0,
        "grid": (17, 11),
        "stations": [
            ("W1", (15, 1), "part_A", 30.0),
            ("W2", (15, 4), "part_A", 32.0),
            ("W3", (15, 7), "part_A", 28.0),
            ("W4", (15, 2), "part_B", 40.0),
            ("W5", (15, 5), "part_B", 42.0),
            ("W6", (15, 8), "part_B", 38.0),
        ],
        "vehicles": [("AMR_01", (1, 3), 3, 1.0), ("AMR_02", (1, 5), 3, 1.15), ("AMR_03", (1, 7), 2, 1.0)],
        "order_rate_per_s": 1 / 26.0,
        "quantity_range": (2, 5),
        "due_slack_s": 240.0,
        "due_per_unit_s": 25.0,
        "urgent_prob": 0.12,
        "receipt_interval_s": 240.0,
        "receipt_quantity": 30,
        "station_capacity": 6,
        "station_initial": 3,
        "station_reorder": 2,
        "station_target": 5,
        "capacity_a": 200,
        "capacity_b": 200,
        "initial_a": 60,
        "initial_b": 60,
        "aging": 0.05,
        "urgent_boost": 20.0,
        "energy": {
            "capacity_wh": 150.0,
            "energy_per_m_wh": 0.1,
            "idle_power_w": 30.0,
            "charge_threshold_pct": 60.0,
            "charge_target_pct": 90.0,
            "reserve_pct": 15.0,
        },
        "chargers": [
            ("CH1", (2, 1), 600.0, 0.9),
            ("CH2", (2, 6), 600.0, 0.9),
        ],
        "faults": None,
    },    # 压力：更密订单、更小批量、更短交期，用来暴露策略差异。
    "stress": {
        "horizon_s": 1200.0,
        "grid": (17, 11),
        "stations": [
            ("W1", (15, 1), "part_A", 30.0),
            ("W2", (15, 4), "part_A", 32.0),
            ("W3", (15, 7), "part_A", 28.0),
            ("W4", (15, 2), "part_B", 40.0),
            ("W5", (15, 5), "part_B", 42.0),
            ("W6", (15, 8), "part_B", 38.0),
        ],
        "vehicles": [("AMR_01", (1, 3), 2, 1.0), ("AMR_02", (1, 5), 2, 1.15), ("AMR_03", (1, 7), 2, 1.0)],
        "order_rate_per_s": 1 / 16.0,
        "quantity_range": (2, 4),
        "due_slack_s": 180.0,
        "due_per_unit_s": 18.0,
        "urgent_prob": 0.2,
        "receipt_interval_s": 180.0,
        "receipt_quantity": 30,
        "station_capacity": 6,
        "station_initial": 3,
        "station_reorder": 2,
        "station_target": 5,
        "capacity_a": 200,
        "capacity_b": 200,
        "initial_a": 60,
        "initial_b": 60,
        "aging": 0.05,
        "urgent_boost": 20.0,
    },
}

# V06：故障档 = 电量档 + 随机故障（同一布局和订单流，便于做“有故障/无故障”对照）。
# V07：批量到达档——同一时刻放出一批订单，制造"多需求竞争同一批车"的派单场景。
PROFILES["burst"] = dict(PROFILES["loaded"])
PROFILES["burst"]["arrival_mode"] = "batch"
PROFILES["burst"]["batch_interval_s"] = 45.0
PROFILES["burst"]["batch_size"] = 4

PROFILES["fault"] = dict(PROFILES["energy"])
PROFILES["fault"]["faults"] = {
    "enabled": True,
    "mtbf_s": 900.0,
    "mttr_mean_s": 240.0,
    "mttr_sigma": 0.45,
    "seed": 2026,
    "keep_cargo": True,
}

MATERIAL_BY_PRODUCT = {"part_A": "raw_A", "part_B": "raw_B"}


def _wall(width: int, height: int) -> list[list[int]]:
    """在 x = width//2 处留南北两处三格宽缺口，制造绕行但不至于单口拥堵。"""
    x = width // 2
    gaps = {1, 2, 3, 7, 8, 9}
    return [[x, y] for y in range(height) if y not in gaps]


def build(seed: int, profile: str = "loaded", **overrides) -> dict:
    """生成一份完整配置字典（可直接 SupplyConfig.from_dict）。"""
    if profile not in PROFILES:
        raise ValueError(f"未知profile: {profile}")
    params = dict(PROFILES[profile])
    params.update(overrides)
    rng = random.Random(seed)
    width, height = params["grid"]

    stations = []
    station_specs = params["stations"]
    materials_used = sorted({MATERIAL_BY_PRODUCT[s[2]] for s in station_specs})
    for station_id, position, product_id, process_s in station_specs:
        material = MATERIAL_BY_PRODUCT[product_id]
        stations.append({
            "station_id": station_id,
            "label": f"{station_id}（{product_id}）",
            "position": list(position),
            "processing_times_s": {product_id: process_s},
            "inventory_capacity": {material: int(params["station_capacity"])},
            "initial_inventory": {material: int(params["station_initial"])},
            "reorder_points": {material: int(params["station_reorder"])},
            "target_stocks": {material: int(params["station_target"])},
        })

    # 订单：泊松到达 + 批量 + 交期；急单按概率插入并收紧交期。
    orders = []
    index = 0

    def append_order(release: float) -> None:
        nonlocal index
        station_id, _, product_id, _ = station_specs[rng.randrange(len(station_specs))]
        quantity = rng.randint(*params["quantity_range"])
        urgent = rng.random() < params["urgent_prob"]
        lead = params["due_slack_s"] + quantity * params["due_per_unit_s"]
        if urgent:
            lead *= 0.45
        orders.append({
            "order_id": f"O{index:04d}",
            "station_id": station_id,
            "product_id": product_id,
            "quantity": quantity,
            "release_time_s": round(release, 3),
            "due_time_s": round(release + lead, 3),
            "priority": 10 if urgent else 0,
            "urgent": urgent,
        })
        index += 1

    if params.get("arrival_mode") == "batch":
        cursor = 0.0
        while cursor < params["horizon_s"]:
            for _ in range(int(params["batch_size"])):
                append_order(cursor)
            cursor += params["batch_interval_s"]
    else:
        # 保持与 V05/V06 完全相同的随机数取用顺序，旧 seed 仍复现旧订单流。
        t = 0.0
        while True:
            t += rng.expovariate(params["order_rate_per_s"])
            if t >= params["horizon_s"]:
                break
            append_order(t)

    cap_a = int(params["capacity_a"])
    cap_b = int(params["capacity_b"])
    init_a = int(params["initial_a"])
    init_b = int(params["initial_b"])
    slots = [
        {"slot_id": "S_A1", "position": [2, 2], "capacity_pieces": cap_a // 3,
         "initial_inventory": {"raw_A": init_a // 2}},
        {"slot_id": "S_A2", "position": [2, 4], "capacity_pieces": cap_a - cap_a // 3,
         "initial_inventory": {"raw_A": init_a - init_a // 2}},
        {"slot_id": "S_B1", "position": [3, 6], "capacity_pieces": cap_b // 3,
         "initial_inventory": {"raw_B": init_b // 2}},
        {"slot_id": "S_B2", "position": [3, 8], "capacity_pieces": cap_b - cap_b // 3,
         "initial_inventory": {"raw_B": init_b - init_b // 2}},
    ]
    receipts = []
    arrival = params["receipt_interval_s"]
    n = 0
    while arrival < params["horizon_s"]:
        material = "raw_A" if n % 2 == 0 else "raw_B"
        slot = "S_A2" if material == "raw_A" else "S_B2"
        receipts.append({
            "receipt_id": f"IN{n:03d}",
            "material_id": material,
            "quantity": params["receipt_quantity"],
            "arrival_time_s": arrival,
            "slot_id": slot,
        })
        arrival += params["receipt_interval_s"]
        n += 1

    vehicles = [
        {"vehicle_id": vid, "home_position": list(home), "capacity_pieces": cap,
         "speed_m_s": speed, "pickup_time_s": 2.0, "dropoff_time_s": 2.0}
        for vid, home, cap, speed in params["vehicles"]
    ]

    initial = {"raw_A": 0, "raw_B": 0}
    for slot in slots:
        for material, quantity in slot["initial_inventory"].items():
            initial[material] += quantity

    config = {
        "schema_version": 1,
        "scenario_name": f"{'V06' if profile in {'energy', 'fault'} else 'V05'}_{profile}_seed{seed}",
        "horizon_s": params["horizon_s"],
        "materials": [
            {"material_id": "raw_A", "label": "A类毛坯", "unit": "piece"},
            {"material_id": "raw_B", "label": "B类毛坯", "unit": "piece"},
        ],
        "products": [
            {"product_id": "part_A", "label": "A件当前单元加工", "material_requirements": {"raw_A": 1}},
            {"product_id": "part_B", "label": "B件当前单元加工", "material_requirements": {"raw_B": 1}},
        ],
        "stations": stations,
        "orders": orders,
        "warehouse": {
            "position": [1, 4],
            "initial_inventory": initial,
            "slots": slots,
        },
        "vehicle": vehicles[0],
        "vehicles": vehicles,
        "grid": {
            "width": width,
            "height": height,
            "cell_size_m": 1.0,
            "obstacles": _wall(width, height),
        },
        "inbound_receipts": receipts,
        "dispatch_policy": "global_lexicographic",
        "order_aging_per_s": params["aging"],
        "urgent_priority_boost": params["urgent_boost"],
        "parameter_sources": {
            "scene": f"V05合成算例 profile={profile} seed={seed}；订单为泊松到达，非企业实测。",
            "layout": f"{width}x{height}栅格、1m格长、中墙留两处三格宽缺口；货位与工位坐标为可改假设。",
            "fleet": f"{len(vehicles)}台AMR，载荷/速度为配置值。",
        },
    }
    if params.get("energy"):
        config["battery"] = dict(params["energy"])
        config["parameter_sources"]["energy"] = "电池容量/里程能耗/待机功率/充电阈值为可配置假设值，见文档参数表。"
    if params.get("chargers"):
        config["chargers"] = [
            {"charger_id": cid, "position": list(pos), "power_w": power, "efficiency": eff}
            for cid, pos, power, eff in params["chargers"]
        ]
        config["parameter_sources"]["chargers"] = "充电位坐标、功率与效率为可配置假设；同一位同一时刻只停一台车。"
    if params.get("faults"):
        config["faults"] = dict(params["faults"])
        config["parameter_sources"]["faults"] = "故障间隔指数分布、修复时长对数正态，seed可复现；不宣称企业MTBF。"
    return config


def seeds(profile: str = "loaded", count: int = 5, start: int = 101) -> list[int]:
    return [start + 37 * i for i in range(count)]















