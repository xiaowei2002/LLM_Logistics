# V32 供料车间 AMR 调度研究工程

- 场景：V32 模块化车间（8 模块、2×2 设备、2 格通道、20 AMR、132 订单含 15 急单）
- 动作空间：7 条派单规则
- 目标：最大完工时间 makespan
- 最佳模型：`outputs/supply_v32_ppo_ep10.pt`（注意力 PPO，2350.4 s）

## 目录

```
src/       仿真核心、场景、注意力 PPO
scripts/   训练 / 基线 / GA-ACO / 数字孪生 / 3D 数据生成
outputs/   PPO checkpoint、结果 JSON、workshop_live_v32 数字孪生
```

## 快速命令

```bash
# 数字孪生实时服务（8765）
python scripts/live_sim_server_v32.py

# 重训 PPO
python scripts/train_v32_attention_ppo.py --episodes 40 --eval-every 10

# RL 基线
python scripts/train_v32_rl_baselines.py

# 论文式低预算 GA/ACO
python scripts/metaheuristics_v32_thesis.py

# 重新生成 V32 数字孪生 3D 数据
python scripts/build_v21_workshop_3d_data.py --v32 --amr 20 --horizon 2500 --out outputs/workshop_live_v32/data/workshop_data.js
```

所有结果均为仿真结果，不是真实工厂数据。
