# AMR 集群调度（V32 供料车间）

本模块将 V32 供料车间 AMR 集群调度研究接入汽车物流大模型系统：
- 场景：V32 模块化车间（48 工位、8 个设备模块、设备 2×2、真实 2 格通道、20 台 AMR、132 订单，其中 15 个随机急单）；
- 动作空间：`npr / mtt / lit / mup / mpp / earliest_need / feed_starved` 七条派单规则；
- 优化目标：最大完工时间 `makespan`；
- 方法：注意力 PPO（每 5 s 选择一次派单规则）。

## 目录

```
amr_supply/
├── runtime.py               # 运行时：加载 V32 场景与 PPO checkpoint，返回指标
├── scheduling_tool.py       # LangChain 工具 run_amr_supply_scheduling
├── README.md
└── project/                 # 最小可复现实验工程
    ├── src/                 # 仿真核心、场景、注意力 PPO
    ├── scripts/             # 训练、基线、数字孪生服务、3D 数据生成
    └── outputs/
        ├── supply_v32_ppo_ep10.pt
        ├── supply_v32_*.json
        └── workshop_live_v32/   # 数字孪生静态页面
```

## 运行

```bash
# 1) 数字孪生实时服务（独立端口 8765）
cd backend/core/tools/amr_supply/project
python scripts/live_sim_server_v32.py
# 浏览器打开 http://127.0.0.1:8765/index.html

# 2) 重训注意力 PPO（CPU 约 2 小时）
python scripts/train_v32_attention_ppo.py --episodes 40 --eval-every 10

# 3) 基线
python scripts/train_v32_rl_baselines.py
python scripts/metaheuristics_v32_thesis.py
```

运行时默认的 PPO checkpoint 为 `project/outputs/supply_v32_ppo_ep10.pt`。
`project/scripts/build_v21_workshop_3d_data.py --v32 --amr 20 --horizon 2500` 可重新生成 `workshop_live_v32` 数据。

## 当前主要结果（V32，20 AMR，精确 A*，seed=101）

| 策略 | makespan (s) |
|---|---:|
| 注意力 PPO（ep10） | 2350.4 |
| NPR | 2651.0 |
| MPP | 2658.1 |
| DQN | 2784.0 |
| ACO（论文式低预算） | 2788.5 |
| GA（论文式低预算） | 2905.2 |
| MTT | 2922.5 |
| feed_starved | 3014.2 |
| EDD | 3019.6 |
| AC | 3067.0 |
| LIT / MUP | 3087.9 |
| DDQN | 3382.1 |
| 基础 PPO | 3784.6 |

注：以上均为仿真结果，不是真实工厂数据；最差基线提升约 37.9%，比最强规则 NPR 快约 11.3%。

## 后端接口

- `GET /amr-scheduling/capabilities`
- `POST /amr-scheduling/optimize`：`{policy, amr_count, seed, demand_factor}`
- `POST /amr-scheduling/analyze`：解释已有结果（需要 LLM 配置）
- `POST /amr-scheduling/chat` / `resume`：固定流程的自然语言交互

## 数字孪生

数字孪生前端见 `project/outputs/workshop_live_v32/`：
- 设备：2×2、2 格通道，8 台/模块；
- 20 台 AMR；
- 指标：已到达订单（含急单）、在制订单、已完工订单、最大完工时间 makespan；
- 实时面板可调 AMR 数量、调度策略、需求倍率，并可从 t=0 重开。
