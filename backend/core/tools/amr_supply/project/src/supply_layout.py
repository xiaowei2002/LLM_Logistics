"""确定性四邻接栅格；V02把仓内货位也纳入可达性和距离计算。"""
from __future__ import annotations

from collections import deque
from html import escape
import math
from .supply_config import Point, SupplyConfig


class SupplyLayout:
    def __init__(self, config: SupplyConfig):
        self.config = config
        self.grid = config.grid
        self.obstacles = set(self.grid.obstacles)
        self.lane_rows = {int(y): int(d) for y, d in getattr(self.grid, "lane_rows", ())}
        self.intersections = {tuple(c) for c in getattr(self.grid, "intersection_cells", ())}
        self.lane_min_x = int(getattr(self.grid, "lane_min_x", 0))
        self.congestion: dict[tuple[int, int], float] = {}
        self.lane_directions = {}
        for key, moves in (getattr(config, "lane_directions", {}) or {}).items():
            cx, cy = key.split(",")
            self.lane_directions[(int(cx), int(cy))] = {tuple(m) for m in moves}
        self._paths: dict[tuple[Point, Point], tuple[Point, ...]] = {}
        vehicle_homes = [config.vehicle.home_position, *(v.home_position for v in config.vehicles)]
        positions = [config.warehouse.position, *vehicle_homes,
                     *(s.position for s in config.stations),
                     *(slot.position for slot in config.warehouse.slots),
                     *(c.position for c in config.chargers)]
        for target in positions:
            self.path(config.warehouse.position, target)

    def allowed_move(self, current: Point, nxt: Point) -> bool:
        """主干道单向双路径：车道行内只允许一个水平方向，垂直进出只能在路口。"""
        if (self.lane_directions and current in self.lane_directions
                and nxt in self.lane_directions):
            step = (nxt[0] - current[0], nxt[1] - current[1])
            if step not in self.lane_directions[current]:
                return False
        if not self.lane_rows:
            return True
        cy, ny = current[1], nxt[1]
        dx, dy = nxt[0] - current[0], nxt[1] - current[1]
        if cy in self.lane_rows and current[0] >= self.lane_min_x:
            direction = self.lane_rows[cy]
            if dy == 0 and dx * direction < 0:
                return False
            if dy != 0 and current not in self.intersections and nxt not in self.intersections:
                return False
        if ny in self.lane_rows and dy == 0 and nxt[0] >= self.lane_min_x:
            direction = self.lane_rows[ny]
            if dx * direction < 0:
                return False
        return True

    def neighbors(self, p: Point):
        x, y = p
        for q in ((x + 1, y), (x, y + 1), (x - 1, y), (x, y - 1)):
            if 0 <= q[0] < self.grid.width and 0 <= q[1] < self.grid.height and q not in self.obstacles:
                yield q

    def path(self, start: Point, goal: Point) -> tuple[Point, ...]:
        key = (tuple(start), tuple(goal))
        if key not in self._paths:
            for point in key:
                if not (0 <= point[0] < self.grid.width and 0 <= point[1] < self.grid.height) or point in self.obstacles:
                    raise ValueError(f"路径起终点不可通行: {point}")
            # 固定邻接顺序，避免路径受集合遍历顺序影响。
            queue, parents = deque([key[0]]), {key[0]: None}
            while queue and key[1] not in parents:
                current = queue.popleft()
                for nxt in self.neighbors(current):
                    if not self.allowed_move(current, nxt):
                        continue
                    if nxt not in parents:
                        parents[nxt] = current
                        queue.append(nxt)
            if key[1] not in parents:
                raise ValueError(f"服务点不可达: {start} -> {goal}")
            result, cursor = [], key[1]
            while cursor is not None:
                result.append(cursor)
                cursor = parents[cursor]
            self._paths[key] = tuple(reversed(result))
        return self._paths[key]

    def distance_m(self, start: Point, goal: Point) -> float:
        return (len(self.path(start, goal)) - 1) * self.grid.cell_size_m

    def interpolated_position(self, vehicle) -> tuple[float, float]:
        if vehicle.motion is None:
            return tuple(map(float, vehicle.position))
        motion = vehicle.motion
        steps = motion.travelled_m / self.grid.cell_size_m
        index = min(len(motion.path) - 1, int(math.floor(steps + 1e-10)))
        if index == len(motion.path) - 1:
            return tuple(map(float, motion.path[-1]))
        fraction = max(0.0, min(1.0, steps - index))
        a, b = motion.path[index:index + 2]
        return a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction

    def svg(self, vehicle=None, slot_inventory=None, vehicles=None) -> str:
        scale, pad = 34, 32
        width, height = self.grid.width * scale + 2 * pad, self.grid.height * scale + 110
        rows = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="供料场景二维栅格示意图">',
                '<rect width="100%" height="100%" fill="#f8fafc"/>']
        for y in range(self.grid.height):
            for x in range(self.grid.width):
                fill = '#334155' if (x, y) in self.obstacles else '#ffffff'
                rows.append(f'<rect x="{pad + x * scale}" y="{pad + y * scale}" width="{scale}" height="{scale}" fill="{fill}" stroke="#cbd5e1"/>')
        services = [('WH', self.config.warehouse.position, '#2563eb')]
        services += [(s.station_id, s.position, '#16a34a') for s in self.config.stations]
        for label, (x, y), color in services:
            rows.append(f'<rect x="{pad + x * scale + 2}" y="{pad + y * scale + 2}" width="{scale - 4}" height="{scale - 4}" rx="4" fill="{color}"/>')
            rows.append(f'<text x="{pad + (x + .5) * scale}" y="{pad + (y + .6) * scale}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="white">{escape(label)}</text>')
        for slot in self.config.warehouse.slots:
            x, y = slot.position
            used = 0
            if slot_inventory and slot.slot_id in slot_inventory:
                used = sum(slot_inventory[slot.slot_id].get("on_hand", {}).values())
            ratio = used / slot.capacity_pieces if slot.capacity_pieces else 0.0
            fill = '#0f766e' if used else '#e2e8f0'
            text_color = 'white' if used else '#334155'
            rows.append(f'<rect x="{pad + x * scale + 5}" y="{pad + y * scale + 5}" width="{scale - 10}" height="{scale - 10}" rx="3" fill="{fill}" stroke="#0f766e" stroke-width="2"/>')
            rows.append(f'<text x="{pad + (x + .5) * scale}" y="{pad + (y + .42) * scale}" text-anchor="middle" font-family="sans-serif" font-size="9" fill="{text_color}">{escape(slot.slot_id)}</text>')
            rows.append(f'<text x="{pad + (x + .5) * scale}" y="{pad + (y + .78) * scale}" text-anchor="middle" font-family="sans-serif" font-size="8" fill="{text_color}">{used}/{slot.capacity_pieces}</text>')
        fleet = list(vehicles.items()) if vehicles is not None else (("AMR_01", vehicle),) if vehicle is not None else ()
        colors = ("#f97316", "#db2777", "#7c3aed", "#0891b2", "#ca8a04", "#dc2626")
        for index, (vehicle_id, current_vehicle) in enumerate(fleet):
            x, y = self.interpolated_position(current_vehicle)
            color = colors[index % len(colors)]
            rows.append(f'<circle cx="{pad + (x + .5) * scale}" cy="{pad + (y + .5) * scale}" r="12" fill="none" stroke="{color}" stroke-width="3"/>')
            rows.append(f'<text x="{pad + (x + .5) * scale}" y="{pad + (y + .12) * scale}" text-anchor="middle" font-family="sans-serif" font-size="8" fill="{color}">{escape(str(vehicle_id))}</text>')
        rows.append(f'<text x="{pad}" y="{height - 36}" font-family="sans-serif" font-size="11">WH: warehouse entry | teal: storage slot | green: station buffer</text>')
        rows.append(f'<text x="{pad}" y="{height - 18}" font-family="sans-serif" font-size="11">Orange ring: AMR | {self.grid.cell_size_m:g} m/cell | schematic</text></svg>')
        return '\n'.join(rows)





