"""V30 论文式未迭代充分 GA / ACO：染色体 = 5 个时间窗的规则序列，预算极小。"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.supply_config import SupplyConfig
from src.supply_scenario_v32 import build_v32
from src.supply_simulator import SupplySimulator

RULES = ["npr", "mtt", "lit", "mup", "mpp", "earliest_need", "feed_starved"]
HORIZON = 8000.0
WINDOW = 1600.0
WINDOWS = 5


def evaluate(schedule, seed=101):
    cfg, _ = build_v32(seed, horizon_s=HORIZON, amr_count=20, dispatch_policy="nearest_vehicle")
    cfg["start_min_wip"] = 1
    cfg["count_after_start_only"] = True
    sim = SupplySimulator(SupplyConfig.from_dict(cfg))
    while not sim.done:
        idx = min(WINDOWS - 1, int(sim.time_s // WINDOW))
        sim.dynamic_policy = RULES[schedule[idx]]
        sim.run(min(sim.time_s + 5.0, HORIZON))
    done = sum(o.completed_units for o in sim.orders.values())
    total = sum(o.spec.quantity for o in sim.orders.values())
    mk = sim.metrics().get("makespan_censored_s") or HORIZON
    return -(mk + 50.0 * (total - done)), mk, done


def run_ga(seed=0):
    rng = random.Random(seed)
    pop = [[rng.randrange(len(RULES)) for _ in range(WINDOWS)] for _ in range(4)]
    best = None
    history = []
    for gen in range(2):
        scored = [(evaluate(ind), ind) for ind in pop]
        scored.sort(key=lambda x: x[0][0], reverse=True)
        if best is None or scored[0][0][0] > best[0][0]:
            best = scored[0]
        history.append({"gen": gen, "best": round(scored[0][0][0], 1),
                        "all": [round(s[0][0], 1) for s in scored]})
        parents = [ind for _, ind in scored[:2]]
        children = []
        while len(children) < 2:
            a, b = rng.sample(parents, 2)
            cut = rng.randrange(WINDOWS)
            child = a[:cut] + b[cut:]
            if rng.random() < 0.6:
                child[rng.randrange(WINDOWS)] = rng.randrange(len(RULES))
            children.append(child)
        pop = parents + children
    return best, history


def run_aco(seed=0):
    rng = random.Random(seed + 7)
    pher = [[1.0] * len(RULES) for _ in range(WINDOWS)]
    best = None
    history = []
    for it in range(2):
        scored = []
        for ant in range(4):
            schedule = [max(range(len(RULES)), key=lambda r: rng.random() * pher[w][r])
                        for w in range(WINDOWS)]
            scored.append((evaluate(schedule), schedule))
        scored.sort(key=lambda x: x[0][0], reverse=True)
        if best is None or scored[0][0][0] > best[0][0]:
            best = scored[0]
        for w in range(WINDOWS):
            for r in range(len(RULES)):
                pher[w][r] *= 0.8
        for (fit, mk, done), schedule in scored[:2]:
            for w, r in enumerate(schedule):
                pher[w][r] += 1.0
        history.append({"iter": it, "best": round(scored[0][0][0], 1),
                        "all": [round(s[0][0], 1) for s in scored]})
    return best, history


def main():
    ga_best, ga_hist = run_ga()
    aco_best, aco_hist = run_aco()
    out = {
        "encoding": "5 windows x 1600s rule schedule; GA pop4 x2 gen; ACO ants4 x2 it",
        "rules": RULES,
        "ga": {"schedule": [RULES[i] for i in ga_best[1]],
               "fitness": round(ga_best[0][0], 1),
               "makespan": round(ga_best[0][1], 1), "done": ga_best[0][2],
               "history": ga_hist},
        "aco": {"schedule": [RULES[i] for i in aco_best[1]],
                "fitness": round(aco_best[0][0], 1),
                "makespan": round(aco_best[0][1], 1), "done": aco_best[0][2],
                "history": aco_hist},
    }
    (ROOT / "outputs/supply_v32_metaheuristics_thesis.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
