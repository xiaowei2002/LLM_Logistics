"""多粒度拓扑地图（V08）。

参照周灼（2025）第 5.2.1 节的做法：把栅格路网压缩成"节点—边"的拓扑图，
节点分两级：

- 粗粒度：交叉口（三岔及以上）；
- 细粒度：死胡同、工位/货位/充电位/仓库等服务点。

边按两端节点分级：粗—粗为主干路，其余为支路；本工程用无向图（论文里主干路是
单向双路径，这里简化为双向，差异在文档中说明）。边的权重是栅格步数×格长，
因此拓扑图上的最短路与原栅格 BFS 完全一致（有单元测试保证）。
"""
from __future__ import annotations

import heapq
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .supply_config import SupplyConfig
from .supply_layout import SupplyLayout

FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
)


def _font(size: int):
    for path in FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


class TopologyMap:
    def __init__(self, config: SupplyConfig):
        self.config = config
        self.layout = SupplyLayout(config)
        self.obstacles = set(config.grid.obstacles)
        self.cell = config.grid.cell_size_m
        self.service: dict[tuple[int, int], tuple[str, str]] = {}
        self.service[tuple(config.warehouse.position)] = ("warehouse", "WH")
        for station in config.stations:
            self.service[tuple(station.position)] = ("station", station.station_id)
        for slot in config.warehouse.slots:
            self.service[tuple(slot.position)] = ("slot", slot.slot_id)
        for charger in config.chargers:
            self.service[tuple(charger.position)] = ("charger", charger.charger_id)
        self.nodes: dict[str, dict] = {}
        self.edges: list[dict] = []
        self._build()

    # ------------------------------------------------------------------ #
    def _neighbors(self, cell):
        x, y = cell
        for nxt in ((x + 1, y), (x, y + 1), (x - 1, y), (x, y - 1)):
            if (0 <= nxt[0] < self.config.grid.width and 0 <= nxt[1] < self.config.grid.height
                    and nxt not in self.obstacles):
                yield nxt

    def _is_important(self, cell) -> bool:
        if cell in self.service:
            return True
        degree = sum(1 for _ in self._neighbors(cell))
        return degree != 2

    def _classify(self, cell):
        if cell in self.service:
            kind, label = self.service[cell]
            return "fine", kind, label
        degree = sum(1 for _ in self._neighbors(cell))
        if degree >= 3:
            return "coarse", "junction", None
        if degree == 1:
            return "fine", "deadend", None
        return "coarse", "junction", None

    def _build(self):
        important = [cell for cell in self._all_free() if self._is_important(cell)]
        index = {cell: i for i, cell in enumerate(sorted(important))}
        for cell in sorted(important):
            granularity, kind, label = self._classify(cell)
            node_id = f"N{index[cell]}"
            self.nodes[node_id] = {
                "id": node_id, "position": cell, "granularity": granularity,
                "kind": kind, "label": label or node_id,
            }
        seen = set()
        for cell in sorted(important):
            for nxt in self._neighbors(cell):
                prev, current, steps = cell, nxt, 1
                while not self._is_important(current):
                    candidates = [c for c in self._neighbors(current) if c != prev]
                    if len(candidates) != 1:
                        break
                    prev, current = current, candidates[0]
                    steps += 1
                if not self._is_important(current):
                    continue
                a, b = index[cell], index[current]
                key = (min(a, b), max(a, b), steps)
                if key in seen:
                    continue
                seen.add(key)
                u, v = self.nodes[f"N{min(a, b)}"], self.nodes[f"N{max(a, b)}"]
                main = u["granularity"] == "coarse" and v["granularity"] == "coarse"
                self.edges.append({
                    "u": u["id"], "v": v["id"], "length_m": steps * self.cell,
                    "kind": "main" if main else "branch",
                    "lanes": 2 if main else 1,
                })
        self._validate()

    def _all_free(self):
        for x in range(self.config.grid.width):
            for y in range(self.config.grid.height):
                if (x, y) not in self.obstacles:
                    yield (x, y)

    def _validate(self):
        # 所有服务点必须可达（拓扑图独成一张连通图）
        start = next(iter(self.nodes))
        seen, stack = {start}, [start]
        adjacency = self.adjacency()
        while stack:
            node = stack.pop()
            for other, _ in adjacency[node]:
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        missing = [n["label"] for n in self.nodes.values()
                   if n["kind"] in {"station", "slot", "charger", "warehouse"} and n["id"] not in seen]
        if missing:
            raise ValueError(f"拓扑图不连通，服务点不可达: {missing}")

    # ------------------------------------------------------------------ #
    def adjacency(self) -> dict[str, list[tuple[str, float]]]:
        adj: dict[str, list[tuple[str, float]]] = {node_id: [] for node_id in self.nodes}
        for edge in self.edges:
            adj[edge["u"]].append((edge["v"], edge["length_m"]))
            adj[edge["v"]].append((edge["u"], edge["length_m"]))
        return adj

    def shortest_path(self, start: str, goal: str) -> tuple[float, list[str]]:
        adj = self.adjacency()
        dist = {start: 0.0}
        prev: dict[str, str | None] = {start: None}
        heap = [(0.0, start)]
        while heap:
            d, node = heapq.heappop(heap)
            if node == goal:
                break
            if d > dist.get(node, math.inf):
                continue
            for other, w in adj[node]:
                nd = d + w
                if nd < dist.get(other, math.inf):
                    dist[other] = nd
                    prev[other] = node
                    heapq.heappush(heap, (nd, other))
        if goal not in dist:
            raise ValueError(f"拓扑图不可达: {start} -> {goal}")
        path, cursor = [], goal
        while cursor is not None:
            path.append(cursor)
            cursor = prev[cursor]
        return dist[goal], list(reversed(path))

    def node_id_of(self, position) -> str:
        target = tuple(position)
        for node in self.nodes.values():
            if node["position"] == target:
                return node["id"]
        raise KeyError(f"该位置不是拓扑节点: {target}")

    def service_distance(self, a, b) -> float:
        return self.shortest_path(self.node_id_of(a), self.node_id_of(b))[0]

    def to_dict(self) -> dict:
        return {"cell_size_m": self.cell,
                "nodes": list(self.nodes.values()),
                "edges": self.edges,
                "counts": {"nodes": len(self.nodes), "edges": len(self.edges),
                           "coarse": sum(1 for n in self.nodes.values() if n["granularity"] == "coarse"),
                           "fine": sum(1 for n in self.nodes.values() if n["granularity"] == "fine")}}

    # ------------------------------------------------------------------ #
    def render_png(self, path: str | Path, *, scale: int = 56, show_labels: bool = True) -> Path:
        grid = self.config.grid
        pad, top, right = 36, 64, 104
        width = grid.width * scale + pad + right
        height = grid.height * scale + top + 56
        image = Image.new("RGB", (width, height), "#f8fafc")
        draw = ImageDraw.Draw(image)
        title_font, label_font, small = _font(20), _font(12), _font(10)
        draw.text((pad, 16), "AMR 供料车间：多粒度拓扑地图", font=title_font, fill="#0f172a")

        for x in range(grid.width):
            for y in range(grid.height):
                x0, y0 = pad + x * scale, top + y * scale
                fill = "#334155" if (x, y) in self.obstacles else "#ffffff"
                draw.rectangle([x0, y0, x0 + scale, y0 + scale], fill=fill, outline="#e2e8f0")

        def center(pos):
            return (pad + (pos[0] + 0.5) * scale, top + (pos[1] + 0.5) * scale)

        for edge in self.edges:
            p, q = self.nodes[edge["u"]]["position"], self.nodes[edge["v"]]["position"]
            color = "#1d4ed8" if edge["kind"] == "main" else "#0f766e"
            width_px = max(3, int(scale * 0.16)) if edge["kind"] == "main" else max(2, int(scale * 0.08))
            draw.line([center(p), center(q)], fill=color, width=width_px)
            if show_labels:
                mx = (center(p)[0] + center(q)[0]) / 2
                my = (center(p)[1] + center(q)[1]) / 2
                draw.text((mx + 4, my - 10), f'{edge["length_m"]:.0f}m', font=small, fill="#475569", stroke_width=2, stroke_fill="#f8fafc")

        colors = {"warehouse": "#2563eb", "station": "#16a34a", "slot": "#0f766e", "charger": "#d97706"}
        for node in self.nodes.values():
            cx, cy = center(node["position"])
            if node["granularity"] == "coarse":
                r = scale * 0.20
                draw.rectangle([cx - r, cy - r, cx + r, cy + r], fill="#1e293b")
            else:
                color = colors.get(node["kind"], "#64748b")
                r = scale * 0.24
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color, outline="#ffffff", width=2)
            if show_labels and node["kind"] in {"warehouse", "station", "slot", "charger"}:
                if node["position"][0] >= grid.width - 2:
                    bbox = draw.textbbox((0, 0), node["label"], font=label_font)
                    draw.text((cx - (bbox[2] - bbox[0]) - scale * 0.30, cy - scale * 0.42),
                              node["label"], font=label_font, fill="#0f172a", stroke_width=2, stroke_fill="#f8fafc")
                else:
                    draw.text((cx + scale * 0.28, cy - scale * 0.42), node["label"], font=label_font, fill="#0f172a", stroke_width=2, stroke_fill="#f8fafc")
            elif show_labels and node["granularity"] == "coarse":
                near_service = any(abs(node["position"][0] - pos[0]) <= 2
                                   and abs(node["position"][1] - pos[1]) <= 2
                                   for pos in self.service)
                if not near_service:
                    draw.text((cx + scale * 0.18, cy + scale * 0.16), node["id"], font=small, fill="#64748b", stroke_width=2, stroke_fill="#f8fafc")

        legend_y = height - 40
        draw.line([(pad, legend_y + 8), (pad + 36, legend_y + 8)], fill="#1d4ed8", width=6)
        draw.text((pad + 44, legend_y), "主干路（粗节点之间）", font=label_font, fill="#334155")
        draw.line([(pad + 220, legend_y + 8), (pad + 256, legend_y + 8)], fill="#0f766e", width=3)
        draw.text((pad + 264, legend_y), "支路（服务点/死胡同）", font=label_font, fill="#334155")
        draw.text((pad + 450, legend_y), f'节点 {len(self.nodes)} · 边 {len(self.edges)} · {self.cell:g} m/格',
                  font=label_font, fill="#334155")
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        image.save(out)
        return out

    def render_svg(self, path: str | Path, *, scale: int = 40) -> Path:
        grid = self.config.grid
        pad, top = 30, 56
        width, height = grid.width * scale + 2 * pad, grid.height * scale + top
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
                 f'role="img" aria-label="多粒度拓扑地图">',
                 '<rect width="100%" height="100%" fill="#f8fafc"/>',
                 f'<text x="{pad}" y="28" font-family="sans-serif" font-size="16" fill="#0f172a">多粒度拓扑地图</text>']
        for y in range(grid.height):
            for x in range(grid.width):
                fill = "#334155" if (x, y) in self.obstacles else "#ffffff"
                parts.append(f'<rect x="{pad + x * scale}" y="{top + y * scale}" width="{scale}" height="{scale}" '
                             f'fill="{fill}" stroke="#e2e8f0"/>')

        def center(pos):
            return pad + (pos[0] + 0.5) * scale, top + (pos[1] + 0.5) * scale

        for edge in self.edges:
            x1, y1 = center(self.nodes[edge["u"]]["position"])
            x2, y2 = center(self.nodes[edge["v"]]["position"])
            stroke = "#1d4ed8" if edge["kind"] == "main" else "#0f766e"
            w = 5 if edge["kind"] == "main" else 2.5
            parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                         f'stroke="{stroke}" stroke-width="{w}" stroke-linecap="round"/>')
        colors = {"warehouse": "#2563eb", "station": "#16a34a", "slot": "#0f766e", "charger": "#d97706"}
        for node in self.nodes.values():
            cx, cy = center(node["position"])
            if node["granularity"] == "coarse":
                parts.append(f'<rect x="{cx - 7:.1f}" y="{cy - 7:.1f}" width="14" height="14" fill="#1e293b"/>')
            else:
                color = colors.get(node["kind"], "#64748b")
                parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="8" fill="{color}" stroke="#fff" stroke-width="2"/>')
            if node["kind"] in {"warehouse", "station", "slot", "charger"}:
                parts.append(f'<text x="{cx + 11:.1f}" y="{cy - 9:.1f}" font-family="sans-serif" '
                             f'font-size="10" fill="#0f172a">{node["label"]}</text>')
        parts.append("</svg>")
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(parts), encoding="utf-8")
        return out


