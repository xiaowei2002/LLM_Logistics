from __future__ import annotations

from typing import Any

from langchain_core.tools import tool
from pydantic import BaseModel, Field


class AmrSupplyInput(BaseModel):
    amr_count: int = Field(default=20, ge=1, le=60, description="车间 AMR 数量，1-60，默认 20")
    policy: str = Field(
        default="ppo",
        description="调度策略：ppo（注意力 PPO，默认）、npr、mtt、lit、mup、mpp、earliest_need、feed_starved",
    )
    seed: int = Field(default=101, ge=0, description="仿真随机种子，默认 101")
    demand_factor: float = Field(default=1.0, ge=0.25, le=10.0, description="需求倍率，默认 1.0")


@tool("run_amr_supply_scheduling", args_schema=AmrSupplyInput)
def run_amr_supply_scheduling_tool(
    amr_count: int = 20,
    policy: str = "ppo",
    seed: int = 101,
    demand_factor: float = 1.0,
) -> dict[str, Any]:
    """运行 V32 供料车间 AMR 集群调度仿真，返回最大完工时间等真实计算结果。"""
    try:
        from .runtime import run_amr_scheduling

        result = run_amr_scheduling(
            seed=seed,
            amr_count=amr_count,
            policy=policy,
            demand_factor=demand_factor,
        )
        return {"tool": "run_amr_supply_scheduling", "status": "success", "result": result}
    except Exception as exc:
        return {
            "tool": "run_amr_supply_scheduling",
            "status": "error",
            "message": str(exc),
        }


AMR_SUPPLY_TOOLS = [run_amr_supply_scheduling_tool]
