"""V07：把派单规则选择做成一个强化学习环境。

为什么是"选规则"而不是"选任务"：审计方案第 6 步要求先适配现有集中式规则 PPO 作基线，
再考虑多智能体。这里把 5 条非学习基线作为动作空间，每 5 秒决策一次（与论文设置一致），
状态是车间级特征。这样得到的"学习型规则选择器"可以直接和 5 条固定规则做同 seed 对比。

torch 只在训练/推理时导入；环境本身只依赖标准库，便于无 torch 环境跑接口测试。
"""
from __future__ import annotations

import math

from .supply_config import SupplyConfig
from .supply_dispatch import POLICIES
from .supply_simulator import SupplySimulator

RULES: tuple[str, ...] = POLICIES
FEATURE_NAMES = (
    "progress",              # 0-1 时域进度
    "open_requests",         # 未完成需求数 /10
    "backlog_qty",           # 未分配件数 /50
    "min_coverage",          # 最小覆盖时间 /300s，负值表示已缺料
    "mean_coverage",         # 平均覆盖时间 /300s
    "starved_stations",      # 正在缺料的工位数 /6
    "idle_vehicles",         # 空闲车 /3
    "busy_vehicles",         # 非空闲非故障车 /3
    "faulted_vehicles",      # 故障车 /3
    "mean_soc",              # 平均电量 /100
    "min_soc",               # 最低电量 /100
    "completion_ratio",      # 已完成件数/已释放件数
    "released_orders",       # 已释放订单 /60
    "starvation_rate",       # 累计缺料秒/运行秒 /6
)


class SupplyRuleEnv:
    """固定决策间隔的规则选择环境。"""

    def __init__(self, config: SupplyConfig, *, decision_interval_s: float = 5.0,
                 reward_weights: dict | None = None):
        self.config = (SupplyConfig.from_dict(config) if isinstance(config, dict)
                       else SupplyConfig.from_dict(config.to_dict()))
        self.interval = float(decision_interval_s)
        self.weights = {
            "completed": 2.0,
            "starvation": 0.05,
            "tardy": 1.0,
            "distance": 0.001,
            "energy": 0.005,
            "open_end": 0.02,
            **(reward_weights or {}),
        }
        self.sim: SupplySimulator | None = None
        self._prev = None
        self.reset()

    # ------------------------------------------------------------------ #
    def reset(self) -> list[float]:
        self.sim = SupplySimulator(SupplyConfig.from_dict(self.config.to_dict()))
        self.sim.dynamic_policy = RULES[-1]
        self._prev = self._metrics()
        return self.observe()

    def _metrics(self) -> dict:
        m = self.sim.metrics()
        return {
            "completed_units": m["completed_units"],
            "starvation": m["material_starvation_station_seconds"],
            "tardy": m["tardy_order_count"],
            "distance": m["vehicle_total_distance_m"],
            "energy": m["energy_consumed_wh"] or 0.0,
            "open_qty": m["open_request_quantity"],
        }

    # ------------------------------------------------------------------ #
    def observe(self) -> list[float]:
        s = self.sim
        now = s.time_s
        horizon = s.config.horizon_s
        open_requests = [r for r in s.requests.values() if r.outstanding > 0]
        coverages = [r.need_by_s - now for r in open_requests] or [300.0]
        vehicles = list(s.vehicles.values())
        idle = sum(1 for v in vehicles if v.state == "idle" and v.task_id is None)
        faulted = sum(1 for v in vehicles if v.state == "faulted")
        soc = [s._soc_pct(v) for v in vehicles] if s.battery is not None else [100.0] * len(vehicles)
        released = [o for o in s.orders.values() if o.released]
        released_units = sum(o.spec.quantity for o in released) or 1
        completed_units = sum(o.completed_units for o in released)
        starved = sum(1 for st in s.stations.values() if st.state == "waiting_material")
        return [
            now / horizon,
            len(open_requests) / 10.0,
            sum(r.unallocated for r in open_requests) / 50.0,
            max(-2.0, min(2.0, min(coverages) / 300.0)),
            max(-2.0, min(2.0, sum(coverages) / len(coverages) / 300.0)),
            starved / max(1, len(s.stations)),
            idle / max(1, len(vehicles)),
            (len(vehicles) - idle - faulted) / max(1, len(vehicles)),
            faulted / max(1, len(vehicles)),
            sum(soc) / len(soc) / 100.0,
            min(soc) / 100.0,
            completed_units / released_units,
            len(released) / 60.0,
            (s.plant_any_starvation_s / max(now, 1e-9)) / max(1, len(s.stations)),
        ]

    # ------------------------------------------------------------------ #
    def step(self, action: int):
        if self.sim is None:
            raise RuntimeError("环境未重置")
        rule = RULES[int(action) % len(RULES)]
        self.sim.dynamic_policy = rule
        target = min(self.sim.time_s + self.interval, self.config.horizon_s)
        self.sim.run(target)
        cur = self._metrics()
        delta = {key: cur[key] - self._prev[key] for key in cur}
        self._prev = cur
        w = self.weights
        reward = (w["completed"] * delta["completed_units"]
                  - w["starvation"] * delta["starvation"]
                  - w["tardy"] * delta["tardy"]
                  - w["distance"] * delta["distance"]
                  - w["energy"] * delta["energy"])
        done = self.sim.done
        if done:
            reward -= w["open_end"] * cur["open_qty"]
        return self.observe(), float(reward), bool(done), {"policy": rule, **cur}

    @property
    def state_dim(self) -> int:
        return len(FEATURE_NAMES)

    @property
    def action_dim(self) -> int:
        return len(RULES)


def evaluate_rule(config: SupplyConfig, action: int, *, decision_interval_s: float = 5.0) -> dict:
    """用固定动作跑完整回合，返回官方指标（不是奖励）。"""
    env = SupplyRuleEnv(config, decision_interval_s=decision_interval_s)
    done = False
    while not done:
        _, _, done, info = env.step(action)
    return env.sim.metrics()


def random_policy_returns(config: SupplyConfig, episodes: int = 5, seed: int = 0) -> list[float]:
    import random

    rng = random.Random(seed)
    out = []
    for _ in range(episodes):
        env = SupplyRuleEnv(config)
        done, total = False, 0.0
        while not done:
            _, r, done, _ = env.step(rng.randrange(env.action_dim))
            total += r
        out.append(total)
    return out
