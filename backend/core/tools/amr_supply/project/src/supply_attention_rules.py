"""V35：注意力规则选择器 + 离散 PPO。

每个决策点：用多头注意力对"当前候选（需求×空闲车）"做编码，
结合全局状态，从 6 条派单规则里选 1 条执行；奖励按决策区间增量计算。
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

import torch
from torch import nn
from torch.distributions import Categorical

from .supply_config import SupplyConfig
from .supply_ppo import ManualAdam
from .supply_scenario_v16 import build_v16
from .supply_simulator import SupplySimulator

RULES = ("npr", "mtt", "lit", "mup", "mpp", "nearest_vehicle",
         "starvation_first", "earliest_need", "min_coverage", "global_lexicographic",
         "least_slack", "feed_starved")
FEATURE_DIM = 11
AMR_FEATURE_DIM = 8
GLOBAL_DIM = 23
MAX_CANDIDATES = 16
MAX_AMRS = 12
ZONE_MODE = "legacy"


def progress_snapshot(sim: SupplySimulator) -> float:
    """工艺进度：已完成工单 + 在制工单的完成比例，归一到 [0,1]。"""
    total = sum(o.spec.quantity for o in sim.orders.values())
    completed = sum(o.completed_units for o in sim.orders.values())
    active = 0.0
    for station in sim.stations.values():
        if station.state != "processing" or station.current_order_id is None:
            continue
        order = sim.orders.get(station.current_order_id)
        if order is None:
            continue
        duration = station.spec.processing_times_s.get(order.spec.product_id, 0.0)
        if duration <= 0:
            continue
        remaining = max(0.0, (station.finishes_at_s or sim.time_s) - sim.time_s)
        active += min(1.0, max(0.0, 1.0 - remaining / duration))
    return min(1.0, max(0.0, (completed + active) / max(1, total)))


def build_observation(sim: SupplySimulator):
    now = sim.time_s
    opens = [r for r in sim.requests.values() if r.outstanding > 0]
    idle = [v for v in sim.vehicles.values() if v.state == "idle" and v.task_id is None]
    def _zone(pos):
        if ZONE_MODE == "module":
            xb = 0 if pos[0] < 22 else (1 if pos[0] < 40 else (2 if pos[0] < 58 else 3))
            yb = 0 if pos[1] < 16 else 1
            return xb * 2 + yb
        xb = 0 if pos[0] < 22 else (1 if pos[0] < 48 else (2 if pos[0] < 74 else 3))
        yb = 0 if pos[1] < 14 else (1 if pos[1] < 28 else 2)
        return xb * 3 + yb
    zone_counts = {}
    for v in sim.vehicles.values():
        z = _zone(v.position)
        zone_counts[z] = zone_counts.get(z, 0) + 1
    tokens, mask = [], []
    for request in opens[:4]:
        for vehicle_id, vehicle in list(sim.vehicles.items())[:4]:
            if vehicle.state != "idle" or vehicle.task_id is not None:
                continue
            station = sim.stations[request.station_id]
            try:
                distance = sim.layout.distance_m(vehicle.position, station.spec.position)
            except Exception:
                distance = (abs(vehicle.position[0] - station.spec.position[0])
                            + abs(vehicle.position[1] - station.spec.position[1])) * sim.config.grid.cell_size_m
            tokens.append([
                request.need_by_s / 300.0,
                (request.stockout_at_s or request.need_by_s) / 300.0,
                (now + distance / max(0.1, sim.vehicle_specs[vehicle_id].speed_m_s)) / 300.0,
                distance / 30.0,
                min(1.0, max(0.0, request.priority / 10.0)),
                1.0 if request.urgent else 0.0,
                request.unallocated / 10.0,
                1.0 if request.material_id.startswith("wip_") else 0.0,
                (now - request.created_at_s) / 120.0,
                1.0 if sim.stations[request.station_id].state == "waiting_material" else 0.0,
                min(3.0, distance / max(1.0,
                    (abs(vehicle.position[0] - station.spec.position[0])
                     + abs(vehicle.position[1] - station.spec.position[1]))
                    * sim.config.grid.cell_size_m)),
            ])
            mask.append(True)
            if len(tokens) >= MAX_CANDIDATES:
                break
        if len(tokens) >= MAX_CANDIDATES:
            break
    while len(tokens) < MAX_CANDIDATES:
        tokens.append([0.0] * FEATURE_DIM)
        mask.append(False)
    urgent_open = sum(1 for r in opens if r.urgent)
    amr_tokens, amr_mask = [], []
    for vehicle_id, vehicle in list(sim.vehicles.items())[:MAX_AMRS]:
        station = sim.stations[opens[0].station_id] if opens else None
        if station is not None:
            try:
                distance = sim.layout.distance_m(vehicle.position, station.spec.position)
            except Exception:
                distance = ((abs(vehicle.position[0] - station.spec.position[0])
                             + abs(vehicle.position[1] - station.spec.position[1]))
                            * sim.config.grid.cell_size_m)
        else:
            distance = 0.0
        battery = (vehicle.energy_wh / sim.battery.capacity_wh) if sim.battery else 1.0
        utilization = vehicle.busy_time_s / max(1e-6, vehicle.busy_time_s + vehicle.idle_time_s)
        amr_tokens.append([
            min(1.0, max(0.0, battery)),
            sim.vehicle_task_counts.get(vehicle_id, 0) / 10.0,
            vehicle.idle_time_s / 600.0,
            utilization,
            distance / 40.0,
            1.0 if vehicle.state == "idle" and vehicle.task_id is None else 0.0,
            zone_counts.get(_zone(vehicle.position), 0) / 5.0,
            1.0 if battery < 0.3 else 0.0,
        ])
        amr_mask.append(True)
    while len(amr_tokens) < MAX_AMRS:
        amr_tokens.append([0.0] * AMR_FEATURE_DIM)
        amr_mask.append(False)
    globals_ = [
        now / max(1.0, sim.config.horizon_s),
        len(opens) / 10.0,
        len(idle) / max(1, len(sim.vehicles)),
        sim.plant_any_starvation_s / max(1.0, sim.time_s),
        sum(o.completed_units for o in sim.orders.values()) / 100.0,
        urgent_open / 5.0,
        sum(1 for v in sim.vehicles.values() if v.state != "idle") / max(1, len(sim.vehicles)),
        sum(1 for v in sim.vehicles.values() if v.state == "charging") / max(1, len(sim.vehicles)),
        sum(1 for v in sim.vehicles.values()
            if v.state in ("waiting_traffic", "queued", "waiting")) / max(1, len(sim.vehicles)),
        sum((v.energy_wh / sim.battery.capacity_wh) if sim.battery else 1.0
            for v in sim.vehicles.values()) / max(1, len(sim.vehicles)),
        sum(sim.vehicle_task_counts.get(vid, 0) for vid in sim.vehicles) / max(1, len(sim.vehicles)),
        sum(sum(st.inventory.get(f"wip_{k}", 0) for st in sim.stations.values())
            for k in range(1, 6)) / max(1.0, 5.0 * len(sim.stations)),
        sum(r.unallocated for r in opens) / 50.0,
        urgent_open / 5.0,
        (sum((sim.vehicle_task_counts.get(vid, 0) - sum(sim.vehicle_task_counts.values())
              / max(1, len(sim.vehicles))) ** 2 for vid in sim.vehicles)
         / max(1, len(sim.vehicles))) ** 0.5 / 5.0,
        max([sim.vehicle_task_counts.get(vid, 0) for vid in sim.vehicles] or [0]) / 10.0,
        (len(opens) / max(1, len(idle))) / 5.0,
        sum(1 for c in zone_counts.values() if c >= 3) / max(1, len(zone_counts)),
        sum(1 for st in sim.stations.values() if st.state == "waiting_material") / 48.0,
        sum(1 for st in sim.stations.values() if st.state == "output_full") / 48.0,
        sum(1 for st in sim.stations.values() if st.state == "processing") / 48.0,
        sum(1 for v in sim.vehicles.values()
            if sim.battery and sim._soc_pct(v) < 30.0) / max(1, len(sim.vehicles)),
        (sum(max(0.0, now - r.created_at_s) for r in opens)
         / max(1, len(opens))) / 600.0,
    ]
    return (torch.tensor(tokens, dtype=torch.float32),
            torch.tensor(mask, dtype=torch.bool),
            torch.tensor(amr_tokens, dtype=torch.float32),
            torch.tensor(amr_mask, dtype=torch.bool),
            torch.tensor(globals_, dtype=torch.float32))


class RuleSelector(nn.Module):
    def __init__(self, hidden: int = 32, heads: int = 4):
        super().__init__()
        self.embed = nn.Linear(FEATURE_DIM, hidden)
        self.attn = nn.MultiheadAttention(hidden, heads, batch_first=True)
        self.query = nn.Parameter(torch.randn(1, 1, hidden) * 0.1)
        self.amr_embed = nn.Linear(AMR_FEATURE_DIM, hidden)
        self.amr_attn = nn.MultiheadAttention(hidden, heads, batch_first=True)
        self.amr_query = nn.Parameter(torch.randn(1, 1, hidden) * 0.1)
        self.actor_trunk = nn.Sequential(nn.Linear(2 * hidden + GLOBAL_DIM, hidden), nn.Tanh())
        self.critic_trunk = nn.Sequential(nn.Linear(2 * hidden + GLOBAL_DIM, hidden), nn.Tanh())
        self.policy = nn.Linear(hidden, len(RULES))
        self.value = nn.Linear(hidden, 1)

    def forward(self, tokens, mask, amr_tokens=None, amr_mask=None, globals_=None):
        embedded = self.embed(tokens).unsqueeze(0)
        query = self.query.expand(1, -1, -1)
        context, _ = self.attn(query, embedded, embedded, need_weights=False)
        context = context.squeeze(0).squeeze(0)
        if amr_tokens is None:
            amr_context = torch.zeros_like(context)
        else:
            embedded_amr = self.amr_embed(amr_tokens).unsqueeze(0)
            amr_query = self.amr_query.expand(1, -1, -1)
            amr_context, _ = self.amr_attn(amr_query, embedded_amr, embedded_amr,
                                           need_weights=False)
            amr_context = amr_context.squeeze(0).squeeze(0)
        actor = self.actor_trunk(torch.cat([context, amr_context, globals_], dim=-1))
        critic_input = torch.cat([context, amr_context, globals_], dim=-1)
        critic = self.critic_trunk(critic_input)
        return self.policy(actor), self.value(critic)


@dataclass
class Transition:
    tokens: torch.Tensor
    mask: torch.Tensor
    amr_tokens: torch.Tensor
    amr_mask: torch.Tensor
    globals_: torch.Tensor
    action: int
    logp: float
    reward: float
    value: float


def train_rule_selector(episodes: int = 20, interval: float = 30.0,
                        horizon: float = 2400.0, seed: int = 0, lr: float = 1e-3,
                        builder=None):
    torch.manual_seed(seed)
    model = RuleSelector()
    optimizer = ManualAdam(model.parameters(), lr=lr)
    history = []
    for episode in range(episodes):
        build = builder or build_v16
        config, _ = build(101, horizon_s=horizon, urgent_jobs=5,
                          amr_count=6, dispatch_policy="nearest_vehicle")
        for vehicle in config["vehicles"]:
            vehicle["capacity_bins"] = 6
        config["path_planner"] = "astar"
        sim = SupplySimulator(SupplyConfig.from_dict(config))
        transitions: list[Transition] = []
        while not sim.done:
            before_progress = progress_snapshot(sim)
            tokens, mask, amr_tokens, amr_mask, globals_ = build_observation(sim)
            logits, value = model(tokens, mask, amr_tokens, amr_mask, globals_)
            distribution = Categorical(logits=logits)
            action = distribution.sample()
            logp = distribution.log_prob(action)
            sim.dynamic_policy = RULES[int(action)]
            start_time = sim.time_s
            sim.run(min(sim.time_s + interval, horizon))
            after_progress = progress_snapshot(sim)
            phi_before = before_progress - 1.0
            phi_after = 0.0 if sim.done else after_progress - 1.0
            elapsed = max(1e-6, sim.time_s - start_time)
            reward = -elapsed / 600.0 + (phi_after - phi_before)
            if sim.done:
                total = sum(o.spec.quantity for o in sim.orders.values())
                missing = total - sum(o.completed_units for o in sim.orders.values())
                if missing > 0:
                    reward -= 10.0 + 10.0 * missing / max(1, total)
            transitions.append(Transition(tokens, mask, amr_tokens, amr_mask, globals_,
                                          int(action), float(logp), reward, float(value)))
        # PPO update
        rewards = [t.reward for t in transitions]
        values = [t.value for t in transitions] + [0.0]
        advantages, running = [], 0.0
        for index in reversed(range(len(transitions))):
            delta = rewards[index] + 0.99 * values[index + 1] - values[index]
            running = delta + 0.99 * 0.95 * running
            advantages.append(running)
        advantages.reverse()
        returns = [adv + val for adv, val in zip(advantages, values[:-1])]
        adv_tensor = torch.tensor(advantages)
        adv_tensor = (adv_tensor - adv_tensor.mean()) / (adv_tensor.std() + 1e-6)
        for _ in range(4):
            order = list(range(len(transitions)))
            random.shuffle(order)
            for start in range(0, len(order), 32):
                batch = order[start:start + 32]
                logits_list, values_list, entropy_list = [], [], []
                for index in batch:
                    transition = transitions[index]
                    logits, value = model(transition.tokens, transition.mask,
                                          transition.amr_tokens, transition.amr_mask,
                                          transition.globals_)
                    distribution = Categorical(logits=logits)
                    logits_list.append(distribution.log_prob(torch.tensor(transition.action)))
                    values_list.append(value.squeeze())
                    entropy_list.append(distribution.entropy())
                logp_tensor = torch.stack(logits_list)
                old_logp = torch.tensor([transitions[i].logp for i in batch])
                ratio = torch.exp(logp_tensor - old_logp)
                advantage = adv_tensor[batch]
                policy_loss = -torch.min(ratio * advantage,
                                         torch.clamp(ratio, 0.8, 1.2) * advantage).mean()
                value_loss = ((torch.stack(values_list) - torch.tensor([returns[i] for i in batch])) ** 2).mean()
                entropy = torch.stack(entropy_list).mean()
                loss = policy_loss + 0.5 * value_loss - 0.05 * entropy
                optimizer.zero_grad()
                loss.backward()
                nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
        metrics = sim.metrics()
        history.append((episode, sum(rewards), metrics["completed_units"],
                        metrics["material_starvation_station_seconds"]))
        print(f"episode={episode:02d} reward={sum(rewards):8.1f} "
              f"done={metrics['completed_units']} "
              f"starv={metrics['material_starvation_station_seconds']:.0f}", flush=True)
    return model, history


def evaluate_rule_selector(model: RuleSelector | None, seeds=(101, 202, 303),
                           horizon: float = 2400.0, builder=None):
    rows = []
    for seed in seeds:
        for name in ("nearest_vehicle", "fifo", "attention_rules"):
            build = builder or build_v16
            config, _ = build(seed, horizon_s=horizon, urgent_jobs=5,
                              amr_count=6, dispatch_policy="nearest_vehicle")
            for vehicle in config["vehicles"]:
                vehicle["capacity_bins"] = 6
            config["path_planner"] = "astar"
            sim = SupplySimulator(SupplyConfig.from_dict(config))
            if name == "attention_rules":
                if model is None:
                    continue
                def chooser():
                    tokens, mask, amr_tokens, amr_mask, globals_ = build_observation(sim)
                    logits, _ = model(tokens, mask, amr_tokens, amr_mask, globals_)
                    return RULES[int(torch.argmax(logits))]
                sim.policy_chooser = chooser
            else:
                sim.dynamic_policy = name
            metrics = sim.run()
            rows.append({"seed": seed, "policy": name,
                         "makespan": metrics.get("makespan_censored_s") or 0.0,
                         "starvation": metrics["material_starvation_station_seconds"],
                         "completed": metrics["completed_units"]})
    return rows


if __name__ == "__main__":
    import statistics
    model, _ = train_rule_selector(episodes=15, seed=0)
    rows = evaluate_rule_selector(model)
    for name in ("nearest_vehicle", "fifo", "attention_rules"):
        subset = [r for r in rows if r["policy"] == name]
        if not subset:
            continue
        print(name,
              "makespan", round(statistics.mean(r["makespan"] for r in subset), 1),
              "starv", round(statistics.mean(r["starvation"] for r in subset), 1),
              "done", round(statistics.mean(r["completed"] for r in subset), 1))












