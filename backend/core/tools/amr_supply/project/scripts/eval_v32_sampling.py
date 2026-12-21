"""评估注意力 PPO checkpoint：argmax vs 采样（随机化规则选择）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import src.supply_attention_rules as A
from src.supply_config import SupplyConfig
from src.supply_scenario_v32 import build_v32
from src.supply_simulator import SupplySimulator

A.ZONE_MODE = "module"
ACTIONS = ("npr", "mtt", "lit", "mup", "mpp", "earliest_need", "feed_starved")
INDICES = [A.RULES.index(a) for a in ACTIONS]


def evaluate(model, seed=101, sample=False, temperature=1.0):
    cfg, _ = build_v32(seed, horizon_s=8000, amr_count=20, dispatch_policy="nearest_vehicle")
    cfg["start_min_wip"] = 1
    cfg["count_after_start_only"] = True
    sim = SupplySimulator(SupplyConfig.from_dict(cfg))

    def chooser():
        tokens, mask, amrs, amr_mask, globals_ = A.build_observation(sim)
        with torch.no_grad():
            logits, _ = model(tokens, mask, amrs, amr_mask, globals_)
        vec = logits[INDICES] / temperature
        if sample:
            idx = int(torch.multinomial(torch.softmax(vec, dim=-1), 1))
        else:
            idx = int(torch.argmax(vec))
        return ACTIONS[idx]

    sim.policy_chooser = chooser
    m = sim.run()
    return {"seed": seed, "done": m["completed_units"],
            "post": round(m["material_starvation_station_seconds"], 1),
            "mk": round(m.get("makespan_censored_s") or 0, 1)}


def main():
    out = []
    for ep in (10, 20):
        path = ROOT / f"outputs/supply_v32_ppo_ep{ep}.pt"
        if not path.exists():
            continue
        model = A.RuleSelector(hidden=128, heads=8)
        model.load_state_dict(torch.load(path, map_location="cpu"))
        model.eval()
        for sample in (False, True):
            for rep in range(2 if sample else 1):
                row = evaluate(model, 101, sample=sample)
                row["ep"] = ep
                row["sample"] = sample
                row["rep"] = rep
                out.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
    (ROOT / "outputs/supply_v32_sample_eval.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
