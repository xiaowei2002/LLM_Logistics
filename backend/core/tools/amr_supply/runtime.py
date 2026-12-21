"""V32 车间 AMR 调度仿真运行时。"""
from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path
from typing import Any

PROJECT_DIR = Path(__file__).resolve().parent / "project"
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import torch  # noqa: E402

import src.supply_attention_rules as attention  # noqa: E402
from src.supply_attention_rules import RULES, RuleSelector, build_observation  # noqa: E402
from src.supply_config import SupplyConfig  # noqa: E402
from src.supply_scenario_v32 import build_v32  # noqa: E402
from src.supply_simulator import SupplySimulator  # noqa: E402

CHECKPOINT = PROJECT_DIR / "outputs" / "supply_v32_ppo_ep10.pt"
ACTIONS = ("npr", "mtt", "lit", "mup", "mpp", "earliest_need", "feed_starved")
RULE_LABELS = {
    "ppo": "注意力 PPO",
    "npr": "NPR",
    "mtt": "MTT",
    "lit": "LIT",
    "mup": "MUP",
    "mpp": "MPP",
    "earliest_need": "EDD",
    "feed_starved": "feed_starved",
    "nearest_vehicle": "nearest",
}


def capabilities() -> dict[str, Any]:
    return {
        "data_source": "simulation",
        "policy": "attention_ppo_v32",
        "scenario": "V32 modular workshop (48 stations, 2x2 machines, 2-cell aisles, 20 AMRs)",
        "objective": "makespan (maximum completion time)",
        "supported_intents": ["生成调度方案", "重新运行", "查询结果", "解释指标"],
        "supported_policies": list(RULE_LABELS),
        "amr_count": {"minimum": 1, "maximum": 60, "default": 20},
        "order_count": 132,
        "urgent_order_count": 15,
        "checkpoint": CHECKPOINT.name,
    }


def _completed_orders(sim: SupplySimulator) -> int:
    return sum(1 for order in sim.orders.values()
               if order.completed_units >= order.spec.quantity)


def _run_to_completion(sim: SupplySimulator, horizon_s: float, policy_chooser=None) -> None:
    """分块推进，全部订单完成后立即停止，避免空跑到 horizon。"""
    total_orders = len(sim.orders)
    chunk = 5.0 if policy_chooser is not None else 60.0
    while sim.time_s < horizon_s and not sim.done:
        if policy_chooser is not None:
            actions = policy_chooser()
            sim.dynamic_policy = actions
        sim.run(min(sim.time_s + chunk, horizon_s))
        if total_orders and _completed_orders(sim) == total_orders:
            break


def _ppo_chooser(sim: SupplySimulator, model: RuleSelector):
    indices = [RULES.index(action) for action in ACTIONS]

    def choose() -> str:
        tokens, mask, amrs, amr_mask, globals_ = build_observation(sim)
        with torch.no_grad():
            logits, _ = model(tokens, mask, amrs, amr_mask, globals_)
        return ACTIONS[int(torch.argmax(logits[indices]))]

    return choose


def run_amr_scheduling(
    seed: int = 101,
    amr_count: int = 20,
    policy: str = "ppo",
    demand_factor: float = 1.0,
    horizon_s: float = 8000.0,
) -> dict[str, Any]:
    """运行 V32 AMR 供料调度仿真，返回与页面/智能体兼容的结果字典。"""
    started = time.perf_counter()
    policy = policy if policy in RULE_LABELS else "ppo"
    attention.ZONE_MODE = "module"
    cfg, _ = build_v32(
        int(seed),
        horizon_s=float(horizon_s),
        amr_count=max(1, min(60, int(amr_count))),
        units_scale=2,
        dispatch_policy="nearest_vehicle",
        release_interval=150.0 / max(0.25, float(demand_factor)),
    )
    cfg["start_min_wip"] = 1
    cfg["count_after_start_only"] = True
    sim = SupplySimulator(SupplyConfig.from_dict(cfg))

    if policy == "ppo":
        model = RuleSelector(hidden=128, heads=8)
        state = torch.load(CHECKPOINT, map_location="cpu")
        model.load_state_dict(state)
        model.eval()
        _run_to_completion(sim, float(horizon_s), _ppo_chooser(sim, model))
    else:
        sim.dynamic_policy = policy
        _run_to_completion(sim, float(horizon_s))

    orders = list(sim.orders.values())
    completed_orders = sum(1 for o in orders if o.completed_units >= o.spec.quantity)
    finished_units = sum(o.completed_units for o in orders)
    released = sum(1 for o in orders if o.spec.release_time_s <= sim.time_s)
    completed = completed_orders == len(orders)
    makespan = round(sim.time_s, 1) if completed else None
    metrics_all = sim.metrics()

    metrics = {
        "makespan_s": makespan,
        "completed": completed,
        "completed_orders": completed_orders,
        "total_orders": len(orders),
        "finished_units": finished_units,
        "urgent_orders": sum(1 for o in orders if o.spec.urgent),
        "urgent_completed_orders": sum(
            1 for o in orders if o.spec.urgent and o.completed_units >= o.spec.quantity),
        "material_starvation_station_seconds": round(
            metrics_all.get("material_starvation_station_seconds", 0.0), 1),
        "traffic_wait_s": round(metrics_all.get("traffic_wait_s", 0.0), 1),
        "vehicle_utilization": round(metrics_all.get("vehicle_utilization", 0.0), 4),
        "vehicle_utilization_over_makespan": round(
            metrics_all.get("vehicle_utilization_over_makespan", 0.0), 4),
        "charge_queue_wait_s": round(metrics_all.get("charge_queue_wait_s", 0.0), 1),
    }
    return {
        "status": "success",
        "run_id": str(uuid.uuid4()),
        "data_source": "simulation",
        "scenario": {
            "seed": int(seed),
            "layout": "V32",
            "amr_count": int(amr_count),
            "units_scale": 2,
            "order_count": len(orders),
            "urgent_order_count": sum(1 for o in orders if o.spec.urgent),
            "demand_factor": float(demand_factor),
            "policy": policy,
            "policy_label": RULE_LABELS.get(policy, policy),
        },
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "metrics": metrics,
        "decisions": [],
        "decision_summary": {
            "policy": policy,
            "policy_label": RULE_LABELS.get(policy, policy),
            "note": "V32 使用 7 条派单规则作为动作空间，PPO 每 5 秒选择一次规则。",
        },
    }


if __name__ == "__main__":
    print(capabilities())
