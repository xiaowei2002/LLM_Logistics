"""V32：物理合法布局——2×2 设备、2 格通道、中央双向道 2 格、四周环路 2 格、无方向约束。"""
from __future__ import annotations

from .supply_scenario_v24 import build_v24

MODULE_W = 18
MODULE_H = 14
COL_X = [22, 40, 58, 76]
ROW_Y = [2, 18]
MODULE_STAGE = [0, 0, 1, 1, 2, 3, 4, 5]
MACHINE_COLS = [2, 6, 10, 14]


def module_positions(index: int, count: int):
    x0 = COL_X[index % 4]
    y0 = ROW_Y[index // 4]
    result = []
    for i in range(count):
        if i < 4:
            mx, my = x0 + MACHINE_COLS[i], y0 + 3
            buffer = (mx, y0 + 5)
        else:
            mx, my = x0 + MACHINE_COLS[i - 4], y0 + 9
            buffer = (mx, y0 + 8)
        result.append((mx, my, buffer))
    return result


def build_v32(seed: int = 101, horizon_s: float = 8000.0, amr_count: int = 10,
              units_scale: int = 2, amr_speed: float = 1.2,
              dispatch_policy: str = "nearest_vehicle",
              release_interval: float = 150.0):
    cfg, meta = build_v24(seed, horizon_s=horizon_s, amr_count=amr_count,
                          units_scale=units_scale, amr_speed=amr_speed,
                          dispatch_policy=dispatch_policy,
                          release_interval=release_interval)
    stations = cfg["stations"]
    by_stage = {}
    for st in stations:
        product = next(iter(st["processing_times_s"]))
        stage = int(product.split("_")[0][2:]) - 1
        by_stage.setdefault(stage, []).append(st)

    machine_cells = []
    for module_index, stage in enumerate(MODULE_STAGE):
        items = by_stage.get(stage, [])
        if stage in (0, 1):
            part = module_index % 2
            group = items[part * 8:(part + 1) * 8]
        else:
            group = items
        for st, (mx, my, buffer) in zip(group, module_positions(module_index, len(group))):
            st["position"] = list(buffer)
            machine_cells.extend([[mx, my], [mx + 1, my], [mx, my + 1], [mx + 1, my + 1]])

    rack_cells = []
    for x in range(4, 17):
        rack_cells += [[x, 4], [x, 5], [x, 33], [x, 34]]
    for x in (5, 8, 11, 14):
        for y in range(9, 30):
            rack_cells.append([x, y])
    cfg["grid"]["obstacles"] = [list(c) for c in sorted({tuple(c) for c in machine_cells}
                                                        | {tuple(c) for c in rack_cells})]
    cfg["grid"]["lane_rows"] = []
    cfg["grid"]["lane_min_x"] = 0
    cfg["grid"]["intersection_cells"] = []

    reserved = {tuple(o) for o in cfg["grid"]["obstacles"]}
    reserved |= {tuple(st["position"]) for st in cfg["stations"]}
    reserved.add(tuple(cfg["warehouse"]["position"]))
    free = [(x, y) for x in range(2, 20) for y in range(2, 41) if (x, y) not in reserved]
    for i, slot in enumerate(cfg["warehouse"]["slots"]):
        slot["position"] = list(free[(i * 5) % len(free)])
    return cfg, meta
