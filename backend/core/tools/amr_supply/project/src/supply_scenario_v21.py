"""V21：V20 的放大版，48 工位、4 列设备块，三条两格宽单向主干道。

网格 80×42：
- 仓库 x=2..18，y=2..39；6 个货架、24 个货位、右侧 4 个门；
- 主干道 y=6/7（西行）、y=20/21（西行）、y=36/37（东行），两格宽；
- 竖向连接 x=19/20、40/41、58/59、74/75；
- 上带：工序1（2列×4行=8）、工序2（8）、工序3（2，靠右）；
- 下带：工序4（2，靠右）、工序5（3）、工序6（1，靠左）。
"""
from __future__ import annotations

from .supply_scenario_v16 import BOM, MODELS, PARTS, STAGES, UNITS_PER_MODEL, build_v16

GRID_W, GRID_H = 100, 42
LANE_ROWS = ((6, -1), (7, -1), (20, -1), (21, 1), (36, 1), (37, 1))
DOORS = ((18, 6), (18, 7), (18, 36), (18, 37))
ZONE_LAYOUT = {
    1: [(x, y) for x in (28, 32, 36, 40) for y in (9, 12, 15, 18)],
    2: [(x, y) for x in (52, 56, 60, 64) for y in (9, 12, 15, 18)],
    3: [(76, 9), (80, 9), (76, 12), (80, 12)],
    4: [(76, 23), (80, 23), (76, 26), (80, 26)],
    5: [(52, 23), (56, 23), (60, 23), (52, 26), (56, 26), (60, 26)],
    6: [(28, 23), (32, 23)],
}


def build_v21(seed: int = 101, horizon_s: float = 2400.0, amr_count: int = 6,
              urgent_jobs=None, dispatch_policy: str = "nearest_vehicle",
              machine_counts=None, amr_speed: float = 1.2, units_scale: int = 1,
              stage_times=(75, 65, 18, 22, 60, 30), reservation_window=8,
              intersection_window=2):
    if machine_counts is None:
        machine_counts = (16, 16, 4, 4, 6, 2)
    config, meta = build_v16(seed, horizon_s=horizon_s, urgent_jobs=urgent_jobs,
                             amr_count=amr_count, dispatch_policy=dispatch_policy,
                             machine_counts=machine_counts, units_scale=units_scale,
                             stage_times=stage_times, demand_boost=3.0)
    config["reservation_window_cells"] = int(reservation_window)
    config["reservation_intersection_window_cells"] = int(intersection_window)

    free = set()
    for x in range(2, 19):
        for y in range(2, 40):
            free.add((x, y))
    for x in range(22, 96):
        for y in range(8, 36):
            free.add((x, y))
    for x in range(19, 96):
        for y in (6, 7, 20, 21, 36, 37):
            free.add((x, y))
    for x in (19, 20, 24, 44, 48, 70, 74, 84, 94, 95):
        for y in range(2, 38):
            free.add((x, y))
    for x in (18,):
        for y in (6, 7, 36, 37):
            free.add((x, y))
    # 竖向支路
    for x in (24, 26, 44, 48, 70, 74, 84):
        for y in range(8, 36):
            free.add((x, y))
    # 横向支路
    for y in (8, 11, 14, 17, 22, 25, 28, 31, 34):
        for x in range(24, 96):
            free.add((x, y))

    # 工位重排：每工序一块
    stage_stations = {}
    for station in config["stations"]:
        prefix = next(iter(station["processing_times_s"]))
        stage = int(prefix.split("_")[0][2:])
        stage_stations.setdefault(stage, []).append(station["station_id"])
    for stage, ids in stage_stations.items():
        ids.sort()
        cells = ZONE_LAYOUT[stage]
        for index, sid in enumerate(ids):
            x, y = cells[index]
            for dx in (0, 1):
                for dy in (0, 1):
                    free.discard((x + dx, y + dy))
            station = next(s for s in config["stations"] if s["station_id"] == sid)
            station["position"] = [x - 1, y]

    # 货架
    for x in range(4, 17):
        for y in (4, 5, 33, 34):
            free.discard((x, y))
    for x in (5, 8, 11, 14):
        for y in range(9, 30):
            free.discard((x, y))
    demand = {pid: 0 for pid in PARTS}
    for model in MODELS:
        for stage in range(1, len(STAGES) + 1):
            for pid, (models, qty) in BOM[stage].items():
                if model in models:
                    demand[pid] += UNITS_PER_MODEL[model] * qty * int(units_scale) * 6
    positions = []
    for mid_x in (6, 13):
        for y in (3, 6, 31, 35):
            positions.append((mid_x, y))
    for x in (5, 8, 11, 14):
        for y in (13, 24):
            positions.append((x - 1, y))
            positions.append((x + 1, y))
    slots = []
    for index, (x, y) in enumerate(positions[:24]):
        pid = index // 2 + 1
        bin_pieces = PARTS[pid][2]
        capacity = max(bin_pieces * 2, int(demand[pid] * 1.0))
        initial = min(capacity, max(bin_pieces, int(demand[pid] * 0.9)))
        slots.append({"slot_id": f"S_P{pid}_{index % 2 + 1}", "position": [x, y],
                      "capacity_pieces": capacity,
                      "initial_inventory": {f"P{pid}": initial}})
    config["warehouse"]["slots"] = slots
    inventory = {f"P{pid}": 0 for pid in PARTS}
    for slot in slots:
        for mid, qty in slot["initial_inventory"].items():
            inventory[mid] += qty
    config["warehouse"]["initial_inventory"] = inventory
    for station in config["stations"]:
        for key in list(station["target_stocks"]):
            if key.startswith("wip_"):
                station["target_stocks"][key] = 1
                station["inventory_capacity"][key] = 2
                station["reorder_points"][key] = 0
            else:
                box = PARTS[int(key[1:])][2]
                station["inventory_capacity"][key] = max(
                    station["inventory_capacity"][key],
                    station["target_stocks"][key] + box)
    config["warehouse"]["position"] = [2, 6]

    charger_positions = [(20, 12), (20, 28), (20, 4), (20, 33)]
    config["chargers"] = [{"charger_id": f"CH{i + 1}", "position": list(pos),
                           "power_w": 600.0, "efficiency": 0.9}
                          for i, pos in enumerate(charger_positions)]
    homes = [[3, 3], [3, 38], [17, 3], [17, 38]]
    for index, vehicle in enumerate(config["vehicles"]):
        vehicle["home_position"] = list(homes[index % len(homes)])
    for vehicle in config["vehicles"]:
        vehicle["speed_m_s"] = float(amr_speed)
    config["vehicle"] = config["vehicles"][0]
    config["path_planner"] = "astar"
    obstacles = [[x, y] for x in range(GRID_W) for y in range(GRID_H) if (x, y) not in free]
    config["grid"] = {
        "width": GRID_W, "height": GRID_H, "cell_size_m": 1.0, "obstacles": obstacles,
        "lane_rows": [list(item) for item in LANE_ROWS],
        "lane_min_x": 19,
        "intersection_cells": [[x, y] for x in (18, 19, 20, 24, 44, 48, 70, 74, 84, 94, 95)
                               for y in (6, 7, 20, 21, 36, 37)],
    }
    config["intersection_hold_s"] = 2.0
    return config, {"layout": "v20", "doors": DOORS, "zones": ZONE_LAYOUT}







