"""V24：高利用率场景——10 AMR、订单释放翻倍、中等电量约束。"""
from __future__ import annotations

from .supply_scenario_v23 import build_v23


def build_v24(seed: int = 101, horizon_s: float = 8000.0, amr_count: int = 10,
              units_scale: int = 2, amr_speed: float = 1.2,
              dispatch_policy: str = "nearest_vehicle",
              release_interval: float = 150.0):
    cfg, meta = build_v23(seed, horizon_s=horizon_s, amr_count=amr_count,
                          units_scale=units_scale, amr_speed=amr_speed,
                          dispatch_policy=dispatch_policy,
                          release_interval=release_interval)
    cfg["battery"] = {"capacity_wh": 240.0, "energy_per_m_wh": 0.15,
                      "idle_power_w": 30.0, "charge_threshold_pct": 25.0,
                      "charge_target_pct": 85.0, "reserve_pct": 10.0}
    cfg["chargers"] = [{"charger_id": f"CH-{i+1}", "position": pos}
                       for i, pos in enumerate([(20, 6), (20, 12), (20, 20),
                                                (20, 28), (20, 33)])]
    for order in cfg["orders"]:
        if order.get("urgent"):
            order["due_time_s"] = order["release_time_s"] + 650.0
        else:
            order["due_time_s"] = order["release_time_s"] + 900.0
    blocked = {tuple(o) for o in cfg["grid"]["obstacles"]}
    homes = []
    for i in range(30):
        x = 2 + (i % 12) * 2
        y = 2 if i < 12 else 39
        if (x, y) not in blocked:
            homes.append([x, y])
    for i, vehicle in enumerate(cfg["vehicles"]):
        vehicle["home_position"] = homes[i % len(homes)] if homes else [28, 18]
    return cfg, meta
