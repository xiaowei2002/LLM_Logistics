"""统一派单评分规则。

V05 把"选哪条需求、配哪台车"的评分从仿真器里抽出来，供两个入口共用：

1. 闭环仿真 `SupplySimulator`——评分直接决定运输任务分配；
2. 固定任务回放 `SupplyReplay`——同一批任务、同一套评分，只比较匹配质量和计算耗时。

两条路径共用同一函数，避免"论文里写一套、代码里跑另一套"。
"""
from __future__ import annotations

from dataclasses import dataclass
import zlib

# 五条非学习基线；顺序即论文中的表格顺序。
POLICIES: tuple[str, ...] = (
    "fifo",
    "nearest_vehicle",
    "earliest_need",
    "min_coverage",
    "global_lexicographic",
    "starvation_first",
    "random_vehicle",
    "shortest_task",
    "npr",
    "mtt",
    "lit",
    "mup",
    "mpp",
    "least_slack",
    "wip_first",
    "urgent_first",
    "feed_starved",
)

POLICY_LABELS: dict[str, str] = {
    "fifo": "FIFO+ETA（先到先派，同需求内取最快到料的车）",
    "nearest_vehicle": "最近车优先（先比空驶距离，再比到料时间）",
    "earliest_need": "最早需求时点+ETA（先比名义需要时刻）",
    "min_coverage": "最小物料覆盖时间优先（先比线边实物耗尽时刻）",
    "global_lexicographic": "全局加权迟到匹配（先比优先级加权的预计迟到量）",
    "starvation_first": "防缺料优先（先比线边预计耗尽时刻，再比需要时刻）",
    "random_vehicle": "随机派车（弱基线，确定性哈希）",
    "shortest_task": "最短任务优先（弱基线，先比预计完成时刻）",
}

POLICY_SHORT: dict[str, str] = {
    "fifo": "FIFO",
    "nearest_vehicle": "NEAREST",
    "earliest_need": "EDD",
    "min_coverage": "COVERAGE",
    "global_lexicographic": "GLOBAL",
    "starvation_first": "NO_STARVE",
}

# GLOBAL规则里急单和优先级的提前量（秒），把“更急”换算成等效的更早需要时刻。
URGENT_LEAD_S = 60.0
PRIORITY_LEAD_S = 2.0


@dataclass(frozen=True)
class CandidateFacts:
    """一次"需求×空闲车"候选的全部评分依据，不含任何仿真内部状态。"""

    request_id: int
    created_at_s: float
    need_by_s: float
    stockout_at_s: float
    vehicle_id: str
    distance_m: float
    completion_s: float
    priority: int = 0
    urgent: bool = False
    # V39：论文口径的 AMR 选择规则所需车辆统计
    vehicle_task_count: int = 0
    vehicle_idle_s: float = 0.0
    vehicle_utilization: float = 0.0
    vehicle_energy_pct: float = 100.0
    is_wip: bool = False
    station_waiting: bool = False


def urgency_weight(facts: CandidateFacts) -> float:
    """需求的迟到权重：急单远高于普通单，priority越大越重。"""
    return 1.0 + (10.0 if facts.urgent else 0.0) + 0.05 * max(0, facts.priority)


def score(policy: str, facts: CandidateFacts, now_s: float) -> tuple:
    """返回可比较的字典序键；越小越优先。"""
    age = max(0.0, now_s - facts.created_at_s)
    lateness = max(0.0, facts.completion_s - facts.need_by_s)
    coverage = facts.stockout_at_s - now_s
    if policy == "fifo":
        # 需求先到先服务；同一需求内比预计完成时刻、距离，最后用ID定序。
        return (facts.created_at_s, facts.request_id, facts.completion_s,
                facts.distance_m, facts.vehicle_id)
    if policy == "nearest_vehicle":
        return (facts.distance_m, facts.completion_s, facts.need_by_s,
                -age, facts.vehicle_id, facts.request_id)
    if policy == "earliest_need":
        return (facts.need_by_s, facts.completion_s, facts.distance_m,
                facts.request_id, facts.vehicle_id)
    if policy == "min_coverage":
        # 覆盖时间 = 线边实物预计耗尽时刻 - 现在；越接近0越优先。
        return (coverage, lateness, facts.completion_s, facts.request_id, facts.vehicle_id)
    if policy == "starvation_first":
        # V20：不停线优先——先比预计耗尽时刻（越小越先补），再比需要时刻/完成时刻
        effective_need = (facts.need_by_s
                          - URGENT_LEAD_S * (1 if facts.urgent else 0)
                          - PRIORITY_LEAD_S * max(0, facts.priority))
        return (coverage, effective_need, facts.completion_s, facts.distance_m,
                facts.vehicle_id, facts.request_id)
    if policy == "global_lexicographic":
        # V05修正：V04直接比“绝对迟到量”，会优先服务需要时刻最晚、因而最不可能
        # 迟到的需求。V05改为“带优先级提前量的最早需要时刻”，并保留优先级偏置：
        # 急单提前 urgent_lead 秒，priority 每点提前 priority_lead 秒，其余仍按EDD。
        effective_need = (facts.need_by_s
                          - URGENT_LEAD_S * (1 if facts.urgent else 0)
                          - PRIORITY_LEAD_S * max(0, facts.priority))
        return (effective_need, facts.completion_s, facts.distance_m,
                facts.vehicle_id, facts.request_id)
    if policy == "feed_starved":
        return (0 if facts.station_waiting else 1, facts.need_by_s,
                facts.completion_s, facts.vehicle_id, facts.request_id)
    if policy == "urgent_first":
        return (0 if facts.urgent else 1, facts.need_by_s, facts.distance_m,
                facts.vehicle_id, facts.request_id)
    if policy == "wip_first":
        return (0 if facts.is_wip else 1,
                facts.need_by_s, facts.completion_s, facts.vehicle_id, facts.request_id)
    if policy == "least_slack":
        slack = (facts.stockout_at_s - facts.completion_s)
        return (slack, -facts.priority, facts.vehicle_id, facts.request_id)
    if policy == "npr":
        return (facts.distance_m, facts.completion_s, facts.vehicle_id)
    if policy == "mtt":
        return (facts.vehicle_task_count, facts.distance_m, facts.vehicle_id)
    if policy == "lit":
        return (-facts.vehicle_idle_s, facts.distance_m, facts.vehicle_id)
    if policy == "mup":
        return (facts.vehicle_utilization, facts.distance_m, facts.vehicle_id)
    if policy == "mpp":
        return (-facts.vehicle_energy_pct, facts.distance_m, facts.vehicle_id)
    if policy == "random_vehicle":
        key = zlib.crc32(f"{facts.request_id}:{facts.vehicle_id}".encode("utf-8"))
        return (key, facts.completion_s, facts.request_id)
    if policy == "shortest_task":
        return (facts.completion_s, facts.request_id, facts.vehicle_id)
    raise ValueError(f"未知派单规则: {policy}")








