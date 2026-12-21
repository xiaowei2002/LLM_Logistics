"""V29 场景、7 条规则动作空间的注意力 PPO（真 PPO，训练关故障）。"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

import torch
from torch.distributions import Categorical

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import src.supply_attention_rules as _attn
from src.supply_attention_rules import RULES, RuleSelector, build_observation
_attn.ZONE_MODE = "module"
from src.supply_config import SupplyConfig
from src.supply_ppo import ManualAdam
from src.supply_scenario_v32 import build_v32
from src.supply_simulator import SupplySimulator

ACTIONS = ("npr", "mtt", "lit", "mup", "mpp", "earliest_need", "feed_starved")
INDICES = [RULES.index(name) for name in ACTIONS]
TRAIN_SEEDS = (7400, 7401, 7402, 7403)


def make_config(seed: int, faults: bool = False, fast: bool = False):
    cfg, _ = build_v32(seed, horizon_s=8000, amr_count=20,
                       amr_speed=1.2, dispatch_policy="nearest_vehicle")
    cfg["start_min_wip"] = 1
    cfg["count_after_start_only"] = True
    cfg["fast_dispatch_estimate"] = bool(fast)
    if not faults:
        cfg["faults"]["enabled"] = False
        cfg["machine_faults"]["enabled"] = False
    return cfg


def run_episode(model, seed: int):
    sim = SupplySimulator(SupplyConfig.from_dict(make_config(seed)))
    batch = {"tokens": [], "masks": [], "amrs": [], "amr_masks": [],
             "globals": [], "actions": [], "logps": [], "values": [], "rewards": []}
    last_completed = 0
    while not sim.done:
        tokens, mask, amr_tokens, amr_mask, globals_ = build_observation(sim)
        logits, value = model(tokens, mask, amr_tokens, amr_mask, globals_)
        dist = Categorical(logits=logits[INDICES])
        action = dist.sample()
        batch["tokens"].append(tokens)
        batch["masks"].append(mask)
        batch["amrs"].append(amr_tokens)
        batch["amr_masks"].append(amr_mask)
        batch["globals"].append(globals_)
        batch["actions"].append(int(action))
        batch["logps"].append(dist.log_prob(action))
        batch["values"].append(value.squeeze())
        sim.dynamic_policy = ACTIONS[int(action)]
        start = sim.time_s
        sim.run(min(sim.time_s + 5.0, sim.config.horizon_s))
        completed = sum(o.completed_units for o in sim.orders.values())
        delta = completed - last_completed
        dt = sim.time_s - start
        starving = sum(1 for s in sim.stations.values()
                       if s.state == "waiting_material")
        has_open = any(r.outstanding > 0 for r in sim.requests.values())
        idle_with_req = (sum(1 for v in sim.vehicles.values()
                            if v.state == "idle" and v.task_id is None)
                         if has_open else 0)
        batch["rewards"].append(
            -delta * (sim.time_s / 100.0) - dt / 100.0
            - 0.5 * starving * dt / 60.0
            - 0.3 * idle_with_req * dt / 60.0)
        last_completed = completed
    total = sum(o.spec.quantity for o in sim.orders.values())
    missing = total - last_completed
    final = -((sim.metrics().get("makespan_censored_s") or sim.config.horizon_s) / 50.0)
    if missing:
        final -= 20.0 * missing / max(1, total)
    if batch["rewards"]:
        batch["rewards"][-1] += final
    return sim, batch


def gae(values, rewards, gamma=0.99, lam=0.95):
    values = [float(v) for v in values] + [0.0]
    advantages, running = [], 0.0
    for i in reversed(range(len(rewards))):
        delta = rewards[i] + gamma * values[i + 1] - values[i]
        running = delta + gamma * lam * running
        advantages.append(running)
    advantages.reverse()
    returns = [a + v for a, v in zip(advantages, values[:-1])]
    return advantages, returns


def ppo_update(model, optimizer, batch):
    adv, ret = gae(batch["values"], batch["rewards"])
    adv_t = torch.tensor(adv, dtype=torch.float32)
    adv_t = (adv_t - adv_t.mean()) / (adv_t.std() + 1e-6)
    ret_t = torch.tensor(ret, dtype=torch.float32)
    actions = torch.tensor(batch["actions"])
    old_logp = torch.stack(batch["logps"]).detach()
    n = len(actions)
    for _ in range(5):
        order = list(range(n))
        random.shuffle(order)
        for start in range(0, n, 128):
            idx = order[start:start + 128]
            logits_list, values_list = [], []
            for i in idx:
                logits, value = model(batch["tokens"][i], batch["masks"][i],
                                      batch["amrs"][i], batch["amr_masks"][i],
                                      batch["globals"][i])
                logits_list.append(logits[INDICES])
                values_list.append(value.squeeze())
            logits_t = torch.stack(logits_list)
            dist = Categorical(logits=logits_t)
            new_logp = dist.log_prob(actions[idx])
            ratio = torch.exp(new_logp - old_logp[idx])
            clipped = torch.clamp(ratio, 0.8, 1.2)
            policy_loss = -torch.min(ratio * adv_t[idx], clipped * adv_t[idx]).mean()
            value_loss = 0.5 * (torch.stack(values_list) - ret_t[idx]).square().mean()
            entropy = dist.entropy().mean()
            loss = policy_loss + 0.5 * value_loss - 0.02 * entropy
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()


def evaluate(model, seed: int = 101):
    sim = SupplySimulator(SupplyConfig.from_dict(make_config(seed, faults=True, fast=False)))

    def chooser():
        tokens, mask, amr_tokens, amr_mask, globals_ = build_observation(sim)
        with torch.no_grad():
            logits, _ = model(tokens, mask, amr_tokens, amr_mask, globals_)
        return ACTIONS[int(torch.argmax(logits[INDICES]))]

    sim.policy_chooser = chooser
    metrics = sim.run()
    return {"seed": seed, "done": metrics["completed_units"],
            "post": round(metrics["material_starvation_station_seconds"], 1),
            "mk": round(metrics.get("makespan_censored_s") or 0, 1)}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--episodes", type=int, default=40)
    parser.add_argument("--eval-every", type=int, default=10)
    parser.add_argument("--resume", type=str, default="")
    parser.add_argument("--start-episode", type=int, default=0)
    parser.add_argument("--lr", type=float, default=1e-3)
    args = parser.parse_args(argv)
    torch.set_num_threads(1)
    torch.manual_seed(0)
    random.seed(0)
    model = RuleSelector(hidden=128, heads=8)
    optimizer = ManualAdam(model.parameters(), lr=args.lr)
    history = []
    if args.resume:
        model.load_state_dict(torch.load(args.resume, map_location="cpu"))
        print("resumed", args.resume, flush=True)
    for episode in range(args.start_episode, args.episodes):
        seed = TRAIN_SEEDS[episode % len(TRAIN_SEEDS)]
        sim, batch = run_episode(model, seed)
        ppo_update(model, optimizer, batch)
        entry = {"ep": episode, "done": sim.metrics()["completed_units"],
                 "mk": round(sim.metrics().get("makespan_censored_s") or 0, 1)}
        history.append(entry)
        print(json.dumps(entry, ensure_ascii=False), flush=True)
        (ROOT / "outputs/supply_v32_ppo_history.json").write_text(
            json.dumps(history, ensure_ascii=False, indent=1), encoding="utf-8")
        if (episode + 1) % args.eval_every == 0:
            rows = [evaluate(model, 101)]
            print("EVAL", json.dumps(rows, ensure_ascii=False), flush=True)
            with open(ROOT / "outputs/supply_v32_ppo_evals.json", "a", encoding="utf-8") as f:
                f.write(json.dumps({"ep": episode + 1, "rows": rows}, ensure_ascii=False) + "\n")
            torch.save(model.state_dict(), ROOT / f"outputs/supply_v32_ppo_ep{episode + 1}.pt")
    torch.save(model.state_dict(), ROOT / "outputs/supply_v32_ppo_final.pt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
