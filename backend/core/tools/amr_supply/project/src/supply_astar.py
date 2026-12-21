"""V15：考虑转向惩罚与动力学约束的改进 A* 路径规划。

状态 = (格子, 进入方向)，代价 = 时间：
  - 直行一格：cell / v_max
  - 90° 转向：额外 (v_max - v_turn)/a * 2 + 原地转向时间
启发式 = 曼哈顿距离 / v_max（可采纳：每格耗时不少于 cell/v_max）。
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass

from .supply_config import Point

DIRECTIONS = ((1, 0), (0, 1), (-1, 0), (0, -1))


@dataclass(frozen=True)
class PlanResult:
    path: tuple[Point, ...]
    durations: tuple[float, ...]  # 与 path 相邻边一一对应
    travel_time_s: float
    turns: int


class TimeAwareAStar:
    def __init__(self, layout, speed_m_s: float = 1.2, accel_m_s2: float = 0.6,
                 turn_speed_m_s: float = 0.6, turn_in_place_s: float = 1.0):
        self.layout = layout
        self.speed = float(speed_m_s)
        self.accel = max(1e-6, float(accel_m_s2))
        self.turn_speed = max(0.0, min(float(turn_speed_m_s), self.speed))
        self.turn_in_place_s = max(0.0, float(turn_in_place_s))
        self.cell_m = float(layout.grid.cell_size_m)
        self.step_time = self.cell_m / self.speed
        # 一次 90° 转向的时间损失：减速 + 原地转向 + 加速
        self.turn_penalty_s = 2.0 * (self.speed - self.turn_speed) / self.accel + self.turn_in_place_s

    def heuristic(self, cell: Point, goal: Point) -> float:
        return (abs(cell[0] - goal[0]) + abs(cell[1] - goal[1])) * self.step_time

    def plan(self, start: Point, goal: Point) -> PlanResult:
        start, goal = tuple(start), tuple(goal)
        if start == goal:
            return PlanResult((start,), (), 0.0, 0)
        if start in self.layout.obstacles or goal in self.layout.obstacles:
            raise ValueError(f"路径起终点不可通行: {start} -> {goal}")

        # 状态 (x, y, dir)；起点方向记为 -1，第一步不计转向
        best: dict[tuple[int, int, int], float] = {}
        parent: dict[tuple[int, int, int], tuple[tuple[int, int, int], int, float]] = {}
        counter = 0
        heap = []
        for direction in range(-1, 4):
            state = (start[0], start[1], direction)
            best[state] = 0.0
            heapq.heappush(heap, (self.heuristic(start, goal), 0, 0.0, counter, state))
            counter += 1

        goal_states = []
        while heap:
            f, turns, g, _, state = heapq.heappop(heap)
            if g > best.get(state, float("inf")) + 1e-12:
                continue
            x, y, direction = state
            if (x, y) == goal:
                goal_states.append((g, turns, state))
                if len(goal_states) >= 4:
                    break
                continue
            for new_dir, (dx, dy) in enumerate(DIRECTIONS):
                nxt = (x + dx, y + dy)
                if nxt in self.layout.obstacles:
                    continue
                if not (0 <= nxt[0] < self.layout.grid.width and 0 <= nxt[1] < self.layout.grid.height):
                    continue
                if not self.layout.allowed_move((x, y), nxt):
                    continue
                cost = self.step_time
                cost += 0.5 * self.layout.congestion.get(nxt, 0.0)
                turned = 0
                if direction >= 0 and new_dir != direction:
                    # 只允许直行或左/右转 90°，禁止掉头
                    if (new_dir - direction) % 4 == 2:
                        continue
                    cost += self.turn_penalty_s
                    turned = 1
                new_state = (nxt[0], nxt[1], new_dir)
                new_g = g + cost
                if new_g < best.get(new_state, float("inf")) - 1e-12:
                    best[new_state] = new_g
                    parent[new_state] = (state, turned, cost)
                    new_turns = turns + turned
                    counter += 1
                    heapq.heappush(heap, (new_g + self.heuristic(nxt, goal), new_turns, new_g,
                                          counter, new_state))

        if not goal_states:
            raise ValueError(f"服务点不可达: {start} -> {goal}")
        g, turns, state = min(goal_states, key=lambda item: (item[0], item[1], item[2]))

        cells, durations = [], []
        cursor = state
        while cursor in parent:
            cells.append((cursor[0], cursor[1]))
            prev, turned, cost = parent[cursor]
            durations.append(cost)
            cursor = prev
        cells.append((cursor[0], cursor[1]))
        cells.reverse()
        durations.reverse()
        path = tuple(cells)
        if len(durations) != len(path) - 1:
            raise AssertionError("A* 重建的路径与时间序列长度不一致")
        return PlanResult(path, tuple(durations), float(sum(durations)), turns)
