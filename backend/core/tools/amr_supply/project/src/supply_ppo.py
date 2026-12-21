"""V07：集中式规则选择 PPO。

网络很小（14 维状态、5 个动作），CPU 几分钟可训完；目的是给方案第 6 步一个
可运行的集中式基线，而不是宣称收敛的最优策略。
"""
from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from pathlib import Path

try:  # torch 只在训练/推理时用
    import torch
    from torch import nn
    from torch.distributions import Categorical
except Exception:  # pragma: no cover - 无 torch 环境走这里
    torch = None
    nn = None
    Categorical = None

from .supply_rl import FEATURE_NAMES, RULES, SupplyRuleEnv


class ManualAdam:
    """不依赖 torch.optim 的最小 Adam。

    本机 torch 在构造 torch.optim.Adam 时会连带导入 torch._dynamo → sympy，
    而 sympy 缺 mpmath 会直接报错；手写更新规则可以绕开这条依赖链。
    """

    def __init__(self, params, lr=3e-4, betas=(0.9, 0.999), eps=1e-8):
        self.params = list(params)
        self.lr, self.b1, self.b2, self.eps = lr, betas[0], betas[1], eps
        self.m = [torch.zeros_like(p) for p in self.params]
        self.v = [torch.zeros_like(p) for p in self.params]
        self.t = 0

    def zero_grad(self):
        for p in self.params:
            if p.grad is not None:
                p.grad.zero_()

    def clip_grad(self, max_norm):
        total = torch.sqrt(sum((p.grad ** 2).sum() for p in self.params if p.grad is not None))
        if float(total) > max_norm:
            scale = max_norm / (float(total) + 1e-12)
            for p in self.params:
                if p.grad is not None:
                    p.grad.mul_(scale)

    def step(self):
        self.t += 1
        for i, p in enumerate(self.params):
            if p.grad is None:
                continue
            g = p.grad
            self.m[i].mul_(self.b1).add_(g, alpha=1 - self.b1)
            self.v[i].mul_(self.b2).addcmul_(g, g, value=1 - self.b2)
            m_hat = self.m[i] / (1 - self.b1 ** self.t)
            v_hat = self.v[i] / (1 - self.b2 ** self.t)
            p.data.addcdiv_(m_hat, v_hat.sqrt().add_(self.eps), value=-self.lr)


def require_torch():
    if torch is None:
        raise RuntimeError("该功能需要 PyTorch：pip install torch")
    return torch


if nn is not None:
    class ActorCritic(nn.Module):
        def __init__(self, state_dim: int, action_dim: int, hidden: int = 64):
            super().__init__()
            self.body = nn.Sequential(
                nn.Linear(state_dim, hidden), nn.Tanh(),
                nn.Linear(hidden, hidden), nn.Tanh(),
            )
            self.actor = nn.Linear(hidden, action_dim)
            self.critic = nn.Linear(hidden, 1)

        def forward(self, x):
            h = self.body(x)
            return self.actor(h), self.critic(h).squeeze(-1)

        @torch.no_grad()
        def act(self, obs, deterministic: bool = False):
            logits, value = self(torch.as_tensor(obs, dtype=torch.float32).unsqueeze(0))
            dist = Categorical(logits=logits)
            action = torch.argmax(logits, dim=-1) if deterministic else dist.sample()
            log_prob = dist.log_prob(action)
            return int(action.item()), float(log_prob.item()), float(value.item())


@dataclass
class TrainConfig:
    episodes: int = 400
    rollout_episodes: int = 16
    gamma: float = 0.99
    gae_lambda: float = 0.95
    clip: float = 0.2
    lr: float = 3e-4
    epochs: int = 6
    batch_size: int = 256
    entropy_coef: float = 0.01
    value_coef: float = 0.5
    max_grad_norm: float = 0.5
    seed: int = 2026
    decision_interval_s: float = 5.0


def train(config: dict, train_cfg: TrainConfig, log=print):
    t = require_torch()
    t.manual_seed(train_cfg.seed)
    random.seed(train_cfg.seed)
    configs = [config] if isinstance(config, dict) else list(config)
    probe = SupplyRuleEnv(configs[0], decision_interval_s=train_cfg.decision_interval_s)
    model = ActorCritic(probe.state_dim, probe.action_dim)
    optimizer = ManualAdam(model.parameters(), lr=train_cfg.lr)

    history = []
    episode_returns = []
    generated = 0
    batch = []
    while generated < train_cfg.episodes:
        # 采样若干回合
        episodes = []
        for _ in range(min(train_cfg.rollout_episodes, train_cfg.episodes - generated)):
            obs_list, act_list, logp_list, val_list, rew_list, done_list = [], [], [], [], [], []
            env = SupplyRuleEnv(configs[generated % len(configs)],
                                decision_interval_s=train_cfg.decision_interval_s)
            obs = env.reset()
            done = False
            while not done:
                action, log_prob, value = model.act(obs)
                obs_list.append(obs)
                act_list.append(action)
                logp_list.append(log_prob)
                val_list.append(value)
                obs, reward, done, _ = env.step(action)
                rew_list.append(reward)
                done_list.append(done)
            # GAE
            adv, ret = [], []
            gae, next_value = 0.0, 0.0
            for i in reversed(range(len(rew_list))):
                mask = 0.0 if done_list[i] else 1.0
                delta = rew_list[i] + train_cfg.gamma * next_value * mask - val_list[i]
                gae = delta + train_cfg.gamma * train_cfg.gae_lambda * mask * gae
                adv.append(gae)
                ret.append(gae + val_list[i])
                next_value = val_list[i]
            adv.reverse()
            ret.reverse()
            episodes.append((obs_list, act_list, logp_list, adv, ret))
            episode_returns.append(sum(rew_list))
            generated += 1
        batch = episodes

        states = t.tensor([s for ep in batch for s in ep[0]], dtype=t.float32)
        actions = t.tensor([a for ep in batch for a in ep[1]], dtype=t.long)
        old_logp = t.tensor([p for ep in batch for p in ep[2]], dtype=t.float32)
        adv_all = t.tensor([a for ep in batch for a in ep[3]], dtype=t.float32)
        ret_all = t.tensor([r for ep in batch for r in ep[4]], dtype=t.float32)
        adv_all = (adv_all - adv_all.mean()) / (adv_all.std() + 1e-8)

        n = states.shape[0]
        for _ in range(train_cfg.epochs):
            perm = t.randperm(n)
            for start in range(0, n, train_cfg.batch_size):
                idx = perm[start:start + train_cfg.batch_size]
                logits, values = model(states[idx])
                dist = Categorical(logits=logits)
                logp = dist.log_prob(actions[idx])
                ratio = (logp - old_logp[idx]).exp()
                surr1 = ratio * adv_all[idx]
                surr2 = t.clamp(ratio, 1 - train_cfg.clip, 1 + train_cfg.clip) * adv_all[idx]
                policy_loss = -t.min(surr1, surr2).mean()
                value_loss = ((values - ret_all[idx]) ** 2).mean()
                entropy = dist.entropy().mean()
                loss = (policy_loss + train_cfg.value_coef * value_loss
                        - train_cfg.entropy_coef * entropy)
                optimizer.zero_grad()
                loss.backward()
                optimizer.clip_grad(train_cfg.max_grad_norm)
                optimizer.step()

        mean_ret = sum(episode_returns[-len(batch):]) / len(batch)
        history.append({"episode": generated, "mean_return": mean_ret})
        if generated % 32 == 0 or generated >= train_cfg.episodes:
            log(f"episode {generated:4d}  mean_return={mean_ret:.2f}  "
                f"last={episode_returns[-1]:.2f}")

    return model, history


def save_checkpoint(model, path: Path, *, train_cfg: TrainConfig, history: list, config_name: str):
    require_torch()
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "state_dict": model.state_dict(),
        "train_config": vars(train_cfg),
        "history": history,
        "rules": list(RULES),
        "features": list(FEATURE_NAMES),
        "config_name": config_name,
    }, path)


def load_checkpoint(path: Path):
    t = require_torch()
    payload = t.load(str(path), map_location="cpu", weights_only=False)
    model = ActorCritic(len(payload["features"]), len(payload["rules"]))
    model.load_state_dict(payload["state_dict"])
    model.eval()
    return model, payload


def evaluate(model, config: dict, *, seeds_profiles: list[tuple[int, str]], decision_interval_s: float = 5.0):
    """在给定 (seed, profile) 列表上评估学习策略与 5 条固定规则。"""
    from .supply_scenarios import build
    from .supply_config import SupplyConfig

    rows = []
    for seed, profile in seeds_profiles:
        cfg = SupplyConfig.from_dict(build(seed, profile))
        obs = None
        # 学习策略：逐步贪心
        env = SupplyRuleEnv(cfg, decision_interval_s=decision_interval_s)
        obs = env.reset()
        done = False
        while not done:
            action, _, _ = model.act(obs, deterministic=True)
            obs, _, done, _ = env.step(action)
        learned = env.sim.metrics()
        for index, rule in enumerate(RULES):
            fixed_env = SupplyRuleEnv(cfg, decision_interval_s=decision_interval_s)
            fixed_env.reset()
            done = False
            while not done:
                _, _, done, _ = fixed_env.step(index)
            m = fixed_env.sim.metrics()
            rows.append({"seed": seed, "profile": profile, "policy": rule,
                         **{k: m[k] for k in ("completed_units", "material_starvation_station_seconds",
                                              "tardy_order_count", "order_tardiness_total_s",
                                              "vehicle_total_distance_m", "energy_consumed_wh")}})
        rows.append({"seed": seed, "profile": profile, "policy": "ppo_learned",
                     **{k: learned[k] for k in ("completed_units", "material_starvation_station_seconds",
                                                "tardy_order_count", "order_tardiness_total_s",
                                                "vehicle_total_distance_m", "energy_consumed_wh")}})
    return rows




