from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, TypedDict

from langchain.agents import create_agent
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from core.llm import LLMClient, get_llm
from core.prompts.amr_supply import AMR_SUPPLY_RESULT_ANALYSIS_PROMPT, AMR_SUPPLY_SYSTEM_PROMPT
from core.tools.amr_supply import run_amr_scheduling
from core.tools.amr_supply.scheduling_tool import AMR_SUPPLY_TOOLS

_AMR_PATTERN = re.compile(r"(?<![\d.])(\d+)\s*台?\s*(?:AMR|amr|小车|机器人)")
_SEED_PATTERN = re.compile(
    r"(?:随机种子|seed)\s*(?:为|是|=|:|：)?\s*([^\s，。；;]+)",
    re.IGNORECASE,
)
_DEMAND_PATTERN = re.compile(
    r"(?:需求倍率|需求)\s*(?:为|是|=|:|：)?\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_RUN_PATTERNS = (
    re.compile(r"(?:生成|运行|计算|优化|重跑|重新).{0,12}(?:调度|排产|方案|场景|仿真|AMR|小车)"),
    re.compile(r"(?:调度|排产|AMR|小车|默认场景).{0,12}(?:生成|运行|计算|优化|重跑|重新)"),
)
_DOMAIN_TERMS = (
    "AMR", "amr", "小车", "调度", "供料", "车间", "工位", "缓存", "上料", "下料",
    "最大完工时间", "makespan", "完工时间", "PPO", "注意力", "随机种子", "订单",
    "急单", "停线", "MTT", "NPR", "MPP", "EDD",
)
_POLICY_PATTERNS = (
    ("ppo", ("注意力PPO", "注意力 PPO", "PPO", "ppo")),
    ("npr", ("NPR", "npr")),
    ("mtt", ("MTT", "mtt")),
    ("lit", ("LIT", "lit")),
    ("mup", ("MUP", "mup")),
    ("mpp", ("MPP", "mpp")),
    ("feed_starved", ("feed_starved", "缺料优先")),
    ("earliest_need", ("EDD", "最早交期")),
)


def inspect_amr_query(query: str) -> dict[str, Any]:
    """检查请求范围，抽取 AMR 数量、策略、种子、需求倍率等参数。"""
    text = query.strip()
    if not text:
        return {"ready": False, "reason": "empty_query",
                "question": "请输入 AMR 调度或供料仿真任务。", "requires_run": False}
    if not any(term.lower() in text.lower() for term in _DOMAIN_TERMS):
        return {
            "ready": False,
            "reason": "unsupported_scope",
            "question": "当前智能体只处理 V32 供料车间的 AMR 集群调度。请重新描述你的调度需求。",
            "requires_run": False,
        }
    amr_match = list(_AMR_PATTERN.finditer(text))
    if amr_match:
        count = int(amr_match[-1].group(1))
        if count < 1 or count > 60:
            return {"ready": False, "reason": "invalid_amr_count",
                    "question": "AMR 数量必须在 1 到 60 之间，请重新填写。", "requires_run": True}
    seed_match = list(_SEED_PATTERN.finditer(text))
    if seed_match:
        seed_text = seed_match[-1].group(1)
        if not re.fullmatch(r"\d+", seed_text) or int(seed_text) > 2_147_483_647:
            return {"ready": False, "reason": "invalid_seed",
                    "question": "随机种子必须是 0 到 2147483647 之间的整数。", "requires_run": True}
    requires_run = any(pattern.search(text) for pattern in _RUN_PATTERNS)
    parameters: dict[str, Any] = {}
    if amr_match:
        parameters["amr_count"] = int(amr_match[-1].group(1))
    if seed_match:
        parameters["seed"] = int(seed_match[-1].group(1))
    demand_match = list(_DEMAND_PATTERN.finditer(text))
    if demand_match:
        demand = float(demand_match[-1].group(1))
        if 0.25 <= demand <= 10.0:
            parameters["demand_factor"] = demand
    for policy, keys in _POLICY_PATTERNS:
        if any(key in text for key in keys):
            parameters["policy"] = policy
            break
    return {"ready": True, "reason": None, "question": None,
            "requires_run": requires_run, "parameters": parameters}


class AmrSupplyState(TypedDict, total=False):
    query: str
    answer: str
    run_result: dict[str, Any] | None
    requires_run: bool
    tool_status: str | None
    tool_error: str | None
    retry_requested: bool


class AmrSupplyAgent:
    """按“输入检查→工具运行→结果审核”的固定流程执行 AMR 调度。"""

    def __init__(self, client: LLMClient | None = None) -> None:
        self.client = client
        self._base_agent = None
        workflow = StateGraph(AmrSupplyState)
        workflow.add_node("validate_input", self._validate_input)
        workflow.add_node("run_agent", self._run_agent)
        workflow.add_node("review_result", self._review_result)
        workflow.add_edge(START, "validate_input")
        workflow.add_edge("validate_input", "run_agent")
        workflow.add_edge("run_agent", "review_result")
        workflow.add_conditional_edges(
            "review_result", self._route_after_review,
            {"done": END, "retry": "run_agent"},
        )
        self.graph = workflow.compile(checkpointer=InMemorySaver())

    def _ensure_base_agent(self):
        if self._base_agent is None:
            self.client = self.client or get_llm()
            self._base_agent = create_agent(
                model=self.client.model,
                tools=AMR_SUPPLY_TOOLS,
                system_prompt=AMR_SUPPLY_SYSTEM_PROMPT,
            )
        return self._base_agent

    def optimize(self, request: dict[str, Any]) -> dict[str, Any]:
        started = time.perf_counter()
        result = run_amr_scheduling(
            seed=int(request.get("seed", 101)),
            amr_count=int(request.get("amr_count", 20)),
            policy=str(request.get("policy", "ppo")),
            demand_factor=float(request.get("demand_factor", 1.0)),
        )
        result["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        return result

    async def analyze_result(self, run_result: dict[str, Any]) -> str:
        payload = {key: run_result[key] for key in (
            "run_id", "scenario", "metrics", "decision_summary", "elapsed_seconds"
        ) if key in run_result}
        client = self.client or get_llm()
        response = await client.chat([
            {"role": "system", "content": AMR_SUPPLY_RESULT_ANALYSIS_PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ])
        content = response.content
        if isinstance(content, list):
            content = "\n".join(block.get("text", "") for block in content if isinstance(block, dict))
        answer = str(content or "").strip()
        if not answer:
            raise ValueError("分析模型没有返回文字内容")
        return answer

    def _validate_input(self, state: AmrSupplyState) -> AmrSupplyState:
        query = state.get("query", "")
        inspection = inspect_amr_query(query)
        while not inspection["ready"]:
            human_answer = interrupt({
                "type": "clarification",
                "reason": inspection["reason"],
                "question": inspection["question"],
                "original_query": query,
            })
            clarification = self._extract_human_answer(human_answer)
            query = f"{query}\n用户补充或确认：{clarification}".strip()
            inspection = inspect_amr_query(query)
        if inspection["requires_run"]:
            params = inspection["parameters"]
            query += (f"\n本次最终确认：AMR 数量 {params.get('amr_count', 20)} 台，"
                      f"策略 {params.get('policy', 'ppo')}，种子 {params.get('seed', 101)}，"
                      f"需求倍率 {params.get('demand_factor', 1.0)}。请按这些参数生成 AMR 调度方案。")
        return {"query": query, "requires_run": bool(inspection["requires_run"])}

    def _run_agent(self, state: AmrSupplyState) -> AmrSupplyState:
        response = self._ensure_base_agent().invoke({
            "messages": [{"role": "user", "content": state["query"]}]
        })
        messages = response.get("messages", [])
        if not messages:
            raise ValueError("智能体未返回任何消息。")
        run_result = None
        tool_error = None
        for message in messages:
            if getattr(message, "type", "") != "tool":
                continue
            value = self._as_dict(getattr(message, "content", None))
            if not value or value.get("tool") != "run_amr_supply_scheduling":
                continue
            error = self._inspect_tool_result(value)
            if error:
                tool_error = error
                break
            run_result = value.get("result")
        if state.get("requires_run") and run_result is None and tool_error is None:
            tool_error = "该请求需要生成调度方案，但智能体没有调用 AMR 调度工具。"
        answer = str(getattr(messages[-1], "content", "")).strip()
        if not answer:
            answer = "AMR 调度任务执行完成。" if run_result else "未生成有效回答。"
        return {
            "answer": answer,
            "run_result": run_result,
            "tool_status": "error" if tool_error else "success",
            "tool_error": tool_error,
            "retry_requested": False,
        }

    def _review_result(self, state: AmrSupplyState) -> AmrSupplyState:
        if state.get("tool_status") == "success":
            return {"retry_requested": False}
        tool_error = state.get("tool_error") or "未知错误"
        human_answer = interrupt({
            "type": "result_review",
            "reason": "tool_execution_error",
            "question": f"当前 AMR 调度方案无法生成。错误信息：{tool_error}。请修改参数后重试。",
            "original_query": state.get("query", ""),
            "tool_error": tool_error,
        })
        clarification = self._extract_human_answer(human_answer)
        return {
            "query": f"{state.get('query', '')}\n用户修正信息：{clarification}".strip(),
            "answer": "",
            "run_result": None,
            "requires_run": True,
            "tool_status": None,
            "tool_error": None,
            "retry_requested": True,
        }

    @staticmethod
    def _route_after_review(state: AmrSupplyState) -> str:
        return "retry" if state.get("retry_requested") else "done"

    @staticmethod
    def _extract_human_answer(human_answer: Any) -> str:
        if isinstance(human_answer, dict):
            answer = str(human_answer.get("answer", "")).strip()
        else:
            answer = str(human_answer).strip()
        if not answer:
            raise ValueError("补充信息不能为空。")
        return answer

    @staticmethod
    def _as_dict(content: Any) -> dict[str, Any] | None:
        if isinstance(content, dict):
            return content
        if isinstance(content, str):
            try:
                value = json.loads(content)
                return value if isinstance(value, dict) else None
            except json.JSONDecodeError:
                return None
        return None

    @staticmethod
    def _inspect_tool_result(value: dict[str, Any]) -> str | None:
        if value.get("status") == "error":
            return str(value.get("message") or "AMR 调度工具运行失败")
        result = value.get("result")
        if not isinstance(result, dict):
            return "AMR 调度工具没有返回有效结果。"
        required = ("metrics", "decision_summary", "scenario")
        missing = [field for field in required if field not in result]
        if missing:
            return f"AMR 调度结果缺少字段：{', '.join(missing)}。"
        return None

    def invoke(self, query: str, thread_id: str) -> dict[str, Any]:
        return self.graph.invoke(
            {"query": query},
            config={"configurable": {"thread_id": thread_id}},
        )

    def resume(self, thread_id: str, human_answer: str) -> dict[str, Any]:
        return self.graph.invoke(
            Command(resume={"answer": human_answer}),
            config={"configurable": {"thread_id": thread_id}},
        )
