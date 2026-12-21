"""V24 上的 RL 基线：DQN / DDQN / AC / 基础 PPO（同一状态与奖励）。"""
from __future__ import annotations

import json
import random
import sys
from collections import deque
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from torch.distributions import Categorical

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.supply_attention_rules import build_observation
from src.supply_config import SupplyConfig
from src.supply_scenario_v32 import build_v32
from src.supply_simulator import SupplySimulator
from src.supply_ppo import ManualAdam

ACTIONS = ("npr", "mtt", "lit", "mup", "mpp", "earliest_need", "feed_starved")
N = len(ACTIONS)
HORIZON = 8000.0


def make_config(seed, faults=False, fast=False):
    cfg, _ = build_v32(seed, horizon_s=HORIZON, amr_count=20, units_scale=2,
                       dispatch_policy="nearest_vehicle")
    cfg["start_min_wip"] = 1
    cfg["count_after_start_only"] = True
    cfg["fast_dispatch_estimate"] = bool(fast)
    if not faults:
        cfg["faults"]["enabled"] = False
        cfg["machine_faults"]["enabled"] = False
    return cfg


def state_vec(sim):
    tokens, mask, amr, amr_mask, glob = build_observation(sim)
    parts = [glob]
    if mask.any():
        parts.append(tokens[mask].mean(0))
    else:
        parts.append(torch.zeros(tokens.shape[1]))
    if amr_mask.any():
        parts.append(amr[amr_mask].mean(0))
    else:
        parts.append(torch.zeros(amr.shape[1]))
    return torch.cat(parts).numpy().astype(np.float32)


def reward_of(sim, prev_completed, start):
    completed = sum(o.completed_units for o in sim.orders.values())
    delta = completed - prev_completed
    dt = sim.time_s - start
    starving = sum(1 for s in sim.stations.values() if s.state == "waiting_material")
    has_open = any(r.outstanding > 0 for r in sim.requests.values())
    idle = (sum(1 for v in sim.vehicles.values() if v.state == "idle" and v.task_id is None)
            if has_open else 0)
    r = -delta * (sim.time_s / 100.0) - dt / 100.0
    r -= 0.5 * starving * dt / 60.0
    r -= 0.3 * idle * dt / 60.0
    return r, completed


def episode_rollout(policy_fn, seed, fast=True):
    sim = SupplySimulator(SupplyConfig.from_dict(make_config(seed, fast=fast)))
    states, actions, logps, values, rewards = [], [], [], [], []
    prev = 0
    while not sim.done:
        s = state_vec(sim)
        a, logp, v = policy_fn(s)
        states.append(s)
        actions.append(a)
        logps.append(logp)
        values.append(v)
        sim.dynamic_policy = ACTIONS[a]
        start = sim.time_s
        sim.run(min(sim.time_s + 5.0, sim.config.horizon_s))
        r, prev = reward_of(sim, prev, start)
        rewards.append(r)
    total = sum(o.spec.quantity for o in sim.orders.values())
    missing = total - prev
    final = -((sim.metrics().get("makespan_censored_s") or HORIZON) / 50.0)
    if missing:
        final -= 20.0 * missing / max(1, total)
    rewards[-1] += final
    return states, actions, logps, values, rewards, sim


class QNet(nn.Module):
    def __init__(self, dim):
        super().__init__()
        self.net = nn.Sequential(nn.Linear(dim, 64), nn.ReLU(),
                                 nn.Linear(64, 64), nn.ReLU(), nn.Linear(64, N))

    def forward(self, x):
        return self.net(x)


class PolicyNet(nn.Module):
    def __init__(self, dim):
        super().__init__()
        self.body = nn.Sequential(nn.Linear(dim, 64), nn.ReLU(),
                                  nn.Linear(64, 64), nn.ReLU())
        self.pi = nn.Linear(64, N)
        self.v = nn.Linear(64, 1)

    def forward(self, x):
        h = self.body(x)
        return self.pi(h), self.v(h).squeeze(-1)


def train_dqn(ddqn, episodes=20, seed=0):
    rng = random.Random(seed)
    dim = None
    q, target = None, None
    replay = deque(maxlen=20000)
    opt = None
    for ep in range(episodes):
        def pol(s):
            nonlocal dim, q, target, opt
            if q is None:
                dim = s.shape[0]
                q = QNet(dim)
                target = QNet(dim)
                target.load_state_dict(q.state_dict())
                opt = ManualAdam(q.parameters(), lr=5e-4)
            if rng.random() < max(0.02, 0.3 * (0.9 ** ep)):
                return rng.randrange(N), 0.0, 0.0
            with torch.no_grad():
                return int(torch.argmax(q(torch.tensor(s)))), 0.0, 0.0
        states, actions, _, _, rewards, _ = episode_rollout(pol, 7400 + ep % 4)
        for i in range(len(states) - 1):
            replay.append((states[i], actions[i], rewards[i], states[i + 1]))
        if len(replay) < 64:
            continue
        batch = rng.sample(replay, 64)
        s = torch.tensor(np.stack([b[0] for b in batch]))
        a = torch.tensor([b[1] for b in batch])
        r = torch.tensor([b[2] for b in batch], dtype=torch.float32)
        s2 = torch.tensor(np.stack([b[3] for b in batch]))
        with torch.no_grad():
            if ddqn:
                nxt = torch.argmax(q(s2), dim=1)
                q2 = target(s2).gather(1, nxt.unsqueeze(1)).squeeze(1)
            else:
                q2 = target(s2).max(dim=1).values
            y = r + 0.99 * q2
        loss = nn.functional.mse_loss(q(s).gather(1, a.unsqueeze(1)).squeeze(1), y)
        opt.zero_grad()
        loss.backward()
        opt.step()
        if ep % 5 == 0:
            target.load_state_dict(q.state_dict())
    return q


def train_policy(kind, episodes=20, seed=0):
    model = None
    opt = None
    for ep in range(episodes):
        def pol(s):
            nonlocal model, opt
            if model is None:
                model = PolicyNet(s.shape[0])
                opt = ManualAdam(model.parameters(), lr=1e-3)
            logits, v = model(torch.tensor(s))
            dist = Categorical(logits=logits)
            a = dist.sample()
            return int(a), dist.log_prob(a), v
        states, actions, logps, values, rewards, _ = episode_rollout(pol, 7400 + ep % 4)
        if kind == "ac":
            ret = 0.0
            returns = []
            for r in reversed(rewards):
                ret = r + 0.99 * ret
                returns.append(ret)
            returns.reverse()
            returns = torch.tensor(returns, dtype=torch.float32)
            returns = (returns - returns.mean()) / (returns.std() + 1e-6)
            adv = returns - torch.stack([torch.as_tensor(v) for v in values]).detach()
            loss = -(torch.stack(logps) * adv).mean()
            opt.zero_grad()
            loss.backward()
            opt.step()
        else:
            values_t = [float(v) for v in values] + [0.0]
            adv, running = [], 0.0
            for i in reversed(range(len(rewards))):
                delta = rewards[i] + 0.99 * values_t[i + 1] - values_t[i]
                running = delta + 0.99 * 0.95 * running
                adv.append(running)
            adv.reverse()
            adv_t = torch.tensor(adv, dtype=torch.float32)
            adv_t = (adv_t - adv_t.mean()) / (adv_t.std() + 1e-6)
            ret = torch.tensor([a + v for a, v in zip(adv, values_t[:-1])], dtype=torch.float32)
            old = torch.stack(logps).detach()
            acts = torch.tensor(actions)
            for _ in range(4):
                logits, v = model(torch.tensor(np.stack(states)))
                dist = Categorical(logits=logits)
                ratio = torch.exp(dist.log_prob(acts) - old)
                clipped = torch.clamp(ratio, 0.8, 1.2)
                loss = -torch.min(ratio * adv_t, clipped * adv_t).mean()
                loss += 0.5 * nn.functional.mse_loss(v, ret)
                opt.zero_grad()
                loss.backward()
                opt.step()
    return model


def evaluate(fn, seed=101):
    sim = SupplySimulator(SupplyConfig.from_dict(make_config(seed, faults=True, fast=False)))
    while not sim.done:
        s = state_vec(sim)
        a = fn(s)
        sim.dynamic_policy = ACTIONS[int(a)]
        sim.run(min(sim.time_s + 5.0, HORIZON))
    m = sim.metrics()
    return {"seed": seed, "done": m["completed_units"],
            "post": round(m["material_starvation_station_seconds"], 1),
            "mk": round(m.get("makespan_censored_s") or 0, 1)}


def main():
    out = {}
    q = train_dqn(False, 20, 0)
    out["dqn"] = evaluate(lambda s: int(torch.argmax(q(torch.tensor(s)))))
    print("DQN", out["dqn"], flush=True)
    q2 = train_dqn(True, 20, 1)
    out["ddqn"] = evaluate(lambda s: int(torch.argmax(q2(torch.tensor(s)))))
    print("DDQN", out["ddqn"], flush=True)
    ac = train_policy("ac", 20, 2)
    out["ac"] = evaluate(lambda s: int(torch.argmax(ac(torch.tensor(s))[0])))
    print("AC", out["ac"], flush=True)
    ppo = train_policy("ppo", 20, 3)
    out["ppo"] = evaluate(lambda s: int(torch.argmax(ppo(torch.tensor(s))[0])))
    print("PPO", out["ppo"], flush=True)
    (ROOT / "outputs/supply_v32_rl_baselines.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
