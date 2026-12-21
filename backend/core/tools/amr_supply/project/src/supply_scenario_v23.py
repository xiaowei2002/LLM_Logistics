"""V23：差异化场景——成批释放 + 可行急单 + 中等电量约束。"""
from __future__ import annotations

from .supply_scenario_v21 import build_v21


def build_v23(seed: int = 101, horizon_s: float = 8000.0, amr_count: int = 20,
              units_scale: int = 2, amr_speed: float = 1.2,
              dispatch_policy: str = "nearest_vehicle",
              release_interval: float = 300.0):
    cfg, meta = build_v21(seed, horizon_s=horizon_s, urgent_jobs=None,
                          amr_count=amr_count, units_scale=units_scale,
                          amr_speed=amr_speed, dispatch_policy=dispatch_policy)
    cfg["battery"] = {"capacity_wh": 300.0, "energy_per_m_wh": 0.12,
                      "idle_power_w": 30.0, "charge_threshold_pct": 25.0,
                      "charge_target_pct": 85.0, "reserve_pct": 10.0}
    cfg["chargers"] = [{"charger_id": f"CH-{i+1}", "position": pos}
                       for i, pos in enumerate([(20, 4), (20, 8), (20, 12),
                                                (20, 20), (20, 28), (20, 33)])]
    orders = sorted(cfg["orders"], key=lambda o: o["release_time_s"])
    for index, order in enumerate(orders):
        release = 20.0 + (index // 12) * float(release_interval)
        order["release_time_s"] = release
        if order.get("urgent"):
            order["due_time_s"] = release + 750.0
        else:
            order["due_time_s"] = release + 1000.0
    cfg["orders"] = orders
    return cfg, meta

