"""订单—耗料—提前补货—取送闭环。

开工条件只检查当前一件的工艺输入。仓库预留在派单时发生，实物在装载
完成时出库；线边容量在需求建立时预留，到料时转成实物。V01使用逻辑
中央仓，V02在同一个事件模型中增加货位级库存和仓内栅格路径。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, replace
import csv
import heapq
from html import escape
import json
import math
import random
import zlib
from pathlib import Path

from .supply_config import SupplyConfig
from .supply_dispatch import POLICIES, CandidateFacts, score as dispatch_score
from .supply_entities import (SupplyMotion, SupplyOrder, SupplyRequest, SupplyStation,
                              SupplyTransport, SupplyVehicle)
from .supply_layout import SupplyLayout
from .supply_astar import TimeAwareAStar

EPS = 1e-9
MODEL_VERSION_V01 = "supply_v01_orders_consumption_replenishment"
MODEL_VERSION_V02 = "supply_v02_warehouse_slots_and_grid"
MODEL_VERSION_V03 = "supply_v03_fleet_reservation"
MODEL_VERSION_V05 = "supply_v05_metrics_and_baselines"
MODEL_VERSION_V06 = "supply_v06_energy_charging_faults"


class SupplySimulator:
    def __init__(self, config: SupplyConfig):
        # 冻结配置含字典；复制一次，防止外部修改正在运行的物料/时间参数。
        self.config = SupplyConfig.from_dict(config.to_dict())
        self.layout = SupplyLayout(self.config)
        self.intersection_cells = {tuple(c) for c in getattr(self.config.grid, "intersection_cells", ())}
        self.intersection_locks: dict[tuple[int, int], list] = {}
        # V15：可选的改进A*规划器（时间代价，含转向惩罚与动力学约束）
        self.planner = (TimeAwareAStar(self.layout, self.config.vehicle.speed_m_s)
                        if getattr(self.config, "path_planner", "uniform") == "astar" else None)
        self.products = {p.product_id: p for p in self.config.products}
        self.order_rank = {o.order_id: i for i, o in enumerate(self.config.orders)}
        self.reset()

    def reset(self) -> None:
        cfg = self.config
        mids = [m.material_id for m in cfg.materials]
        self.time_s = 0.0
        self.warehouse_inventory = {m: cfg.warehouse.initial_inventory.get(m, 0) for m in mids}
        self.warehouse_reserved = {m: 0 for m in mids}
        self.warehouse_slots = {
            slot.slot_id: {
                "position": tuple(slot.position),
                "capacity_pieces": slot.capacity_pieces,
                "on_hand": {m: slot.initial_inventory.get(m, 0) for m in mids},
                "reserved_out": {m: 0 for m in mids},
            }
            for slot in cfg.warehouse.slots
        }
        self.has_warehouse_slots = bool(self.warehouse_slots)
        self.issued_to_processing = {m: 0 for m in mids}
        self.received_inventory = {m: 0 for m in mids}
        self.stations = {s.station_id: SupplyStation(s, dict(s.initial_inventory),
                        {m: 0 for m in s.inventory_capacity}) for s in cfg.stations}
        self.material_weights = {m.material_id: m.weight_kg for m in cfg.materials}
        self.material_bins = {m.material_id: max(1, m.bin_pieces) for m in cfg.materials}
        self.service_rng = random.Random(zlib.crc32(cfg.scenario_name.encode("utf-8")))
        for s in self.stations.values():
            for m in s.spec.inventory_capacity:
                s.inventory.setdefault(m, 0)
            if s.spec.produces:
                s.output[s.spec.produces] = 0
                s.output_reserved[s.spec.produces] = 0
        # V13：半成品物料 -> 产出它的工位；补货时从该工位产出缓存取
        # V16：同一道工序可能有多台设备产同一种半成品，来源是"候选设备集合"
        self.wip_sources: dict[str, list[str]] = {}
        for station_spec in cfg.stations:
            if station_spec.produces:
                self.wip_sources.setdefault(station_spec.produces, []).append(station_spec.station_id)
        # 初态已有的半成品也算"已产出"，否则守恒校验在 t=0 就不成立
        self.wip_produced = {m: sum(st.inventory.get(m, 0) for st in self.stations.values())
                             for m in self.wip_sources}
        self.orders = {o.order_id: SupplyOrder(o) for o in cfg.orders}
        vehicle_specs = cfg.vehicles or (cfg.vehicle,)
        self.fleet_mode = bool(cfg.vehicles)
        # V05：版本号只由能力决定，不再出现“多车却写单AMR”的分支错位。
        if self.fleet_mode and (cfg.battery is not None or (cfg.faults and cfg.faults.enabled)):
            self.model_version = MODEL_VERSION_V06
        elif self.fleet_mode:
            self.model_version = MODEL_VERSION_V05
        elif self.has_warehouse_slots:
            self.model_version = MODEL_VERSION_V02
        else:
            self.model_version = MODEL_VERSION_V01
        self.vehicles = {
            spec.vehicle_id: SupplyVehicle(spec.home_position)
            for spec in vehicle_specs
        }
        # 单车旧接口仍保留；V03内部通过vehicles字典访问每台AMR。
        self.vehicle = self.vehicles[vehicle_specs[0].vehicle_id]
        self.vehicle_specs = {spec.vehicle_id: spec for spec in vehicle_specs}
        self.battery = cfg.battery
        self.faults = cfg.faults
        self.machine_faults = getattr(cfg, "machine_faults", None)
        self.machine_fault_rng = random.Random(self.machine_faults.seed if self.machine_faults else 0)
        self.machine_fault_count = 0
        self.chargers = {
            charger.charger_id: {"spec": charger, "position": tuple(charger.position), "vehicle_id": None}
            for charger in cfg.chargers
        }
        if self.battery is not None:
            for vehicle in self.vehicles.values():
                vehicle.energy_wh = self.battery.capacity_wh
        self.energy_traction_wh = 0.0
        self.energy_idle_wh = 0.0
        self.energy_from_grid_wh = 0.0
        self.charge_queue_wait_s = 0.0
        self.starvation_during_fault_s = 0.0
        self.recovery_time_total_s = 0.0
        self.recovery_count = 0
        self.stranded_events = 0
        self.energy_depleted_events = 0
        self.cargo_fault_count = 0
        self.fault_rng = random.Random(cfg.faults.seed if cfg.faults else 0)
        self.traffic_reservations: list[dict] = []
        self.rolling_reservations: dict[str, dict] = {}
        self.reservations_created = 0
        self.reservations_pruned = 0
        self.rolling_wait_s = 0.0
        self.loading_since: dict[int, float] = {}
        self.rolling_blocked: dict[str, tuple] = {}
        self.rolling_yield_until: dict[str, float] = {}
        self.head_on_resolutions = 0
        self.dispatch_calls = 0
        self.candidates_evaluated = 0
        # V07：RL 每个决策步可切换派单规则；None 表示用配置里的固定规则。
        self.dynamic_policy: str | None = None
        # V09：学习型权重（urgency/coverage/distance/age/priority），None 表示用规则
        self.dynamic_weights: dict | None = None
        # V34：注意力策略钩子——给定候选列表返回选中的下标
        self.candidate_chooser = None
        self.oracle_mode = False
        self.oracle_rules = ("npr", "mtt", "lit", "mup", "mpp",
                             "earliest_need", "feed_starved")
        self.oracle_rule_counts = {}
        self.vehicle_task_counts: dict[str, int] = {}
        self.policy_chooser = None
        self.task_rule_chooser = None
        self.task_vehicle_chooser = None
        self.rl_decisions = {}
        self.rl_outcomes = {}
        self.last_candidates: list = []
        # V09 诊断：每次派单的候选数分布，以及不同规则是否选出不同(需求,车)
        self.dispatch_candidate_hist = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
        self.rule_disagreement_calls = 0
        self.rule_decision_calls = 0
        self.requests: dict[int, SupplyRequest] = {}
        self.tasks: dict[int, SupplyTransport] = {}
        self.events: list[dict] = []
        self.timeline: list[dict] = []
        self._queue: list[tuple[float, int, str, object]] = []
        self._queue_sequence = 0
        self._received_ids: set[str] = set()
        self._warehouse_areas = {m: 0.0 for m in mids}
        self._warehouse_slot_occupied_area = 0.0
        self._warehouse_slot_capacity_area = 0.0
        self._station_areas = {(s.station_id, m): 0.0 for s in cfg.stations for m in s.inventory_capacity}
        self._request_wait_area = 0.0
        self._stock_wait_area = 0.0
        self.plant_any_starvation_s = 0.0
        for o in cfg.orders:
            self._schedule(o.release_time_s, "order_release", o.order_id)
        for receipt in cfg.inbound_receipts:
            self._schedule(receipt.arrival_time_s, "warehouse_receipt", receipt)
        if self.faults and self.faults.enabled:
            for vehicle_id in sorted(self.vehicles):
                self._schedule_next_fault(vehicle_id)
        if self.machine_faults and self.machine_faults.enabled:
            for station_id in sorted(self.stations):
                self._schedule_next_machine_fault(station_id)
        self._log("simulation_started", model_version=self.model_version, scenario=cfg.scenario_name,
                  dispatch_policy=cfg.effective_dispatch_policy,
                  order_aging_per_s=cfg.order_aging_per_s,
                  battery_wh=(self.battery.capacity_wh if self.battery else None),
                  faults_enabled=bool(self.faults and self.faults.enabled),
                  warehouse_slot_count=len(self.warehouse_slots), vehicle_count=len(self.vehicles))
        self._drain_current_time()
        self.check_invariants()
        self._record_snapshot()

    @property
    def done(self) -> bool:
        return self.time_s >= self.config.horizon_s

    def _slot_available(self, slot_id: str, material_id: str) -> int:
        slot = self.warehouse_slots[slot_id]
        return slot["on_hand"][material_id] - slot["reserved_out"][material_id]

    def _slot_used(self, slot_id: str) -> int:
        slot = self.warehouse_slots[slot_id]
        return sum(slot["on_hand"].values())

    def _slot_capacity_free(self, slot_id: str) -> int:
        # 预留出库仍占据货位实体容量，入库不能越过这个上限。
        slot = self.warehouse_slots[slot_id]
        return slot["capacity_pieces"] - self._slot_used(slot_id)

    @property
    def warehouse_slot_inventory(self) -> dict[str, dict[str, int]]:
        """货位级实物库存只读视图，便于实验脚本直接检查。"""
        return {slot_id: dict(slot["on_hand"]) for slot_id, slot in self.warehouse_slots.items()}

    @property
    def warehouse_slot_reserved(self) -> dict[str, dict[str, int]]:
        """货位级出库预留只读视图。"""
        return {slot_id: dict(slot["reserved_out"]) for slot_id, slot in self.warehouse_slots.items()}

    def _select_source_slot(self, request: SupplyRequest, required: int,
                            vehicle_position=None) -> tuple[str, int] | None:
        """选择本次取料货位：优先能一次满足载荷的最近货位，否则取可用量最多且最近的货位。"""
        vehicle_position = tuple(vehicle_position or self.vehicle.position)
        candidates = []
        for slot_id, slot in self.warehouse_slots.items():
            available = self._slot_available(slot_id, request.material_id)
            if available <= 0:
                continue
            distance = self.layout.distance_m(vehicle_position, slot["position"])
            candidates.append((slot_id, available, distance))
        if not candidates:
            return None
        whole = [item for item in candidates if item[1] >= required]
        if whole:
            slot_id, available, _ = min(whole, key=lambda item: (item[2], item[0]))
            return slot_id, min(required, available)
        slot_id, available, _ = min(candidates, key=lambda item: (-item[1], item[2], item[0]))
        return slot_id, min(required, available)

    @staticmethod
    def _edge_key(a, b):
        return tuple(sorted((tuple(a), tuple(b))))

    def _route_intervals(self, path, start_time_s: float, vehicle_id: str,
                         terminal_hold_s: float = 0.0, durations=None) -> dict:
        """把栅格路线离散成节点/边时间窗，供V03预约检查（V15支持逐段耗时）。"""
        spec = self.vehicle_specs[vehicle_id]
        step = self.config.grid.cell_size_m / spec.speed_m_s
        if durations is None:
            durations = (step,) * max(0, len(path) - 1)
        nodes = []
        edges = []
        offset = 0.0
        for index, node in enumerate(path):
            begin = start_time_s + offset
            if index < len(path) - 1:
                end = begin + durations[index]
            else:
                end = begin + terminal_hold_s + EPS
            if tuple(node) in self.intersection_cells:
                end += self.config.intersection_hold_s
            nodes.append((tuple(node), begin, end))
            if index < len(path) - 1:
                edges.append((self._edge_key(node, path[index + 1]), begin, begin + durations[index]))
                offset += durations[index]
        return {"vehicle_id": vehicle_id, "start_time_s": start_time_s,
                "end_time_s": start_time_s + sum(durations) + terminal_hold_s,
                "nodes": nodes, "edges": edges, "path": tuple(path)}

    def _reservation_conflicts(self, reservation: dict, vehicle_id: str) -> list[dict]:
        conflicts = []
        for other in self.traffic_reservations:
            if other["vehicle_id"] == vehicle_id:
                continue
            node_conflict = any(
                a_node == b_node and max(a_start, b_start) < min(a_end, b_end) - EPS
                for a_node, a_start, a_end in reservation["nodes"]
                for b_node, b_start, b_end in other["nodes"])
            edge_conflict = any(
                a_edge == b_edge and max(a_start, b_start) < min(a_end, b_end) - EPS
                for a_edge, a_start, a_end in reservation["edges"]
                for b_edge, b_start, b_end in other["edges"])
            if node_conflict or edge_conflict:
                conflicts.append(other)
        return conflicts

    def _earliest_traffic_start(self, path, requested_start_s: float, vehicle_id: str,
                                terminal_hold_s: float = 0.0, durations=None) -> float:
        start = max(self.time_s, requested_start_s)
        last_end = start
        for _ in range(1000):
            reservation = self._route_intervals(path, start, vehicle_id, terminal_hold_s, durations)
            conflicts = self._reservation_conflicts(reservation, vehicle_id)
            if not conflicts:
                return start
            last_end = max(item["end_time_s"] for item in conflicts)
            start = max(last_end, start) + 1e-6
        return last_end + 1e-6

    def _plan_leg(self, start, goal):
        """V15：返回 (路径, 逐段耗时)。未启用A*时耗时为空，沿用等速。"""
        if self.planner is None:
            return self.layout.path(start, goal), None
        result = self.planner.plan(start, goal)
        return result.path, result.durations

    def _service_jitter(self, spec) -> float:
        jitter = getattr(spec, "service_jitter_s", 0.0)
        return self.service_rng.uniform(0.0, jitter) if jitter > 0 else 0.0

    def _leg_time(self, path, spec, durations) -> float:
        if durations is None:
            return (len(path) - 1) * self.config.grid.cell_size_m / spec.speed_m_s
        return float(sum(durations))

    def _estimate_fleet_route(self, vehicle_id: str, source_position, station_position) -> dict:
        vehicle = self.vehicles[vehicle_id]
        spec = self.vehicle_specs[vehicle_id]
        cell = self.config.grid.cell_size_m
        if getattr(self.config, "fast_dispatch_estimate", False):
            speed = max(1e-6, spec.speed_m_s)
            first_distance = (abs(vehicle.position[0] - source_position[0])
                              + abs(vehicle.position[1] - source_position[1])) * cell
            second_distance = (abs(source_position[0] - station_position[0])
                               + abs(source_position[1] - station_position[1])) * cell
            completion = (self.time_s + (first_distance + second_distance) / speed
                          + spec.pickup_time_s + spec.dropoff_time_s)
            return {"first_path": [tuple(vehicle.position), tuple(source_position)],
                    "second_path": [tuple(source_position), tuple(station_position)],
                    "first_start_s": self.time_s, "second_start_s": self.time_s,
                    "completion_s": completion,
                    "distance_m": first_distance + second_distance,
                    "traffic_delay_s": 0.0}
        first_path, first_durations = self._plan_leg(vehicle.position, source_position)
        first_distance = (len(first_path) - 1) * cell
        first_start = self._earliest_traffic_start(first_path, self.time_s, vehicle_id,
                                                   spec.pickup_time_s, first_durations)
        first_end = first_start + self._leg_time(first_path, spec, first_durations)
        first_reservation = self._route_intervals(first_path, first_start, vehicle_id,
                                                  spec.pickup_time_s, first_durations)
        self.traffic_reservations.append(first_reservation)
        try:
            second_path, second_durations = self._plan_leg(source_position, station_position)
            second_distance = (len(second_path) - 1) * self.config.grid.cell_size_m
            second_start = self._earliest_traffic_start(
                second_path, first_end + spec.pickup_time_s, vehicle_id, spec.dropoff_time_s,
                second_durations)
        finally:
            self.traffic_reservations.pop()
        second_end = second_start + self._leg_time(second_path, spec, second_durations)
        return {"first_path": first_path, "second_path": second_path,
                "first_start_s": first_start, "second_start_s": second_start,
                "completion_s": second_end + spec.dropoff_time_s,
                "distance_m": first_distance + second_distance,
                "traffic_delay_s": max(0.0, first_start - self.time_s)
                                    + max(0.0, second_start - (first_end + spec.pickup_time_s))}

    def _log(self, event: str, **data) -> None:
        self.events.append({"sequence": len(self.events), "time_s": self.time_s, "event": event, **data})

    def _schedule(self, time_s: float, kind: str, payload) -> None:
        if not math.isfinite(time_s) or time_s < self.time_s:
            raise AssertionError("事件不得安排到过去或非有限时刻")
        self._queue_sequence += 1
        heapq.heappush(self._queue, (float(time_s), self._queue_sequence, kind, payload))

    def _effective_order_priority(self, order: SupplyOrder) -> float:
        """V05：优先级 = 基础优先级 + 急单加成 + 普通单等待老化。

        老化只作用于普通单：急单在释放时拿到固定加成（不再随时间长大），
        普通单每等一秒就追近一点，因此等待超过 (急单加成/老化率) 秒后
        必然排在任何一个新到急单之前——这就是"普通单不永久饥饿"的保证。
        默认 aging=0、boost=1e6 时与V04的 (-urgent, -priority) 排序完全等价。
        """
        waited = max(0.0, self.time_s - order.spec.release_time_s)
        bonus = self.config.urgent_priority_boost if order.spec.urgent else 0.0
        aging = 0.0 if order.spec.urgent else self.config.order_aging_per_s * waited
        return order.spec.priority + bonus + aging

    def _station_orders(self, station_id: str) -> list[SupplyOrder]:
        # 只看已公布订单。未来配置中的订单不参与生产或补货；急单/优先级只影响已释放队列。
        return sorted((o for o in self.orders.values() if o.released and o.spec.station_id == station_id
                       and o.started_units < o.spec.quantity),
                      key=lambda o: (-self._effective_order_priority(o),
                                     o.spec.release_time_s, self.order_rank[o.spec.order_id]))

    def _remaining_material_need(self, station_id: str, material_id: str) -> int:
        if self.config.material_gated_release and material_id in self.wip_sources:
            orders = [o for o in self.orders.values()
                      if o.spec.station_id == station_id and o.started_units < o.spec.quantity]
        else:
            orders = self._station_orders(station_id)
        return sum((o.spec.quantity - o.started_units)
                   * self.products[o.spec.product_id].material_requirements.get(material_id, 0)
                   for o in orders)

    def _nominal_need_time(self, station: SupplyStation, material_id: str, covered_units: int) -> float:
        """给定FIFO工作队列中，新补货的第一件名义需要时刻；不是精确预测器。

        covered_units含已有库存及已承诺补货。按无新增缺料/故障的加工时间估计，
        不能把当前实际停机导致的消耗率0解释为没有需求。
        """
        cursor = station.finishes_at_s if station.current_order_id is not None else self.time_s
        stock = covered_units
        for order in self._station_orders(station.spec.station_id):
            count = order.spec.quantity - order.started_units
            consumption = self.products[order.spec.product_id].material_requirements.get(material_id, 0)
            duration = station.spec.processing_times_s[order.spec.product_id]
            if consumption:
                covered_pieces = stock // consumption
                if covered_pieces < count:
                    return cursor + covered_pieces * duration
                stock -= count * consumption
            cursor += count * duration
        return cursor

    def _set_station_state(self, station: SupplyStation, state: str, missing=()) -> None:
        missing = tuple(sorted(missing))
        if state == "waiting_material":
            station.waiting_in_transit = any(station.reserved_in.get(mid, 0) > 0 for mid in missing)
            station.waiting_on_wip = any(mid in self.wip_sources for mid in missing)
        if station.state != state or station.missing_materials != missing:
            self._log("station_state_changed", station_id=station.spec.station_id,
                      previous_state=station.state, state=state, missing_materials=list(missing))
            station.state, station.missing_materials = state, missing

    def _start_production(self, *, allow_start: bool = True) -> None:
        for station in self.stations.values():
            if station.faulted_until_s is not None:
                self._set_station_state(station, "faulted")
                continue
            if station.current_order_id is not None:
                continue
            candidates = self._station_orders(station.spec.station_id)
            if not candidates:
                self._set_station_state(station, "idle_no_order")
                continue
            order = candidates[0]
            product = self.products[order.spec.product_id]
            # V13：产出缓存满了就先停产，等下游取走（流水线节拍）
            if station.spec.produces and station.output.get(station.spec.produces, 0) >= station.spec.output_capacity:
                self._set_station_state(station, "output_full")
                continue
            missing = [m for m, q in product.material_requirements.items() if station.inventory[m] < q]
            if missing:
                self._set_station_state(station, "waiting_material", missing)
                continue
            if not station.has_started and self.config.start_min_wip > 1:
                wip_needs = [m for m in product.material_requirements if m.startswith("wip_")]
                if wip_needs and any(station.inventory[m] < self.config.start_min_wip
                                     for m in wip_needs):
                    self._set_station_state(station, "waiting_material", wip_needs)
                    continue
            if not allow_start:
                self._set_station_state(station, "ready_at_horizon")
                continue
            for mid, quantity in product.material_requirements.items():
                station.inventory[mid] -= quantity
                self.issued_to_processing[mid] += quantity
            order.started_units += 1
            station.has_started = True
            station.current_order_id = order.spec.order_id
            duration = station.spec.processing_times_s[order.spec.product_id]
            station.finishes_at_s = self.time_s + duration
            self._set_station_state(station, "processing")
            self._log("production_started", station_id=station.spec.station_id, order_id=order.spec.order_id,
                      product_id=product.product_id, unit_index=order.started_units,
                      materials_issued=dict(product.material_requirements), processing_time_s=duration,
                      finishes_at_s=station.finishes_at_s)
            self._schedule(station.finishes_at_s, "production_complete", station.spec.station_id)

    def _generate_replenishment(self) -> None:
        for station in self.stations.values():
            sid = station.spec.station_id
            for mid in station.spec.inventory_capacity:
                outstanding = station.reserved_in[mid]
                inventory_position = station.inventory[mid] + outstanding
                remaining = self._remaining_material_need(sid, mid)
                is_wip = mid in self.wip_sources
                batch = self.config.wip_batch
                forced = False
                max_req = 0
                if not is_wip:
                    max_req = max(
                        (self.products[o.spec.product_id].material_requirements.get(mid, 0)
                         for o in self.orders.values()
                         if o.spec.station_id == sid and o.started_units < o.spec.quantity),
                        default=0)
                    forced = inventory_position < max_req
                if not forced and inventory_position > station.spec.reorder_points[mid]:
                    continue
                if not forced and not (is_wip and batch > 0) and remaining <= inventory_position:
                    continue
                if is_wip and batch > 0:
                    # V46：上游有货才合批，否则退回逐件，避免锁死 WIP
                    capacity_left = station.spec.inventory_capacity[mid] - inventory_position
                    if capacity_left <= 0 or remaining <= inventory_position:
                        continue
                    upstream = sum(self.stations[pid].output.get(mid, 0)
                                   - self.stations[pid].output_reserved.get(mid, 0)
                                   for pid in self.wip_sources.get(mid, []))
                    if upstream >= batch:
                        quantity = min(batch, remaining - inventory_position,
                                       station.spec.target_stocks[mid] - inventory_position,
                                       capacity_left)
                    else:
                        quantity = min(1, remaining - inventory_position, capacity_left)
                else:
                    # 支持尾单不足一载；V01按件计量，不假装有整箱齐套约束。
                    if is_wip and getattr(self.config, "wip_buffer_target", False):
                        quantity = min(station.spec.target_stocks[mid] - inventory_position,
                                       station.spec.inventory_capacity[mid] - inventory_position)
                    else:
                        need = max_req if forced else remaining
                        quantity = min(station.spec.target_stocks[mid] - inventory_position,
                                       need - inventory_position,
                                       station.spec.inventory_capacity[mid] - inventory_position)
                bin_pieces = self.material_bins.get(mid, 1)
                if bin_pieces > 1 and quantity > 0:
                    # V17：补货按整箱向上取整，但不超过缓存剩余容量
                    capacity_left = station.spec.inventory_capacity[mid] - inventory_position
                    quantity = ((quantity + bin_pieces - 1) // bin_pieces) * bin_pieces
                    if quantity > capacity_left:
                        quantity = (capacity_left // bin_pieces) * bin_pieces
                if quantity <= 0:
                    continue
                rid = len(self.requests)
                # 需求紧迫度取“该工位消耗此物料且尚未开工的订单”里最高的一个。
                backers = [o for o in self._station_orders(sid)
                           if self.products[o.spec.product_id].material_requirements.get(mid, 0) > 0]
                wip_upstream = self.wip_sources.get(mid)
                request = SupplyRequest(rid, sid, mid, quantity, self.time_s,
                                        self._nominal_need_time(station, mid, inventory_position),
                                        stockout_at_s=self._nominal_need_time(
                                            station, mid, station.inventory[mid]),
                                        priority=max((o.spec.priority for o in backers), default=0),
                                        urgent=any(o.spec.urgent for o in backers),
                                        source_kind=("station" if wip_upstream else "slot"),
                                        source_station_id=None)
                self.requests[rid] = request
                station.reserved_in[mid] += quantity
                if station.state == "waiting_material":
                    station.waiting_in_transit = True
                self._log("replenishment_requested", request_id=rid, station_id=sid, material_id=mid,
                          quantity=quantity, on_hand=station.inventory[mid],
                          outstanding_before=outstanding, inventory_position_before=inventory_position,
                          need_by_s=request.need_by_s, stockout_at_s=request.stockout_at_s,
                          priority=request.priority, urgent=request.urgent)

    def _refresh_stock_wait(self) -> None:
        for request in self.requests.values():
            if request.source_kind == "station":
                available = sum(
                    self.stations[sid].output.get(request.material_id, 0)
                    - self.stations[sid].output_reserved.get(request.material_id, 0)
                    for sid in self.wip_sources.get(request.material_id, []))
                available = max(0, available)
            else:
                available = sum(slot["on_hand"].get(request.material_id, 0)
                                - slot["reserved_out"].get(request.material_id, 0)
                                for slot in self.warehouse_slots.values())
                available = max(0, available)
            waiting = request.unallocated > 0 and available == 0
            if waiting != request.waiting_stock:
                request.waiting_stock = waiting
                self._log("request_stock_wait_changed", request_id=request.request_id,
                          waiting_stock=waiting, unallocated_quantity=request.unallocated)

    def _start_move(self, destination, state: str, arrival_event: str) -> None:
        vehicle = self.vehicle
        path = self.layout.path(vehicle.position, destination)
        vehicle.state = state
        vehicle.motion = SupplyMotion(path)
        distance = (len(path) - 1) * self.config.grid.cell_size_m
        self._log("vehicle_leg_started", task_id=vehicle.task_id, state=state,
                  path=[list(p) for p in path], distance_m=distance)
        self._schedule(self.time_s + distance / self.config.vehicle.speed_m_s, arrival_event, vehicle.task_id)

    def _start_move_fleet(self, vehicle_id: str, destination, state: str, arrival_event: str,
                          path=None) -> None:
        vehicle = self.vehicles[vehicle_id]
        spec = self.vehicle_specs[vehicle_id]
        if path is None:
            path, durations = self._plan_leg(vehicle.position, destination)
        else:
            durations = None
        distance = (len(path) - 1) * self.config.grid.cell_size_m
        service_duration = spec.pickup_time_s if state == "to_pickup" else spec.dropoff_time_s
        window = int(getattr(self.config, "reservation_window_cells", 0) or 0)
        if window and len(path) - 1 > window:
            prefix = path[:window + 1]
            prefix_durations = durations[:window] if durations else None
            start_time = self._earliest_traffic_start(prefix, self.time_s, vehicle_id,
                                                      0.0, prefix_durations)
            reservation = self._route_intervals(prefix, start_time, vehicle_id, 0.0,
                                                prefix_durations)
            self.traffic_reservations.append(reservation)
            self.rolling_reservations[vehicle_id] = {
                "path": tuple(path), "durations": durations, "start_time": start_time,
                "reserved_index": window, "reservation": reservation,
                "terminal_hold": service_duration}
        else:
            start_time = self._earliest_traffic_start(path, self.time_s, vehicle_id,
                                                      service_duration, durations)
            reservation = self._route_intervals(path, start_time, vehicle_id,
                                                service_duration, durations)
            self.traffic_reservations.append(reservation)
        self.reservations_created += 1
        vehicle.motion = None
        vehicle.state = "waiting_traffic" if start_time > self.time_s + EPS else state
        self._log("traffic_route_reserved", vehicle_id=vehicle_id, task_id=vehicle.task_id,
                  state=state, requested_start_s=self.time_s, reserved_start_s=start_time,
                  wait_s=max(0.0, start_time - self.time_s), path=[list(p) for p in path],
                  distance_m=distance)
        travel_time = self._leg_time(path, spec, durations)
        self._schedule(start_time, "move_departure",
                       (vehicle_id, vehicle.task_id, tuple(path), state, arrival_event, travel_time))

    # ------------------------------------------------------------------ #
    # V06：电量、充电与故障
    # ------------------------------------------------------------------ #
    def _soc_pct(self, vehicle: SupplyVehicle) -> float:
        if self.battery is None or self.battery.capacity_wh <= 0:
            return 100.0
        return 100.0 * vehicle.energy_wh / self.battery.capacity_wh

    def _next_fault_delay(self) -> float:
        if self.faults.mtbf_max_s:
            return self.fault_rng.uniform(self.faults.mtbf_min_s, self.faults.mtbf_max_s)
        return self.fault_rng.expovariate(1.0 / self.faults.mtbf_s)

    def _schedule_next_fault(self, vehicle_id: str) -> None:
        if self.faults and self.faults.enabled:
            self._schedule(self.time_s + self._next_fault_delay(), "vehicle_fault", vehicle_id)

    # ------------------------------------------------------------------ #
    # V17：加工设备故障
    # ------------------------------------------------------------------ #
    def _schedule_next_machine_fault(self, station_id: str) -> None:
        if self.machine_faults and self.machine_faults.enabled:
            if self.machine_faults.mtbf_max_s:
                delay = self.machine_fault_rng.uniform(self.machine_faults.mtbf_min_s,
                                                       self.machine_faults.mtbf_max_s)
            else:
                delay = self.machine_fault_rng.expovariate(1.0 / self.machine_faults.mtbf_s)
            self._schedule(self.time_s + delay, "station_fault", station_id)

    @staticmethod
    def _sample_repair(spec, rng) -> float:
        """按配置采样修复时长：lognormal 或 normal（可截断）。"""
        if spec.repair_dist == "normal":
            value = rng.normalvariate(spec.mttr_mean_s, spec.mttr_sigma)
        else:
            value = rng.lognormvariate(
                math.log(spec.mttr_mean_s) - 0.5 * spec.mttr_sigma ** 2, spec.mttr_sigma)
        if spec.mttr_max_s:
            value = min(max(value, spec.mttr_min_s), spec.mttr_max_s)
        return max(0.0, value)

    def _handle_station_fault(self, station_id: str) -> None:
        station = self.stations[station_id]
        if station.faulted_until_s is not None:
            return
        faults = self.machine_faults
        delay = self._sample_repair(faults, self.machine_fault_rng)
        station.fault_count += 1
        station.fault_started_s = self.time_s
        station.faulted_until_s = self.time_s + delay
        if station.current_order_id is not None and station.finishes_at_s is not None:
            station.paused_remaining_s = max(0.0, station.finishes_at_s - self.time_s)
        self.machine_fault_count += 1
        self._set_station_state(station, "faulted")
        self._log("station_fault", station_id=station_id, repair_s=delay,
                  paused_remaining_s=station.paused_remaining_s)
        self._schedule(station.faulted_until_s, "station_repaired", station_id)

    def _handle_station_repaired(self, station_id: str) -> None:
        station = self.stations[station_id]
        if station.faulted_until_s is None:
            return
        if station.fault_started_s is not None:
            station.fault_started_s = None
        station.faulted_until_s = None
        remaining = station.paused_remaining_s
        station.paused_remaining_s = None
        self._log("station_repaired", station_id=station_id,
                  fault_count=station.fault_count,
                  remaining_process_s=remaining)
        if remaining is not None and station.current_order_id is not None:
            station.finishes_at_s = self.time_s + remaining
            self._set_station_state(station, "processing")
            # 完工事件已由故障期间的 production_complete 顺延，这里不再重复安排
        elif station.current_order_id is not None:
            self._set_station_state(station, "processing")
        else:
            self._set_station_state(station, "idle_no_order")
        self._schedule_next_machine_fault(station_id)

    def _free_charger(self, position=None) -> str | None:
        candidates = [charger_id for charger_id in sorted(self.chargers)
                      if self.chargers[charger_id]["vehicle_id"] is None]
        if not candidates:
            return None
        if position is None:
            return candidates[0]
        return min(candidates, key=lambda cid: (
            abs(self.chargers[cid]["position"][0] - position[0])
            + abs(self.chargers[cid]["position"][1] - position[1])))

    def _charge_energy_needed(self, vehicle: SupplyVehicle) -> float:
        target = self.battery.capacity_wh * self.battery.charge_target_pct / 100.0
        return max(0.0, target - vehicle.energy_wh)

    def _charge_duration(self, energy_wh: float, charger_id: str) -> float:
        spec = self.chargers[charger_id]["spec"]
        return energy_wh / (spec.power_w * spec.efficiency) * 3600.0

    def _try_charge(self) -> None:
        """空闲且电量低于机会充电阈值时，按 SOC 从低到高去最近空闲充电位。"""
        if self.battery is None:
            return
        idle = [vehicle_id for vehicle_id in self.vehicles
                if self.vehicles[vehicle_id].state == "idle"
                and self.vehicles[vehicle_id].task_id is None
                and self._soc_pct(self.vehicles[vehicle_id]) < self.battery.charge_threshold_pct]
        for vehicle_id in sorted(idle, key=lambda vid: self._soc_pct(self.vehicles[vid])):
            vehicle = self.vehicles[vehicle_id]
            charger_id = self._free_charger(vehicle.position)
            if charger_id is None:
                continue
            self._start_charge_move(vehicle_id, charger_id)

    def _start_charge_move(self, vehicle_id: str, charger_id: str) -> None:
        vehicle = self.vehicles[vehicle_id]
        charger = self.chargers[charger_id]
        path = self.layout.path(vehicle.position, charger["position"])
        distance = (len(path) - 1) * self.config.grid.cell_size_m
        start_time = self._earliest_traffic_start(path, self.time_s, vehicle_id, 0.0)
        reservation = self._route_intervals(path, start_time, vehicle_id, 0.0)
        self.traffic_reservations.append(reservation)
        self.reservations_created += 1
        charger["vehicle_id"] = vehicle_id
        vehicle.charger_id = charger_id
        vehicle.state = "waiting_traffic" if start_time > self.time_s + EPS else "to_charger"
        self._log("charge_dispatched", vehicle_id=vehicle_id, charger_id=charger_id,
                  soc_pct=self._soc_pct(vehicle), distance_m=distance,
                  wait_s=max(0.0, start_time - self.time_s))
        self._schedule(start_time, "charge_departure", (vehicle_id, charger_id, tuple(path)))

    def _handle_charge_departure(self, payload) -> None:
        vehicle_id, charger_id, path = payload
        vehicle = self.vehicles[vehicle_id]
        if vehicle.charger_id != charger_id or vehicle.state not in {"waiting_traffic", "to_charger"}:
            raise AssertionError("充电出发事件与车辆状态不一致")
        vehicle.state = "to_charger"
        vehicle.motion = SupplyMotion(tuple(path))
        distance = (len(path) - 1) * self.config.grid.cell_size_m
        self._schedule(self.time_s + distance / self.vehicle_specs[vehicle_id].speed_m_s,
                       "charge_arrived", (vehicle_id, charger_id))

    def _handle_charge_arrived(self, payload) -> None:
        vehicle_id, charger_id = payload
        vehicle = self.vehicles[vehicle_id]
        if vehicle.motion is not None:
            vehicle.position = vehicle.motion.path[-1]
            vehicle.motion = None
        if vehicle.charger_id != charger_id:
            # 旧事件或已改派：忽略，避免把车塞进别的充电位。
            self._log("stale_charge_arrival_ignored", vehicle_id=vehicle_id, charger_id=charger_id)
            return
        vehicle.state = "charging"
        vehicle.charge_sessions += 1
        self._log("charging_started", vehicle_id=vehicle_id, charger_id=charger_id,
                  soc_pct=self._soc_pct(vehicle))
        duration = self._charge_duration(self._charge_energy_needed(vehicle), charger_id)
        self._schedule(self.time_s + duration, "charge_complete", (vehicle_id, charger_id))

    def _handle_charge_complete(self, payload) -> None:
        vehicle_id, charger_id = payload
        vehicle = self.vehicles[vehicle_id]
        if vehicle.charger_id != charger_id:
            # 故障重排后可能留下一条旧的完成事件，忽略即可。
            self._log("stale_charge_event_ignored", vehicle_id=vehicle_id, charger_id=charger_id)
            return
        target = self.battery.capacity_wh * self.battery.charge_target_pct / 100.0
        vehicle.energy_wh = max(vehicle.energy_wh, min(target, self.battery.capacity_wh))
        self.chargers[charger_id]["vehicle_id"] = None
        vehicle.charger_id = None
        vehicle.charge_completed_sessions += 1
        vehicle.state = "idle"
        self._log("charging_completed", vehicle_id=vehicle_id, charger_id=charger_id,
                  soc_pct=self._soc_pct(vehicle))

    def _handle_vehicle_fault(self, vehicle_id: str) -> None:
        vehicle = self.vehicles[vehicle_id]
        if vehicle.state == "faulted":
            return
        # 论文口径：故障后原地停 20 s（模拟发现并推到临时缓冲区），再进入修复
        delay = 20.0 + self._sample_repair(self.faults, self.fault_rng)
        vehicle.fault_count += 1
        if vehicle.cargo_quantity:
            self.cargo_fault_count += 1
        vehicle.repair_started_s = self.time_s
        if vehicle.motion is not None:
            vehicle.paused_motion = vehicle.motion
            vehicle.motion = None
        vehicle.state = "faulted"
        vehicle.faulted_until_s = self.time_s + delay
        self._log("vehicle_fault", vehicle_id=vehicle_id, repair_s=delay,
                  had_cargo=bool(vehicle.cargo_quantity), task_id=vehicle.task_id,
                  soc_pct=self._soc_pct(vehicle) if self.battery else None)
        self._schedule(vehicle.faulted_until_s, "repair_complete", vehicle_id)

    def _handle_repair_complete(self, vehicle_id: str) -> None:
        vehicle = self.vehicles[vehicle_id]
        if vehicle.faulted_until_s is None:
            return
        if vehicle.repair_started_s is not None:
            vehicle.downtime_s += self.time_s - vehicle.repair_started_s
            vehicle.repair_started_s = None
        vehicle.faulted_until_s = None
        self._log("vehicle_repaired", vehicle_id=vehicle_id, had_cargo=bool(vehicle.cargo_quantity),
                  task_id=vehicle.task_id)
        if vehicle.paused_motion is not None:
            motion = vehicle.paused_motion
            vehicle.paused_motion = None
            vehicle.motion = motion
            remaining = ((len(motion.path) - 1) * self.config.grid.cell_size_m
                         - motion.travelled_m)
            speed = self.vehicle_specs[vehicle_id].speed_m_s
            if vehicle.task_id is None and vehicle.charger_id is not None:
                # 故障发生在去充电位的路上：恢复后继续驶向充电位。
                self._schedule(self.time_s + max(0.0, remaining / speed),
                               "charge_arrived", (vehicle_id, vehicle.charger_id))
                vehicle.state = "to_charger"
            else:
                event = "pickup_arrived" if vehicle.cargo_quantity == 0 else "dropoff_arrived"
                if vehicle.task_id is not None:
                    task = self.tasks.get(vehicle.task_id)
                    event = "dropoff_arrived" if (task and task.picked_at_s is not None) else "pickup_arrived"
                self._schedule(self.time_s + max(0.0, remaining / speed), event,
                               (vehicle_id, vehicle.task_id))
                vehicle.state = "to_pickup" if event == "pickup_arrived" else "to_dropoff"
        elif vehicle.charger_id is not None:
            vehicle.state = "charging"
            self._schedule(self.time_s + self._charge_duration(self._charge_energy_needed(vehicle),
                                                              vehicle.charger_id),
                           "charge_complete", (vehicle_id, vehicle.charger_id))
        else:
            vehicle.state = "idle"
        # 故障发生在上下料服务期间：没有恢复运动，需要重新执行当前任务
        if vehicle.task_id is not None and vehicle.state == "idle":
            task = self.tasks.get(vehicle.task_id)
            if task is not None:
                if vehicle.cargo_quantity:
                    self._start_move_fleet(
                        vehicle_id,
                        self.stations[task.station_id].spec.position,
                        "to_dropoff", "dropoff_arrived")
                else:
                    self._start_move_fleet(
                        vehicle_id, task.source_position, "to_pickup", "pickup_arrived")
        self._schedule_next_fault(vehicle_id)

    def _vehicle_can_dispatch(self, vehicle_id: str) -> bool:
        vehicle = self.vehicles[vehicle_id]
        if vehicle.state != "idle" or vehicle.task_id is not None:
            return False
        if vehicle.faulted_until_s is not None:
            return False
        if self.battery is not None and self._soc_pct(vehicle) < self.battery.reserve_pct:
            vehicle.low_battery_blocked += 1
            return False
        return True

    def _weighted_candidate_score(self, facts: CandidateFacts) -> float:
        """V09：用 5 维权重把五条规则揉成一个线性评分（越小越优先）。"""
        w = self.dynamic_weights or {}
        now = self.time_s
        urgency = (facts.need_by_s - now) / 300.0
        coverage = (facts.stockout_at_s - now) / 300.0
        distance = facts.distance_m / 30.0
        age = max(0.0, now - facts.created_at_s) / 120.0
        priority = (facts.priority + (10 if facts.urgent else 0)) / 20.0
        return (w.get("urgency", 1.0) * urgency
                + w.get("coverage", 0.0) * coverage
                + w.get("distance", 0.0) * distance
                - w.get("age", 0.0) * age
                - w.get("priority", 0.0) * priority)

    def _intersection_schedule(self, vehicle_id: str, source, goal, start_time: float,
                               priority: int):
        """按时间窗 + 优先级给路口排通行时刻，返回 (额外等待, 通行事件)。"""
        if not self.intersection_cells:
            return 0.0, []
        path = self.layout.path(tuple(source), tuple(goal))
        spec = self.vehicle_specs[vehicle_id]
        step = self.config.grid.cell_size_m / max(0.1, spec.speed_m_s)
        now = start_time
        wait = 0.0
        events = []
        for index, cell in enumerate(path):
            cell = tuple(cell)
            if cell in self.intersection_cells:
                axis = "h" if index > 0 and path[index - 1][1] == cell[1] else "v"
                conflicting = [end for (begin, end, other_axis, _p) in
                               self.intersection_locks.get(cell, [])
                               if other_axis != axis and end > now]
                if conflicting:
                    until = max(conflicting)
                    wait += until - now
                    now = until
                events.append((cell, now, axis, priority))
            now += step
        return wait, events

    def _commit_intersections(self, events) -> None:
        hold = float(getattr(self.config, "intersection_hold_s", 0.0))
        for cell, start, axis, priority in events:
            self.intersection_locks.setdefault(cell, []).append(
                (start, start + hold + 0.5, axis, priority))

    def _dispatch_fleet(self) -> None:
        """滚动式全局匹配：每轮同时考察所有可执行(需求,AMR)组合。"""
        self.dispatch_calls += 1
        # V36：把在途车辆位置作为软拥堵代价，供 A* 绕行
        self.layout.congestion = {
            tuple(vehicle.position): 1.0
            for vehicle in self.vehicles.values() if vehicle.state != "idle"}
        if self.policy_chooser is not None:
            self.dynamic_policy = self.policy_chooser()
        policy = self.dynamic_policy or self.config.effective_dispatch_policy
        while True:
            idle_ids = [vehicle_id for vehicle_id in self.vehicles
                        if self._vehicle_can_dispatch(vehicle_id)]
            if not idle_ids:
                return
            candidates = []
            for request in self.requests.values():
                source_options = []
                if request.source_kind == "station":
                    for producer_id in self.wip_sources.get(request.material_id, []):
                        producer = self.stations[producer_id]
                        stock = (producer.output.get(request.material_id, 0)
                                 - producer.output_reserved.get(request.material_id, 0))
                        if stock > 0:
                            source_options.append((producer_id, producer.spec.position, stock))
                    available = max((item[2] for item in source_options), default=0)
                else:
                    available = sum(slot["on_hand"].get(request.material_id, 0)
                                    - slot["reserved_out"].get(request.material_id, 0)
                                    for slot in self.warehouse_slots.values())
                    available = max(0, available)
                if available <= 0 or request.unallocated <= 0:
                    continue
                weight_kg = self.material_weights.get(request.material_id, 1.0)
                for vehicle_id in idle_ids:
                    spec = self.vehicle_specs[vehicle_id]
                    quantity = min(request.unallocated, available, spec.capacity_pieces)
                    if spec.capacity_kg > 0:
                        # V16：按额定载重折算件数（同一趟只装一种物料）
                        quantity = min(quantity, int(spec.capacity_kg // weight_kg))
                    bin_pieces = self.material_bins.get(request.material_id, 1)
                    if bin_pieces > 1:
                        # V17：整箱取放——只按整箱运输，不足一箱不派
                        bins = quantity // bin_pieces
                        if bins <= 0:
                            continue
                        quantity = bins * bin_pieces
                    if spec.capacity_bins > 0:
                        quantity = min(quantity, spec.capacity_bins * bin_pieces)
                    if quantity <= 0:
                        continue
                    source_slot_id = None
                    source_station_id = None
                    source_position = self.config.warehouse.position
                    if request.source_kind == "station":
                        # V16：多台设备都能产同一种半成品，选离车最近、且有货的那台
                        vehicle_position = self.vehicles[vehicle_id].position
                        best = min(source_options,
                                   key=lambda item: ((len(self.layout.path(vehicle_position, item[1])) - 1),
                                                     item[0]))
                        source_station_id, source_position, stock = best
                        quantity = min(quantity, stock)
                        if quantity <= 0:
                            continue
                    elif self.has_warehouse_slots:
                        selected = self._select_source_slot(
                            request, quantity, self.vehicles[vehicle_id].position)
                        if selected is None:
                            continue
                        source_slot_id, quantity = selected
                        source_position = self.warehouse_slots[source_slot_id]["position"]
                    station_position = self.stations[request.station_id].spec.position
                    estimate = self._estimate_fleet_route(vehicle_id, source_position, station_position)
                    if self.battery is not None:
                        # 保证跑完这趟仍高于绝对下限，否则不派给它（它会先去充电）。
                        need_wh = (estimate["distance_m"] * self.battery.energy_per_m_wh
                                   + self.battery.idle_power_w
                                   * max(0.0, estimate["completion_s"] - self.time_s) / 3600.0)
                        floor_wh = self.battery.capacity_wh * self.battery.reserve_pct / 100.0
                        if self.vehicles[vehicle_id].energy_wh - need_wh < floor_wh:
                            continue
                    priority = request.priority + (100 if request.urgent else 0)
                    int_wait, int_events = self._intersection_schedule(
                        vehicle_id, source_position, station_position, self.time_s, priority)
                    if int_wait > 0:
                        estimate["completion_s"] += int_wait
                        estimate["intersection_wait_s"] = int_wait
                    facts = CandidateFacts(
                        request_id=request.request_id,
                        created_at_s=request.created_at_s,
                        need_by_s=request.need_by_s,
                        # 旧数据没有耗尽时刻时退化为需要时刻，保证比较键仍然有序。
                        stockout_at_s=(request.stockout_at_s
                                       if request.stockout_at_s is not None else request.need_by_s),
                        vehicle_id=vehicle_id,
                        distance_m=estimate["distance_m"],
                        completion_s=estimate["completion_s"],
                        priority=request.priority,
                        urgent=request.urgent,
                        vehicle_task_count=self.vehicle_task_counts.get(vehicle_id, 0),
                        vehicle_idle_s=self.vehicles[vehicle_id].idle_time_s,
                        vehicle_utilization=(
                            self.vehicles[vehicle_id].busy_time_s
                            / max(1e-6, self.vehicles[vehicle_id].busy_time_s
                                  + self.vehicles[vehicle_id].idle_time_s)),
                        vehicle_energy_pct=(self._soc_pct(self.vehicles[vehicle_id])
                                            if self.battery is not None else 100.0),
                        is_wip=request.material_id.startswith("wip_"),
                        station_waiting=(self.stations[request.station_id].state == "waiting_material"),
                    )
                    score = (self._weighted_candidate_score(facts)
                             if self.dynamic_weights is not None
                             else dispatch_score(policy, facts, self.time_s))
                    self.candidates_evaluated += 1
                    candidates.append({"score": score, "facts": facts, "request": request,
                                       "vehicle_id": vehicle_id,
                                       "quantity": quantity, "source_slot_id": source_slot_id,
                                       "source_station_id": source_station_id,
                                       "source_position": source_position, "estimate": estimate,
                                       "intersection_events": int_events})
            if not candidates:
                return
            # V09 诊断：候选数分布 + 不同规则是否会选出不同的(需求,车)
            self.dispatch_candidate_hist[min(len(candidates), 5)] += 1
            if len(candidates) > 1:
                self.rule_decision_calls += 1
                picks = set()
                for rule in POLICIES:
                    best = min(candidates, key=lambda c: dispatch_score(rule, c["facts"], self.time_s))
                    picks.add((best["request"].request_id, best["vehicle_id"]))
                if len(picks) > 1:
                    self.rule_disagreement_calls += 1
            self.last_candidates = candidates
            if getattr(self, "oracle_mode", False):
                def _obj(item):
                    facts = item["facts"]
                    slack = facts.stockout_at_s - self.time_s
                    risk = max(0.0, 60.0 - slack)
                    return (facts.completion_s
                            + 2.0 * max(0.0, facts.completion_s - facts.need_by_s)
                            + 0.5 * risk)
                options = []
                for rule in self.oracle_rules:
                    picked = min(candidates, key=lambda c: dispatch_score(
                        rule, c["facts"], self.time_s))
                    options.append((_obj(picked), rule, picked))
                _, rule, candidate = min(options, key=lambda x: x[0])
                self.oracle_rule_counts[rule] = self.oracle_rule_counts.get(rule, 0) + 1
            elif self.task_vehicle_chooser is not None:
                groups = {}
                for item in candidates:
                    groups.setdefault(item["request"].request_id, []).append(item)
                picks = []
                for group in groups.values():
                    request = group[0]["request"]
                    facts = [item["facts"] for item in group]
                    index = self.task_vehicle_chooser(request, facts)
                    picks.append(group[index])
                candidate = min(picks, key=lambda item: item["facts"].need_by_s)
                self.rl_decisions[candidate["request"].request_id] = (
                    candidate["request"].need_by_s, candidate["facts"].distance_m, self.time_s)
            elif self.task_rule_chooser is not None:
                groups = {}
                for item in candidates:
                    groups.setdefault(item["request"].request_id, []).append(item)
                picks = []
                for group in groups.values():
                    rule = self.task_rule_chooser(group[0]["request"],
                                                 [item["facts"] for item in group])
                    picks.append(min(group, key=lambda item: dispatch_score(
                        rule, item["facts"], self.time_s)))
                candidate = min(picks, key=lambda item: (item["facts"].need_by_s,
                                                         item["facts"].completion_s))
            elif self.candidate_chooser is not None:
                chosen = self.candidate_chooser(candidates)
                candidate = candidates[chosen] if chosen is not None else min(
                    candidates, key=lambda item: item["score"])
            else:
                candidate = min(candidates, key=lambda item: item["score"])
            self._commit_intersections(candidate.get("intersection_events", []))
            request = candidate["request"]
            vehicle_id = candidate["vehicle_id"]
            quantity = candidate["quantity"]
            source_slot_id = candidate["source_slot_id"]
            source_station_id = candidate["source_station_id"]
            source_position = candidate["source_position"]
            tid = len(self.tasks)
            task = SupplyTransport(tid, request.request_id, request.material_id, quantity,
                                   request.station_id, self.time_s,
                                   source_slot_id=source_slot_id,
                                   source_station_id=source_station_id,
                                   source_position=source_position,
                                   vehicle_id=vehicle_id)
            self.tasks[tid] = task
            if request.source_kind == "station":
                upstream = self.stations[source_station_id]
                upstream.output_reserved[task.material_id] += quantity
            else:
                self.warehouse_reserved[task.material_id] += quantity
                if source_slot_id is not None:
                    self.warehouse_slots[source_slot_id]["reserved_out"][task.material_id] += quantity
            request.allocated_quantity += quantity
            if request.first_assigned_at_s is None:
                request.first_assigned_at_s = self.time_s
            vehicle = self.vehicles[vehicle_id]
            self.vehicle_task_counts[vehicle_id] = self.vehicle_task_counts.get(vehicle_id, 0) + 1
            vehicle.task_id = tid
            self._log("transport_assigned", task_id=tid, request_id=request.request_id,
                      vehicle_id=vehicle_id, material_id=task.material_id, quantity=quantity,
                      source_slot_id=source_slot_id, source_position=list(source_position),
                      dispatch_policy=policy,
                      assignment_score=(list(candidate["score"]) if isinstance(candidate["score"], (tuple, list)) else [candidate["score"]]),
                      estimated_completion_s=candidate["estimate"]["completion_s"],
                      traffic_delay_s=candidate["estimate"]["traffic_delay_s"],
                      warehouse_on_hand=self.warehouse_inventory[task.material_id],
                      warehouse_reserved=self.warehouse_reserved[task.material_id])
            self._start_move_fleet(vehicle_id, source_position, "to_pickup", "pickup_arrived")

    def _recover_stuck_loading(self) -> None:
        """看门狗：上下料服务事件丢失时强制完成任务，避免任务永久卡住。"""
        for vehicle_id, vehicle in self.vehicles.items():
            if vehicle.state != "loading" or vehicle.task_id is None:
                continue
            task = self.tasks.get(vehicle.task_id)
            if task is None or task.status != "loading":
                continue
            started = self.loading_since.get(task.task_id, self.time_s)
            if self.time_s - started < 300.0:
                continue
            try:
                self._handle_fleet_service_event("pickup_complete",
                                                 (vehicle_id, task.task_id))
            except AssertionError:
                # 预留已被破坏：取消任务、释放车辆与预留，让需求重新派单
                if self.time_s - started < 1200.0:
                    continue
                self._cancel_stuck_task(vehicle_id, task)

    def _cancel_stuck_task(self, vehicle_id: str, task) -> None:
        vehicle = self.vehicles[vehicle_id]
        task.status = "cancelled"
        vehicle.task_id = None
        vehicle.state = "idle"
        vehicle.motion = None
        request = self.requests.get(task.request_id)
        if request is not None:
            station = self.stations[request.station_id]
            station.reserved_in[request.material_id] = max(
                0, station.reserved_in[request.material_id] - task.quantity)
            request.unallocated += task.quantity
            request.waiting_stock = False
        if task.source_station_id is not None:
            upstream = self.stations[task.source_station_id]
            upstream.output_reserved[task.material_id] = max(
                0, upstream.output_reserved.get(task.material_id, 0) - task.quantity)
        elif task.source_slot_id is not None:
            slot = self.warehouse_slots[task.source_slot_id]
            slot["reserved_out"][task.material_id] = max(
                0, slot["reserved_out"].get(task.material_id, 0) - task.quantity)
        self._log("stuck_task_cancelled", vehicle_id=vehicle_id, task_id=task.task_id,
                  request_id=task.request_id, material_id=task.material_id)

    def _dispatch(self) -> None:
        self._recover_stuck_loading()
        if self.fleet_mode:
            self._dispatch_fleet()
            return
        if self.vehicle.state != "idle":
            return
        self.dispatch_calls += 1
        for request in self.requests.values():
            available = self.warehouse_inventory[request.material_id] - self.warehouse_reserved[request.material_id]
            quantity = min(request.unallocated, available, self.config.vehicle.capacity_pieces)
            if quantity <= 0:
                continue  # 缺货需求保留，不阻止其他SKU的可执行补货。
            source_slot_id = None
            source_position = self.config.warehouse.position
            if self.has_warehouse_slots:
                selected = self._select_source_slot(request, quantity)
                if selected is None:
                    continue
                source_slot_id, quantity = selected
                source_position = self.warehouse_slots[source_slot_id]["position"]
            tid = len(self.tasks)
            task = SupplyTransport(tid, request.request_id, request.material_id, quantity,
                                   request.station_id, self.time_s,
                                   source_slot_id=source_slot_id, source_position=source_position,
                                   vehicle_id=next(iter(self.vehicles)))
            self.tasks[tid] = task
            self.warehouse_reserved[task.material_id] += quantity
            if source_slot_id is not None:
                self.warehouse_slots[source_slot_id]["reserved_out"][task.material_id] += quantity
            request.allocated_quantity += quantity
            if request.first_assigned_at_s is None:
                request.first_assigned_at_s = self.time_s
            self.vehicle.task_id = tid
            self._log("transport_assigned", task_id=tid, request_id=request.request_id,
                      material_id=task.material_id, quantity=quantity,
                      source_slot_id=source_slot_id,
                      source_position=list(source_position),
                      warehouse_on_hand=self.warehouse_inventory[task.material_id],
                      warehouse_reserved=self.warehouse_reserved[task.material_id])
            self._start_move(source_position, "to_pickup", "pickup_arrived")
            break

    def _handle_fleet_vehicle_event(self, kind: str, payload) -> None:
        if kind == "move_departure":
            if len(payload) == 6:
                vehicle_id, task_id, path, state, arrival_event, travel_time = payload
            else:
                vehicle_id, task_id, path, state, arrival_event = payload
                travel_time = ((len(path) - 1) * self.config.grid.cell_size_m
                               / self.vehicle_specs[vehicle_id].speed_m_s)
            vehicle = self.vehicles[vehicle_id]
            if vehicle.task_id != task_id or vehicle.state not in {"waiting_traffic", "to_pickup", "to_dropoff"}:
                raise AssertionError("交通预约出发事件与实际AMR任务不一致")
            vehicle.state = state
            vehicle.motion = SupplyMotion(tuple(path))
            distance = (len(path) - 1) * self.config.grid.cell_size_m
            self._log("vehicle_leg_started", vehicle_id=vehicle_id, task_id=task_id,
                      state=state, path=[list(p) for p in path], distance_m=distance,
                      travel_time_s=travel_time)
            self._schedule(self.time_s + travel_time, arrival_event, (vehicle_id, task_id))
            return
        vehicle_id, task_id = payload
        vehicle = self.vehicles[vehicle_id]
        if task_id is None or task_id not in self.tasks:
            self._log("stale_vehicle_event_ignored", vehicle_id=vehicle_id,
                      task_id=task_id, kind=kind)
            vehicle.motion = None
            vehicle.state = "idle"
            return
        task = self.tasks[task_id]
        if vehicle.task_id != task.task_id or vehicle.motion is None or task.vehicle_id != vehicle_id:
            raise AssertionError("多车到达事件与实际任务不一致")
        vehicle.position = vehicle.motion.path[-1]
        vehicle.motion = None
        pickup = kind == "pickup_arrived"
        vehicle.state = task.status = "loading" if pickup else "unloading"
        self.loading_since[task.task_id] = self.time_s
        spec = self.vehicle_specs[vehicle_id]
        duration = (spec.pickup_time_s if pickup else spec.dropoff_time_s) + self._service_jitter(spec)
        self._log("vehicle_service_started", vehicle_id=vehicle_id, task_id=task.task_id,
                  service=vehicle.state, duration_s=duration)
        self._schedule(self.time_s + duration,
                       "pickup_complete" if pickup else "dropoff_complete", payload)

    def _handle_fleet_service_event(self, kind: str, payload) -> None:
        vehicle_id, task_id = payload
        vehicle = self.vehicles[vehicle_id]
        task = self.tasks[task_id]
        if kind == "pickup_complete":
            if task.source_station_id is not None:
                # V13：从上游工位的产出缓存取半成品
                upstream = self.stations[task.source_station_id]
                if (upstream.output.get(task.material_id, 0) < task.quantity
                        or upstream.output_reserved.get(task.material_id, 0) < task.quantity):
                    raise AssertionError("上游工位半成品缓存不足以完成已预留任务")
                upstream.output[task.material_id] -= task.quantity
                upstream.output_reserved[task.material_id] -= task.quantity
            elif task.source_slot_id is not None:
                slot = self.warehouse_slots[task.source_slot_id]
                if (slot["on_hand"][task.material_id] < task.quantity
                        or slot["reserved_out"][task.material_id] < task.quantity):
                    raise AssertionError("货位实物库存不足以完成已预留任务")
                slot["on_hand"][task.material_id] -= task.quantity
                slot["reserved_out"][task.material_id] -= task.quantity
            if task.source_station_id is None:
                self.warehouse_inventory[task.material_id] -= task.quantity
                self.warehouse_reserved[task.material_id] -= task.quantity
            vehicle.cargo_material_id = task.material_id
            vehicle.cargo_quantity = task.quantity
            task.picked_at_s, task.status = self.time_s, "in_transit"
            self._log("transport_picked", vehicle_id=vehicle_id, task_id=task.task_id,
                      material_id=task.material_id, quantity=task.quantity,
                      source_slot_id=task.source_slot_id,
                      source_station_id=task.source_station_id,
                      warehouse_on_hand=self.warehouse_inventory[task.material_id])
            self._start_move_fleet(vehicle_id, self.stations[task.station_id].spec.position,
                                   "to_dropoff", "dropoff_arrived")
            return
        if kind == "dropoff_complete":
            station, request = self.stations[task.station_id], self.requests[task.request_id]
            station.inventory[task.material_id] += task.quantity
            station.reserved_in[task.material_id] -= task.quantity
            request.allocated_quantity -= task.quantity
            request.delivered_quantity += task.quantity
            self.rl_outcomes[request.request_id] = self.time_s
            task.completed_at_s, task.status = self.time_s, "completed"
            self._log("transport_delivered", vehicle_id=vehicle_id, task_id=task.task_id,
                      request_id=request.request_id, station_id=task.station_id,
                      material_id=task.material_id, quantity=task.quantity)
            vehicle.task_id, vehicle.cargo_material_id = None, None
            vehicle.cargo_quantity, vehicle.state = 0, "idle"
            if request.outstanding == 0:
                request.completed_at_s = self.time_s
                self._log("replenishment_completed", request_id=request.request_id,
                          response_time_s=self.time_s - request.created_at_s)
            return
        raise AssertionError(f"未知多车服务事件: {kind}")

    @staticmethod
    def _event_vehicle_id(kind: str, payload):
        """车队事件payload都以vehicle_id开头；用于判断是否处于故障状态。"""
        if kind in {"move_departure", "pickup_arrived", "dropoff_arrived",
                    "pickup_complete", "dropoff_complete"} and isinstance(payload, tuple):
            return payload[0]
        return None

    def _handle_event(self, kind: str, payload) -> None:
        if kind == "vehicle_fault":
            self._handle_vehicle_fault(payload)
            return
        if kind == "repair_complete":
            self._handle_repair_complete(payload)
            return
        if kind == "station_fault":
            self._handle_station_fault(payload)
            return
        if kind == "station_repaired":
            self._handle_station_repaired(payload)
            return
        if kind == "charge_departure":
            self._handle_charge_departure(payload)
            return
        if kind == "charge_arrived":
            self._handle_charge_arrived(payload)
            return
        if kind == "charge_complete":
            self._handle_charge_complete(payload)
            return
        if self.fleet_mode and kind in {"move_departure", "pickup_arrived", "dropoff_arrived",
                                        "pickup_complete", "dropoff_complete"}:
            vehicle_id = self._event_vehicle_id(kind, payload)
            vehicle = self.vehicles.get(vehicle_id) if vehicle_id else None
            if vehicle is not None and vehicle.state == "faulted":
                # 故障期间到点的到达/装卸事件先挂起，修复后按剩余时间重排。
                self._log("event_deferred_by_fault", vehicle_id=vehicle_id, deferred_event=kind)
                return
            if kind in {"move_departure", "pickup_arrived", "dropoff_arrived"}:
                self._handle_fleet_vehicle_event(kind, payload)
            else:
                self._handle_fleet_service_event(kind, payload)
            return
        if kind == "order_release":
            order = self.orders[payload]
            if order.released:
                return
            if self.config.material_gated_release and not order.spec.urgent:
                station = self.stations[order.spec.station_id]
                product = self.products[order.spec.product_id]
                missing_wip = [mid for mid, qty in product.material_requirements.items()
                               if mid in self.wip_sources and station.inventory.get(mid, 0) < qty]
                if missing_wip:
                    # 物料没到齐就不放行工单（看板拉动），继续等；不算停线
                    if self.time_s + 15.0 <= self.config.horizon_s:
                        self._schedule(self.time_s + 15.0, "order_release", payload)
                    return
            order.released = True
            self._log("order_released", **asdict(order.spec))
        elif kind == "warehouse_receipt":
            receipt = payload
            if receipt.receipt_id in self._received_ids:
                raise AssertionError("同一入库事件重复执行")
            self._received_ids.add(receipt.receipt_id)
            allocation = []
            if self.has_warehouse_slots:
                remaining = receipt.quantity
                if receipt.slot_id is not None:
                    slot_ids = [receipt.slot_id]
                else:
                    slot_ids = sorted(self.warehouse_slots)
                for slot_id in slot_ids:
                    free = self._slot_capacity_free(slot_id)
                    quantity = min(remaining, free)
                    if quantity <= 0:
                        continue
                    allocation.append({"slot_id": slot_id, "quantity": quantity})
                    remaining -= quantity
                    if remaining == 0:
                        break
                if remaining:
                    raise ValueError(f"入库事件{receipt.receipt_id}超过货位可用容量，剩余{remaining}件")
                for item in allocation:
                    self.warehouse_slots[item["slot_id"]]["on_hand"][receipt.material_id] += item["quantity"]
                    self.warehouse_inventory[receipt.material_id] += item["quantity"]
            else:
                self.warehouse_inventory[receipt.material_id] += receipt.quantity
            self.received_inventory[receipt.material_id] += receipt.quantity
            self._log("warehouse_received", **asdict(receipt), slot_allocation=allocation)
        elif kind == "production_complete":
            station = self.stations[payload]
            if station.faulted_until_s is not None:
                # V17：设备故障中，完工顺延到修复后
                remaining = station.paused_remaining_s
                if remaining is None:
                    remaining = max(0.0, (station.finishes_at_s or self.time_s) - self.time_s)
                station.paused_remaining_s = remaining
                self._schedule(station.faulted_until_s + remaining + EPS, "production_complete", payload)
                return
            order = self.orders[station.current_order_id]
            order.completed_units += 1
            station.completed_units += 1
            # V13：产出半成品进入本工位产出缓存（终检工位 produces 为空，直接计完工）
            if station.spec.produces:
                station.output[station.spec.produces] += 1
                self.wip_produced[station.spec.produces] += 1
                self._push_wip(station)
            self._log("production_completed", station_id=payload, order_id=order.spec.order_id,
                      product_id=order.spec.product_id, completed_units=order.completed_units,
                      output_material=station.spec.produces,
                      output_quantity=station.output.get(station.spec.produces, 0))
            station.current_order_id, station.finishes_at_s = None, None
            if order.completed_units == order.spec.quantity:
                order.completed_at_s = self.time_s
                self._log("order_completed", order_id=order.spec.order_id,
                          due_time_s=order.spec.due_time_s)
        elif kind in {"pickup_arrived", "dropoff_arrived"}:
            task = self.tasks[payload]
            if self.vehicle.task_id != task.task_id or self.vehicle.motion is None:
                raise AssertionError("车辆到达事件与实际任务不一致")
            self.vehicle.position = self.vehicle.motion.path[-1]
            self.vehicle.motion = None
            pickup = kind == "pickup_arrived"
            self.vehicle.state = task.status = "loading" if pickup else "unloading"
            duration = (self.config.vehicle.pickup_time_s if pickup
                        else self.config.vehicle.dropoff_time_s) + self._service_jitter(self.config.vehicle)
            self._log("vehicle_service_started", task_id=task.task_id,
                      service=self.vehicle.state, duration_s=duration)
            self._schedule(self.time_s + duration, "pickup_complete" if pickup else "dropoff_complete", task.task_id)
        elif kind == "pickup_complete":
            task = self.tasks[payload]
            if task.source_slot_id is not None:
                slot = self.warehouse_slots[task.source_slot_id]
                if (slot["on_hand"][task.material_id] < task.quantity
                        or slot["reserved_out"][task.material_id] < task.quantity):
                    raise AssertionError("货位实物库存不足以完成已预留任务")
                slot["on_hand"][task.material_id] -= task.quantity
                slot["reserved_out"][task.material_id] -= task.quantity
            self.warehouse_inventory[task.material_id] -= task.quantity
            self.warehouse_reserved[task.material_id] -= task.quantity
            self.vehicle.cargo_material_id = task.material_id
            self.vehicle.cargo_quantity = task.quantity
            task.picked_at_s, task.status = self.time_s, "in_transit"
            self._log("transport_picked", task_id=task.task_id, material_id=task.material_id,
                      quantity=task.quantity, source_slot_id=task.source_slot_id,
                      warehouse_on_hand=self.warehouse_inventory[task.material_id])
            self._start_move(self.stations[task.station_id].spec.position, "to_dropoff", "dropoff_arrived")
        elif kind == "dropoff_complete":
            task = self.tasks[payload]
            station, request = self.stations[task.station_id], self.requests[task.request_id]
            station.inventory[task.material_id] += task.quantity
            station.reserved_in[task.material_id] -= task.quantity
            request.allocated_quantity -= task.quantity
            request.delivered_quantity += task.quantity
            task.completed_at_s, task.status = self.time_s, "completed"
            self._log("transport_delivered", task_id=task.task_id, request_id=request.request_id,
                      station_id=task.station_id, material_id=task.material_id, quantity=task.quantity)
            self.vehicle.task_id, self.vehicle.cargo_material_id = None, None
            self.vehicle.cargo_quantity, self.vehicle.state = 0, "idle"
            if request.outstanding == 0:
                request.completed_at_s = self.time_s
                self._log("replenishment_completed", request_id=request.request_id,
                          response_time_s=self.time_s - request.created_at_s)
        else:
            raise AssertionError(f"未知事件: {kind}")

    def _drain_current_time(self) -> None:
        # 同时刻先落实已发生事件，再开工/生成补货/派单。零距离及零装卸也在同刻闭合。
        while True:
            while self._queue and self._queue[0][0] <= self.time_s:
                _, _, kind, payload = heapq.heappop(self._queue)
                self._handle_event(kind, payload)
            self._start_production(allow_start=not self.done)
            if not self.done:
                self._generate_replenishment()
                self._dispatch()
                self._try_charge()
            self._refresh_stock_wait()
            if not self._queue or self._queue[0][0] > self.time_s:
                break

    def _advance_to(self, time_s: float) -> None:
        dt = time_s - self.time_s
        if dt < 0:
            raise AssertionError("仿真时钟不能倒退")
        dt = max(0.0, dt)
        for mid, stock in self.warehouse_inventory.items():
            self._warehouse_areas[mid] += stock * dt
        if self.has_warehouse_slots:
            occupied = sum(self._slot_used(slot_id) > 0 for slot_id in self.warehouse_slots)
            capacity = sum(slot["capacity_pieces"] for slot in self.warehouse_slots.values())
            on_hand = sum(self.warehouse_inventory.values())
            self._warehouse_slot_occupied_area += occupied * dt
            self._warehouse_slot_capacity_area += (on_hand / capacity if capacity else 0.0) * dt
        for station in self.stations.values():
            for mid, stock in station.inventory.items():
                self._station_areas[station.spec.station_id, mid] += stock * dt
            if station.state == "processing":
                station.processing_time_s += dt
            elif station.state == "waiting_material":
                if self.config.count_after_start_only and not station.has_started:
                    station.pre_start_wait_s += dt
                    continue
                station.material_starved_time_s += dt
                if station.waiting_in_transit:
                    station.starved_in_transit_time_s += dt
                else:
                    station.starved_no_request_time_s += dt
                if station.waiting_on_wip:
                    station.starved_wip_time_s += dt
                    has_stock = False
                    for mid in station.missing_materials:
                        if mid not in self.wip_sources:
                            continue
                        available = sum(self.stations[pid].output.get(mid, 0)
                                        - self.stations[pid].output_reserved.get(mid, 0)
                                        for pid in self.wip_sources[mid])
                        if available > 0:
                            has_stock = True
                            break
                    if has_stock:
                        station.starved_wip_has_stock_s += dt
                    else:
                        station.starved_wip_no_stock_s += dt
                else:
                    station.starved_part_time_s += dt
            elif station.state == "faulted":
                station.fault_time_s += dt
            else:
                station.idle_no_order_time_s += dt
        starved_stations = {s.spec.station_id for s in self.stations.values()
                            if s.state == "waiting_material"}
        if starved_stations:
            self.plant_any_starvation_s += dt
            # V06：把“因故障车未到料”造成的停工单独记出来，便于区分生产扰动来源。
            for blocked_vehicle in self.vehicles.values():
                if blocked_vehicle.state != "faulted" or blocked_vehicle.task_id is None:
                    continue
                blocked_task = self.tasks.get(blocked_vehicle.task_id)
                if blocked_task is not None and blocked_task.station_id in starved_stations:
                    self.starvation_during_fault_s += dt
                    break
        self._request_wait_area += sum(r.outstanding for r in self.requests.values()) * dt
        self._stock_wait_area += sum(r.unallocated for r in self.requests.values() if r.waiting_stock) * dt
        for vehicle_id, vehicle in self.vehicles.items():
            spec = self.vehicle_specs[vehicle_id]
            if vehicle.motion is None:
                self.rolling_reservations.pop(vehicle_id, None)
            elif not self._rolling_allows(vehicle_id, vehicle):
                vehicle.state = "waiting_traffic"
                vehicle.busy_time_s += dt
                self.rolling_wait_s += dt
                continue
            if vehicle.state == "idle":
                vehicle.idle_time_s += dt
            elif vehicle.state == "charging":
                vehicle.charging_time_s += dt
            else:
                vehicle.busy_time_s += dt
            distance = 0.0
            if vehicle.motion is not None:
                total = (len(vehicle.motion.path) - 1) * self.config.grid.cell_size_m
                distance = min(max(0.0, total - vehicle.motion.travelled_m), spec.speed_m_s * dt)
                vehicle.motion.travelled_m += distance
                vehicle.total_distance_m += distance
                if vehicle.cargo_quantity:
                    vehicle.loaded_distance_m += distance
                else:
                    vehicle.empty_distance_m += distance
            if self.battery is not None:
                self._update_energy(vehicle_id, vehicle, distance, dt)
        if self.battery is not None and self.chargers:
            any_charger_busy = any(charger["vehicle_id"] for charger in self.chargers.values())
            if any_charger_busy:
                for vehicle in self.vehicles.values():
                    if (vehicle.state == "idle"
                            and self._soc_pct(vehicle) < self.battery.charge_threshold_pct):
                        vehicle.charge_wait_s += dt
                        self.charge_queue_wait_s += dt
        self.time_s = float(time_s)
        self._prune_reservations()

    def _update_energy(self, vehicle_id: str, vehicle: SupplyVehicle, distance_m: float, dt: float) -> None:
        battery = self.battery
        if vehicle.state == "faulted":
            return
        if vehicle.state == "charging" and vehicle.charger_id is not None:
            spec = self.chargers[vehicle.charger_id]["spec"]
            grid_wh = spec.power_w * dt / 3600.0
            self.energy_from_grid_wh += grid_wh
            vehicle.energy_wh = min(battery.capacity_wh,
                                    vehicle.energy_wh + grid_wh * spec.efficiency)
            return
        traction = distance_m * battery.energy_per_m_wh
        idle = battery.idle_power_w * dt / 3600.0
        vehicle.energy_used_wh += traction + idle
        self.energy_traction_wh += traction
        self.energy_idle_wh += idle
        vehicle.energy_wh -= traction + idle
        if vehicle.energy_wh <= 0:
            vehicle.energy_wh = 0.0
            self.energy_depleted_events += 1
            self._log("energy_depleted", vehicle_id=vehicle_id, state=vehicle.state)

    def _prune_reservations(self) -> None:
        """丢弃已结束的路线预约。

        已结束的时间窗不可能与未来路线冲突；不清理会让 check_invariants 的
        两两比对随仿真时长退化为 O(n²)，长算例会明显变慢。
        """
        if not self.traffic_reservations:
            return
        cutoff = self.time_s - EPS
        kept = [item for item in self.traffic_reservations if item["end_time_s"] >= cutoff]
        self.reservations_pruned += len(self.traffic_reservations) - len(kept)
        self.traffic_reservations = kept

    def _rolling_allows(self, vehicle_id: str, vehicle) -> bool:
        """V48：滚动预约——只在冲突时停住，前方窗口内无冲突就继续并补预约。"""
        info = self.rolling_reservations.get(vehicle_id)
        if info is None or vehicle.motion is None:
            return True
        path = info["path"]
        durations = info["durations"] or (self.config.grid.cell_size_m
                                          / self.vehicle_specs[vehicle_id].speed_m_s,) * (len(path) - 1)
        index = min(len(path) - 1,
                    int(vehicle.motion.travelled_m // self.config.grid.cell_size_m))
        target = min(index + int(self.config.reservation_window_cells), len(path) - 1)
        intersection_window = int(getattr(
            self.config, "reservation_intersection_window_cells", 0) or 0)
        if intersection_window:
            for ahead in range(index + 1, target + 1):
                if tuple(path[ahead]) in self.intersection_cells:
                    if ahead - index > intersection_window:
                        target = min(target, ahead - 1)
                    else:
                        target = min(target, ahead + intersection_window)
                    break
        if target <= info["reserved_index"]:
            return True
        expected = info["start_time"] + sum(durations[:index])
        delay = max(0.0, self.time_s - expected)
        base = info["start_time"] + delay
        reservation = self._route_intervals(path[:target + 1], base, vehicle_id, 0.0,
                                            durations[:target])
        conflicts = self._reservation_conflicts(reservation, vehicle_id)
        if conflicts:
            now = self.time_s
            blockers = {item["vehicle_id"] for item in conflicts}
            self.rolling_blocked[vehicle_id] = (now, blockers)
            if now < self.rolling_yield_until.get(vehicle_id, 0.0):
                return False
            mutual = []
            for other in blockers:
                other_info = self.rolling_blocked.get(other)
                if other_info and vehicle_id in other_info[1]:
                    if (now - other_info[0] >= 2.0
                            and now - self.rolling_blocked[vehicle_id][0] >= 2.0):
                        mutual.append(other)
            if mutual:
                victim = max([vehicle_id] + mutual)
                self._yield_rolling(victim, now)
                self.head_on_resolutions += 1
            return False
        old = info["reservation"]
        if old in self.traffic_reservations:
            self.traffic_reservations.remove(old)
        self.traffic_reservations.append(reservation)
        info["reservation"] = reservation
        info["reserved_index"] = target
        return True

    def _yield_rolling(self, vehicle_id: str, now: float) -> None:
        """对头死锁：低优先级车收回前方预约并让行若干秒。"""
        info = self.rolling_reservations.get(vehicle_id)
        vehicle = self.vehicles.get(vehicle_id)
        if info is None or vehicle is None or vehicle.motion is None:
            return
        path = info["path"]
        durations = info["durations"] or (self.config.grid.cell_size_m
                                          / self.vehicle_specs[vehicle_id].speed_m_s,) * (len(path) - 1)
        index = min(len(path) - 1,
                    int(vehicle.motion.travelled_m // self.config.grid.cell_size_m))
        trimmed = self._route_intervals(path[:index + 1], now, vehicle_id, 0.0,
                                        durations[:index])
        old = info["reservation"]
        if old in self.traffic_reservations:
            self.traffic_reservations.remove(old)
        self.traffic_reservations.append(trimmed)
        info["reservation"] = trimmed
        info["reserved_index"] = index
        self.rolling_yield_until[vehicle_id] = now + 3.0
        self.rolling_blocked.pop(vehicle_id, None)

    def add_vehicle(self, home=None) -> str:
        """热添加一台 AMR。"""
        template = next(iter(self.vehicle_specs.values()))
        index = len(self.vehicles) + 1
        while f"AMR_{index:02d}" in self.vehicles:
            index += 1
        vid = f"AMR_{index:02d}"
        spec = replace(template, vehicle_id=vid,
                       home_position=tuple(home) if home is not None else template.home_position)
        self.vehicle_specs[vid] = spec
        vehicle = SupplyVehicle(spec.home_position)
        vehicle.idle_time_s = self.time_s
        if self.battery is not None:
            vehicle.energy_wh = self.battery.capacity_wh
        self.vehicles[vid] = vehicle
        self.vehicle_task_counts[vid] = 0
        if self.faults and self.faults.enabled:
            self._schedule_next_fault(vid)
        self._log("vehicle_added", vehicle_id=vid)
        return vid

    def remove_vehicle(self, vehicle_id: str) -> bool:
        """只允许移除空闲、无任务、未占用充电桩的 AMR。"""
        vehicle = self.vehicles.get(vehicle_id)
        if vehicle is None:
            return False
        if vehicle.state != "idle" or vehicle.task_id is not None or vehicle.charger_id is not None:
            return False
        self.vehicles.pop(vehicle_id, None)
        self.vehicle_specs.pop(vehicle_id, None)
        self.vehicle_task_counts.pop(vehicle_id, None)
        self.rolling_reservations.pop(vehicle_id, None)
        self.traffic_reservations = [r for r in self.traffic_reservations
                                     if r.get("vehicle_id") != vehicle_id]
        self._log("vehicle_removed", vehicle_id=vehicle_id)
        return True

    def run(self, until_s: float | None = None) -> dict:
        target = self.config.horizon_s if until_s is None else until_s
        if (isinstance(target, bool) or not isinstance(target, (int, float)) or not math.isfinite(target)
                or target < self.time_s or target > self.config.horizon_s):
            raise ValueError("运行截止时刻须位于当前时刻与生产时域之间")
        target = min(float(target), self.config.horizon_s)
        guard = 0
        while self._queue and self._queue[0][0] <= target:
            guard += 1
            if guard > 5000000:
                raise RuntimeError("sim_deadlock")
            self._advance_to(self._queue[0][0])
            self._drain_current_time()
            self.check_invariants()
            self._record_snapshot()
        self._advance_to(target)
        self.check_invariants()
        self._record_snapshot()
        return self.metrics()

    def _push_wip(self, producer: SupplyStation) -> None:
        """V32：半成品一下线就主动推给有订单、缺该半成品的下游工位。"""
        mid = producer.spec.produces
        if not mid:
            return
        downstream = [s for s in self.stations.values()
                      if mid in s.spec.inventory_capacity
                      and s.spec.station_id != producer.spec.station_id]
        candidates = [s for s in downstream
                      if self._station_orders(s.spec.station_id)
                      and s.inventory.get(mid, 0) + s.reserved_in.get(mid, 0) < 1
                      and s.faulted_until_s is None]
        if not candidates:
            return
        target = min(candidates, key=lambda s: s.spec.station_id)
        rid = len(self.requests)
        request = SupplyRequest(rid, target.spec.station_id, mid, 1, self.time_s,
                                self.time_s, source_kind="station",
                                source_station_id=producer.spec.station_id,
                                priority=10)
        self.requests[rid] = request
        target.reserved_in[mid] += 1
        self._log("wip_push_requested", request_id=rid, station_id=target.spec.station_id,
                  material_id=mid, source_station_id=producer.spec.station_id)
        self._dispatch_fleet()

    def _starvation_after(self, warmup_s: float) -> float:
        """只统计预热窗口之后的缺料停工，用于排除空线填充的暂态。"""
        intervals = []
        last = {}
        for event in self.events:
            if event.get("event") == "station_state_changed":
                station_id = event["station_id"]
                previous = last.get(station_id)
                if previous and previous[0] == "waiting_material":
                    intervals.append((previous[1], event["time_s"]))
                last[station_id] = (event["state"], event["time_s"])
        for state, start in last.values():
            if state == "waiting_material":
                intervals.append((start, self.time_s))
        return sum(max(0.0, min(end, self.time_s) - max(start, warmup_s))
                   for start, end in intervals)

    def _starvation_breakdown(self, warmup_s: float) -> dict:
        """预热后缺料拆分：等上游半成品 vs 等仓库零件。"""
        wip = part = 0.0
        last = {}
        for event in self.events:
            if event.get("event") != "station_state_changed":
                continue
            station_id = event["station_id"]
            previous = last.get(station_id)
            if previous and previous[0] == "waiting_material":
                start, end = max(previous[1], warmup_s), min(event["time_s"], self.time_s)
                if end > start:
                    duration = end - start
                    if any(m in self.wip_sources for m in previous[2]):
                        wip += duration
                    else:
                        part += duration
            last[station_id] = (event["state"], event["time_s"],
                                tuple(event.get("missing_materials", ())))
        for state, start, missing in last.values():
            if state == "waiting_material":
                begin, end = max(start, warmup_s), self.time_s
                if end > begin:
                    duration = end - begin
                    if any(m in self.wip_sources for m in missing):
                        wip += duration
                    else:
                        part += duration
        return {"wip": wip, "part": part}

    def check_invariants(self) -> None:
        expected_source = Counter()
        expected_target = Counter()
        active_allocations = Counter()
        request_tasks = Counter()
        for task in self.tasks.values():
            if task.status in {"assigned", "loading"} and task.source_station_id is None:
                expected_source[task.material_id] += task.quantity
            if task.status != "completed":
                active_allocations[task.request_id] += task.quantity
            request_tasks[task.request_id] += task.quantity
            assert task.quantity > 0
        for request in self.requests.values():
            assert 0 <= request.delivered_quantity <= request.quantity
            assert 0 <= request.allocated_quantity <= request.outstanding
            assert request.allocated_quantity == active_allocations[request.request_id]
            assert request_tasks[request.request_id] == request.delivered_quantity + request.allocated_quantity
            expected_target[request.station_id, request.material_id] += request.outstanding
            assert (request.completed_at_s is not None) == (request.outstanding == 0)
        active_orders = Counter()
        for station in self.stations.values():
            for mid, capacity in station.spec.inventory_capacity.items():
                assert station.reserved_in[mid] == expected_target[station.spec.station_id, mid]
                assert 0 <= station.inventory[mid] <= capacity
                assert 0 <= station.inventory[mid] + station.reserved_in[mid] <= capacity
            if station.current_order_id is not None:
                active_orders[station.current_order_id] += 1
                if station.state == "faulted":
                    assert station.faulted_until_s is not None
                else:
                    assert station.state == "processing" and station.finishes_at_s >= self.time_s - EPS
            else:
                assert station.state not in {"processing"}
            if station.state == "ready_at_horizon":
                assert self.done and self._station_orders(station.spec.station_id)
            if station.state == "waiting_material":
                pending = self._station_orders(station.spec.station_id)
                assert pending and station.current_order_id is None
            assert abs(station.processing_time_s + station.material_starved_time_s
                       + station.pre_start_wait_s
                       + station.idle_no_order_time_s + station.fault_time_s - self.time_s) < 1e-6
        for order in self.orders.values():
            assert 0 <= order.completed_units <= order.started_units <= order.spec.quantity
            assert order.started_units - order.completed_units == active_orders[order.spec.order_id]
            if not order.released:
                assert order.started_units == 0
            assert (order.completed_at_s is not None) == (order.completed_units == order.spec.quantity)
        for material in self.config.materials:
            mid = material.material_id
            assert self.warehouse_reserved[mid] == expected_source[mid]
            assert 0 <= self.warehouse_reserved[mid] <= self.warehouse_inventory[mid]
            if self.has_warehouse_slots:
                assert sum(slot["on_hand"][mid] for slot in self.warehouse_slots.values()) == self.warehouse_inventory[mid]
                assert sum(slot["reserved_out"][mid] for slot in self.warehouse_slots.values()) == self.warehouse_reserved[mid]
            initial = self.config.warehouse.initial_inventory.get(mid, 0) + sum(
                s.initial_inventory.get(mid, 0) for s in self.config.stations)
            physical = self.warehouse_inventory[mid] + sum(s.inventory.get(mid, 0) for s in self.stations.values())
            cargo = sum(vehicle.cargo_quantity for vehicle in self.vehicles.values()
                        if vehicle.cargo_material_id == mid)
            if mid in self.wip_sources:
                # V13：半成品没有仓库入库，产出量 = 在制品（工位产出缓存+线边+车上）+ 已投产消耗
                physical += sum(s.output.get(mid, 0) for s in self.stations.values())
                assert self.wip_produced[mid] == physical + cargo + self.issued_to_processing[mid], mid
            else:
                assert initial + self.received_inventory[mid] == physical + cargo + self.issued_to_processing[mid], mid
        issued = Counter()
        for order in self.orders.values():
            for mid, quantity in self.products[order.spec.product_id].material_requirements.items():
                issued[mid] += quantity * order.started_units
        assert all(self.issued_to_processing[m] == issued[m] for m in self.issued_to_processing)
        live = [t for t in self.tasks.values() if t.status != "completed"]
        assert len(live) <= len(self.vehicles)
        live_by_vehicle = {task.vehicle_id: task for task in live}
        assert len(live_by_vehicle) == len(live)
        for vehicle_id, vehicle in self.vehicles.items():
            spec = self.vehicle_specs[vehicle_id]
            assert vehicle.cargo_quantity <= spec.capacity_pieces
            task = live_by_vehicle.get(vehicle_id)
            if task:
                assert task.task_id == vehicle.task_id
                loaded = task.status in {"in_transit", "unloading"}
                assert vehicle.cargo_quantity == (task.quantity if loaded else 0)
                assert vehicle.cargo_material_id == (task.material_id if loaded else None)
            else:
                # V06：无任务时也可能在去充电/充电/等交通/故障中，不再强制 idle。
                assert vehicle.task_id is None and not vehicle.cargo_quantity
            assert abs(vehicle.total_distance_m - vehicle.loaded_distance_m - vehicle.empty_distance_m) < 1e-6
            assert abs(vehicle.busy_time_s + vehicle.idle_time_s
                       + vehicle.charging_time_s - self.time_s) < 1e-6
            if self.battery is not None:
                assert -1e-6 <= vehicle.energy_wh <= self.battery.capacity_wh + 1e-6
                assert vehicle.energy_used_wh >= -1e-9
                if vehicle.charger_id is not None:
                    assert self.chargers[vehicle.charger_id]["vehicle_id"] == vehicle_id
        if self.battery is not None:
            claimed = [charger["vehicle_id"] for charger in self.chargers.values() if charger["vehicle_id"]]
            assert len(claimed) == len(set(claimed)), "同一充电位不能被两台车占用"
        if self.fleet_mode:
            if int(getattr(self.config, "reservation_window_cells", 0) or 0) == 0:
                for index, reservation in enumerate(self.traffic_reservations):
                    assert not self._reservation_conflicts(reservation, reservation["vehicle_id"])
        if self.has_warehouse_slots:
            slot_expected = Counter()
            for task in self.tasks.values():
                if task.source_slot_id is not None and task.status in {"assigned", "loading"}:
                    slot_expected[task.source_slot_id, task.material_id] += task.quantity
            for slot_id, slot in self.warehouse_slots.items():
                assert sum(slot["on_hand"].values()) <= slot["capacity_pieces"]
                for mid in self.warehouse_inventory:
                    assert slot["reserved_out"][mid] == slot_expected[slot_id, mid]
                    assert 0 <= slot["reserved_out"][mid] <= slot["on_hand"][mid]

    def snapshot(self) -> dict:
        x, y = self.layout.interpolated_position(self.vehicle)
        row = {"time_s": self.time_s, "completed_units": sum(o.completed_units for o in self.orders.values()),
               "vehicle_state": self.vehicle.state, "vehicle_x": x, "vehicle_y": y,
               "vehicle_cargo_quantity": self.vehicle.cargo_quantity,
               "open_requests": sum(r.outstanding > 0 for r in self.requests.values())}
        for vehicle_id, vehicle in self.vehicles.items():
            vx, vy = self.layout.interpolated_position(vehicle)
            row[f"vehicle_state:{vehicle_id}"] = vehicle.state
            row[f"vehicle_x:{vehicle_id}"] = vx
            row[f"vehicle_y:{vehicle_id}"] = vy
            row[f"vehicle_cargo_quantity:{vehicle_id}"] = vehicle.cargo_quantity
            if self.battery is not None:
                row[f"vehicle_soc_pct:{vehicle_id}"] = self._soc_pct(vehicle)
                row[f"vehicle_charger:{vehicle_id}"] = vehicle.charger_id or ""
                row[f"vehicle_faulted:{vehicle_id}"] = vehicle.state == "faulted"
        for mid in self.warehouse_inventory:
            row[f"warehouse_on_hand:{mid}"] = self.warehouse_inventory[mid]
            row[f"warehouse_reserved:{mid}"] = self.warehouse_reserved[mid]
        for slot_id, slot in self.warehouse_slots.items():
            row[f"warehouse_slot_used:{slot_id}"] = self._slot_used(slot_id)
            row[f"warehouse_slot_capacity:{slot_id}"] = slot["capacity_pieces"]
            for mid in self.warehouse_inventory:
                row[f"warehouse_slot_on_hand:{slot_id}:{mid}"] = slot["on_hand"][mid]
                row[f"warehouse_slot_reserved:{slot_id}:{mid}"] = slot["reserved_out"][mid]
        for sid, station in self.stations.items():
            row[f"station_state:{sid}"] = station.state
            for mid in station.inventory:
                row[f"station_on_hand:{sid}:{mid}"] = station.inventory[mid]
                row[f"station_incoming:{sid}:{mid}"] = station.reserved_in[mid]
        return row

    def _record_snapshot(self) -> None:
        row = self.snapshot()
        if self.timeline and self.timeline[-1]["time_s"] == self.time_s:
            self.timeline[-1] = row
        else:
            self.timeline.append(row)

    def metrics(self) -> dict:
        elapsed = self.time_s
        released = [o for o in self.orders.values() if o.released]
        completed = [o for o in released if o.completed_at_s is not None]
        assigned = [r for r in self.requests.values() if r.first_assigned_at_s is not None]
        finished_requests = [r for r in self.requests.values() if r.completed_at_s is not None]
        average = lambda values: sum(values) / len(values) if values else None
        total_distance = sum(vehicle.total_distance_m for vehicle in self.vehicles.values())
        empty_distance = sum(vehicle.empty_distance_m for vehicle in self.vehicles.values())
        loaded_distance = sum(vehicle.loaded_distance_m for vehicle in self.vehicles.values())
        busy_time = sum(vehicle.busy_time_s for vehicle in self.vehicles.values())
        traffic_wait = self.rolling_wait_s + sum(event.get("wait_s", 0.0) for event in self.events
                           if event.get("event") == "traffic_route_reserved")
        if self.fleet_mode:
            scope = ("多AMR供料闭环；仓内货位级库存、容量、取料位置、栅格路网和时间预约；"
                     "任务分配与空间/路径指标分开统计；不含动态重规划、充电或强化学习")
        elif self.has_warehouse_slots:
            scope = ("单AMR供料闭环；仓内货位级库存、容量、取料位置和栅格路网；"
                     "空间利用率与行驶距离分开统计；不含多车交通、充电、急单优先策略或强化学习")
        else:
            scope = "单AMR供料闭环；仓库为SKU汇总库存；不含货位优化、多车交通、充电、急单优先策略或强化学习"
        urgent_orders = [o for o in released if o.spec.urgent]
        completed_urgent = [o for o in urgent_orders if o.completed_at_s is not None]
        # V05：用时域结束时刻当分母会把“活早就干完了”算成车很闲，故同时给makespan口径。
        makespan = max((o.completed_at_s for o in completed if o.completed_at_s is not None), default=None)
        # V25：有订单没完成时，makespan 只能算到"被截断"的时域末，不能当作真实完工时间
        unfinished_released = [o for o in released if o.completed_at_s is None]
        makespan_censored = (self.config.horizon_s if unfinished_released or makespan is None
                             else makespan)
        # 运输可能延续到最后一张订单之后，用“最后活动时刻”当分母才不会出现利用率>100%。
        activity_end = max([t for t in (makespan,
                                        max((x.completed_at_s for x in self.tasks.values()
                                             if x.completed_at_s is not None), default=None)) if t is not None],
                           default=0.0)
        utilisation_basis = activity_end if activity_end > 0 else elapsed
        tardy_orders = [o for o in completed if o.spec.due_time_s is not None
                        and o.completed_at_s > o.spec.due_time_s]
        order_flow = [o.completed_at_s - o.spec.release_time_s for o in completed]
        tardy_requests = [r for r in finished_requests if r.completed_at_s > r.need_by_s]
        return {
            "metrics_schema_version": 2,
            "model_version": self.model_version, "scenario_name": self.config.scenario_name,
            "elapsed_s": elapsed, "horizon_complete": self.done,
            "termination_reason": "production_horizon_complete" if self.done else "partial_observation",
            "released_orders": len(released), "future_orders": len(self.orders) - len(released),
            "completed_orders": len(completed), "all_released_orders_completed": len(completed) == len(released),
            "released_order_units": sum(o.spec.quantity for o in released),
            "completed_units": sum(o.completed_units for o in released),
            "urgent_released_orders": len(urgent_orders),
            "urgent_completed_orders": len(completed_urgent),
            "urgent_on_time_completed_orders": sum(
                o.spec.due_time_s is None or o.completed_at_s <= o.spec.due_time_s
                for o in completed_urgent),
            "mean_urgent_order_flow_time_s_completed_only": average([
                o.completed_at_s - o.spec.release_time_s for o in completed_urgent]),
            "wip_units": sum(o.started_units - o.completed_units for o in released),
            "unstarted_order_units": sum(o.spec.quantity - o.started_units for o in released),
            "on_time_completed_orders": sum(o.spec.due_time_s is None or o.completed_at_s <= o.spec.due_time_s
                                            for o in completed),
            "overdue_unfinished_orders": sum(o.completed_at_s is None and o.spec.due_time_s is not None
                                             and o.spec.due_time_s < elapsed for o in released),
            "material_starvation_station_seconds": sum(s.material_starved_time_s for s in self.stations.values()),
            "material_starvation_after_start_s": sum(s.material_starved_time_s for s in self.stations.values()),
            "pre_start_wait_s": sum(s.pre_start_wait_s for s in self.stations.values()),
            "material_starvation_in_transit_s": sum(s.starved_in_transit_time_s for s in self.stations.values()),
            "material_starvation_no_request_s": sum(s.starved_no_request_time_s for s in self.stations.values()),
            "material_starvation_wip_s": sum(s.starved_wip_time_s for s in self.stations.values()),
            "material_starvation_wip_has_stock_s": sum(s.starved_wip_has_stock_s for s in self.stations.values()),
            "material_starvation_wip_no_stock_s": sum(s.starved_wip_no_stock_s for s in self.stations.values()),
            "material_starvation_wip_after_warmup_s": self._starvation_breakdown(self.config.warmup_s)["wip"],
            "material_starvation_part_after_warmup_s": self._starvation_breakdown(self.config.warmup_s)["part"],
            "material_starvation_part_s": sum(s.starved_part_time_s for s in self.stations.values()),
            "material_starvation_after_warmup_s": self._starvation_after(self.config.warmup_s),
            "machine_fault_count": self.machine_fault_count,
            "machine_fault_time_s": sum(s.fault_time_s for s in self.stations.values()),
            "plant_any_starvation_seconds": self.plant_any_starvation_s,
            "station_metrics": {sid: {"completed_units": s.completed_units,
                "material_starvation_s": s.material_starved_time_s, "processing_s": s.processing_time_s,
                "idle_no_order_s": s.idle_no_order_time_s, "state": s.state}
                for sid, s in self.stations.items()},
            "generated_requests": len(self.requests), "completed_requests": len(finished_requests),
            "open_requests": len(self.requests) - len(finished_requests),
            "open_request_quantity": sum(r.outstanding for r in self.requests.values()),
            "unallocated_request_quantity": sum(r.unallocated for r in self.requests.values()),
            "warehouse_stock_blocked_request_quantity": sum(r.unallocated for r in self.requests.values() if r.waiting_stock),
            "unassigned_requests": sum(r.first_assigned_at_s is None for r in self.requests.values()),
            "mean_first_assignment_wait_s_assigned_only": average([
                r.first_assigned_at_s - r.created_at_s for r in assigned]),
            "mean_replenishment_response_s_completed_only": average([
                r.completed_at_s - r.created_at_s for r in finished_requests]),
            "oldest_open_request_age_s": max((elapsed - r.created_at_s for r in self.requests.values() if r.outstanding), default=0.0),
            "open_material_request_area_piece_s": self._request_wait_area,
            "warehouse_stock_wait_area_piece_s": self._stock_wait_area,
            # V05 服务口径：逾期、流转、急单达成率，均以订单/需求原始时点为基准。
            "makespan_s": makespan,
            "makespan_censored_s": makespan_censored,
            "unfinished_released_orders": len(unfinished_released),
            "order_flow_time_mean_s": average(order_flow),
            "order_flow_time_max_s": max(order_flow) if order_flow else None,
            "tardy_order_count": len(tardy_orders),
            "tardy_order_ratio": len(tardy_orders) / len(completed) if completed else None,
            "order_tardiness_mean_s": average([o.completed_at_s - o.spec.due_time_s for o in tardy_orders]),
            "order_tardiness_total_s": sum(o.completed_at_s - o.spec.due_time_s for o in tardy_orders),
            "tardy_request_count": len(tardy_requests),
            "request_lateness_total_s": sum(r.completed_at_s - r.need_by_s for r in tardy_requests),
            "urgent_on_time_rate": (sum(o.spec.due_time_s is None or o.completed_at_s <= o.spec.due_time_s
                                        for o in completed_urgent) / len(completed_urgent)
                                    if completed_urgent else None),
            "generated_transport_tasks": len(self.tasks),
            "completed_transport_tasks": sum(t.status == "completed" for t in self.tasks.values()),
            "vehicle_count": len(self.vehicles),
            "vehicle_total_distance_m": total_distance,
            "vehicle_empty_distance_m": empty_distance,
            "vehicle_loaded_distance_m": loaded_distance,
            "empty_distance_ratio": empty_distance / total_distance if total_distance else 0.0,
            "vehicle_utilization": busy_time / (elapsed * len(self.vehicles))
                if elapsed and self.vehicles else 0.0,
            "vehicle_utilization_over_makespan": busy_time / (utilisation_basis * len(self.vehicles))
                if utilisation_basis and self.vehicles else 0.0,
            "traffic_reserved_route_count": self.reservations_created,
            "traffic_active_reservation_count": len(self.traffic_reservations),
            "traffic_pruned_reservation_count": self.reservations_pruned,
            "traffic_wait_s": traffic_wait,
            "dispatch_calls": self.dispatch_calls,
            "dispatch_candidates_evaluated": self.candidates_evaluated,
            "dispatch_candidate_hist": dict(self.dispatch_candidate_hist),
            "dispatch_multi_candidate_calls": self.rule_decision_calls,
            "rule_disagreement_calls": self.rule_disagreement_calls,
            "order_aging_per_s": self.config.order_aging_per_s,
            "fleet_assignment_policy": self.config.effective_dispatch_policy,
            "fleet_assignment_policy_configured": self.config.dispatch_policy,
            # V06 电量/充电/故障
            "battery_capacity_wh": self.battery.capacity_wh if self.battery else None,
            "energy_traction_wh": self.energy_traction_wh if self.battery else None,
            "energy_idle_wh": self.energy_idle_wh if self.battery else None,
            "energy_consumed_wh": (self.energy_traction_wh + self.energy_idle_wh) if self.battery else None,
            "energy_from_grid_wh": self.energy_from_grid_wh if self.battery else None,
            "energy_per_completed_unit_wh": (
                (self.energy_traction_wh + self.energy_idle_wh) / sum(o.completed_units for o in released)
                if self.battery and sum(o.completed_units for o in released) else None),
            "mean_soc_pct": (sum(self._soc_pct(v) for v in self.vehicles.values()) / len(self.vehicles)
                             if self.battery and self.vehicles else None),
            "min_soc_pct": (min(self._soc_pct(v) for v in self.vehicles.values())
                            if self.battery and self.vehicles else None),
            "charge_sessions": sum(v.charge_sessions for v in self.vehicles.values()),
            "charge_completed_sessions": sum(v.charge_completed_sessions for v in self.vehicles.values()),
            "charging_time_s": sum(v.charging_time_s for v in self.vehicles.values()),
            "charge_queue_wait_s": self.charge_queue_wait_s,
            "low_battery_blocked_dispatches": sum(v.low_battery_blocked for v in self.vehicles.values()),
            "energy_depleted_events": self.energy_depleted_events,
            "faults_enabled": bool(self.faults and self.faults.enabled),
            "fault_count": sum(v.fault_count for v in self.vehicles.values()),
            "cargo_fault_count": self.cargo_fault_count,
            "fault_downtime_s": sum(v.downtime_s for v in self.vehicles.values()),
            "mean_repair_time_s": (sum(v.downtime_s for v in self.vehicles.values())
                                   / sum(v.fault_count for v in self.vehicles.values())
                                   if sum(v.fault_count for v in self.vehicles.values()) else None),
            "starvation_during_fault_s": self.starvation_during_fault_s,
            "charger_count": len(self.chargers),
            "per_vehicle_metrics": {
                vehicle_id: {"state": vehicle.state, "total_distance_m": vehicle.total_distance_m,
                             "empty_distance_m": vehicle.empty_distance_m,
                             "loaded_distance_m": vehicle.loaded_distance_m,
                             "empty_distance_ratio": vehicle.empty_distance_m / vehicle.total_distance_m
                             if vehicle.total_distance_m else 0.0,
                             "busy_time_s": vehicle.busy_time_s, "idle_time_s": vehicle.idle_time_s,
                             "utilization": vehicle.busy_time_s / elapsed if elapsed else 0.0}
                for vehicle_id, vehicle in self.vehicles.items()},
            "warehouse_on_hand": dict(self.warehouse_inventory),
            "warehouse_reserved": dict(self.warehouse_reserved),
            "warehouse_slot_count": len(self.warehouse_slots),
            "warehouse_occupied_slots": sum(self._slot_used(slot_id) > 0 for slot_id in self.warehouse_slots),
            "warehouse_slot_occupancy_ratio": (
                sum(self._slot_used(slot_id) > 0 for slot_id in self.warehouse_slots) / len(self.warehouse_slots)
                if self.warehouse_slots else None),
            "warehouse_capacity_pieces": sum(slot["capacity_pieces"] for slot in self.warehouse_slots.values()),
            "warehouse_on_hand_pieces": sum(self.warehouse_inventory.values()),
            "warehouse_capacity_utilization_ratio": (
                sum(self.warehouse_inventory.values()) /
                sum(slot["capacity_pieces"] for slot in self.warehouse_slots.values())
                if self.warehouse_slots else None),
            "warehouse_slot_on_hand": {slot_id: dict(slot["on_hand"])
                                       for slot_id, slot in self.warehouse_slots.items()},
            "warehouse_slot_reserved": {slot_id: dict(slot["reserved_out"])
                                         for slot_id, slot in self.warehouse_slots.items()},
            "warehouse_time_avg_occupied_slots": self._warehouse_slot_occupied_area / elapsed
                if elapsed and self.warehouse_slots else None,
            "warehouse_time_avg_slot_occupancy_ratio": self._warehouse_slot_occupied_area /
                (elapsed * len(self.warehouse_slots)) if elapsed and self.warehouse_slots else None,
            "warehouse_time_avg_capacity_utilization_ratio": self._warehouse_slot_capacity_area / elapsed
                if elapsed and self.warehouse_slots else None,
            "station_on_hand": {sid: dict(s.inventory) for sid, s in self.stations.items()},
            "station_incoming_reserved": {sid: dict(s.reserved_in) for sid, s in self.stations.items()},
            "material_issued_to_processing": dict(self.issued_to_processing),
            "mean_warehouse_on_hand": {m: area / elapsed if elapsed else self.warehouse_inventory[m]
                                       for m, area in self._warehouse_areas.items()},
            "mean_station_on_hand": {sid: {m: self._station_areas[sid, m] / elapsed if elapsed else s.inventory[m]
                                           for m in s.inventory} for sid, s in self.stations.items()},
            "scope": scope,
            "parameter_status": "可配置验证算例；非企业实测；不表示已实现项目40%或80%指标",
        }

    def export(self, output_dir: str | Path) -> None:
        self.check_invariants()
        root = Path(output_dir)
        root.mkdir(parents=True, exist_ok=True)

        def write_json(name, data):
            (root / name).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

        def write_csv(name, rows, fallback_fields):
            fields = list(dict.fromkeys(key for row in rows for key in row)) or fallback_fields
            with (root / name).open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)

        write_json("config_resolved.json", self.config.to_dict())
        metrics = self.metrics()
        write_json("metrics.json", metrics)
        with (root / "events.jsonl").open("w", encoding="utf-8") as f:
            for event in self.events:
                f.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
        write_csv("orders.csv", [{**asdict(o.spec), "released": o.released, "started_units": o.started_units,
                  "completed_units": o.completed_units, "completed_at_s": o.completed_at_s} for o in self.orders.values()], ["order_id"])
        write_csv("requests.csv", [{**asdict(r), "outstanding_quantity": r.outstanding,
                  "unallocated_quantity": r.unallocated} for r in self.requests.values()], ["request_id"])
        write_csv("transports.csv", [asdict(t) for t in self.tasks.values()], ["task_id"])
        write_csv("timeline.csv", self.timeline, ["time_s"])
        inventories = [{"location": "warehouse", "material_id": m, "on_hand": q,
                        "reserved_out": self.warehouse_reserved[m], "reserved_in": 0}
                       for m, q in self.warehouse_inventory.items()]
        if self.has_warehouse_slots:
            inventories += [{"location": f"warehouse_slot:{slot_id}", "slot_id": slot_id,
                             "material_id": m, "on_hand": q,
                             "reserved_out": slot["reserved_out"][m], "reserved_in": 0,
                             "capacity_pieces": slot["capacity_pieces"]}
                            for slot_id, slot in self.warehouse_slots.items()
                            for m, q in slot["on_hand"].items()]
        inventories += [{"location": sid, "material_id": m, "on_hand": q,
                         "reserved_out": 0, "reserved_in": station.reserved_in[m]}
                        for sid, station in self.stations.items() for m, q in station.inventory.items()]
        write_csv("inventory.csv", inventories, ["location", "material_id", "on_hand"])
        (root / "map.svg").write_text(self.layout.svg(self.vehicle, self.warehouse_slots, self.vehicles), encoding="utf-8")
        # V08：多粒度拓扑地图（节点-边）与可视化
        try:
            from .supply_topology import TopologyMap
            topology = TopologyMap(self.config)
            write_json("topology.json", topology.to_dict())
            topology.render_svg(root / "map_topology.svg")
            topology.render_png(root / "map_topology.png")
        except Exception as exc:  # 拓扑图失败不应让整次导出失败
            self._log("topology_export_failed", error=str(exc))
        summary_rows = [("实际加工完成件数", metrics["completed_units"]),
                        ("缺料停工（各工位秒数之和）", metrics["material_starvation_station_seconds"]),
                        ("仓库缺货等待数量", metrics["warehouse_stock_blocked_request_quantity"]),
                        ("未完成补货需求", metrics["open_requests"]),
                        ("总行驶距离（米）", metrics["vehicle_total_distance_m"]),
                        ("空驶距离比", metrics["empty_distance_ratio"])]
        if self.has_warehouse_slots:
            summary_rows += [("仓库货位占用率", metrics["warehouse_slot_occupancy_ratio"]),
                             ("仓库容量利用率", metrics["warehouse_capacity_utilization_ratio"])]
        if self.battery is not None:
            summary_rows += [("总耗电（Wh）", round(metrics["energy_consumed_wh"], 1)),
                             ("电网取电（Wh）", round(metrics["energy_from_grid_wh"], 1)),
                             ("单位产出耗电（Wh/件）", metrics["energy_per_completed_unit_wh"]),
                             ("充电次数", metrics["charge_sessions"]),
                             ("充电排队等待（秒）", round(metrics["charge_queue_wait_s"], 1)),
                             ("最低电量（%）", round(metrics["min_soc_pct"], 1))]
        if self.faults and self.faults.enabled:
            summary_rows += [("AMR故障次数", metrics["fault_count"]),
                             ("带货故障次数", metrics["cargo_fault_count"]),
                             ("故障停机（秒）", round(metrics["fault_downtime_s"], 1)),
                             ("平均修复时间（秒）", metrics["mean_repair_time_s"]),
                             ("故障关联缺料停工（秒）", round(metrics["starvation_during_fault_s"], 1))]
        body = ''.join(f'<tr><th>{escape(label)}</th><td>{value}</td></tr>' for label, value in summary_rows)
        version_label = ("V06能耗与故障" if self.model_version == MODEL_VERSION_V06 else
                         "V03多AMR与交通预约" if self.fleet_mode else
                         "V02仓内货位与路网" if self.has_warehouse_slots else "V01业务闭环")
        html = (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>AMR供料{version_label}验证报告</title>'
                '<style>body{font:16px/1.7 system-ui,sans-serif;max-width:1000px;margin:32px auto;padding:0 20px;color:#172033}'
                'table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ccd4df;padding:8px;text-align:left}'
                'svg{max-height:420px;width:100%}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>'
                f'<h1>AMR供料{version_label}：{escape(self.config.scenario_name)}</h1>'
                '<p>验证算例：订单→开工领料→库存阈值补货→仓库取料→工位到料。图为运行结束状态；过程见timeline.csv和events.jsonl。</p>'
                + (('<p>多AMR；仓内货位、栅格时间预约和任务匹配已建模。货位占用率/容量利用率、路径距离和交通等待分别统计，尚不代表动态重规划、充电、能耗或强化学习。</p>'
                  if self.fleet_mode else
                  '<p>单AMR；仓内货位库存、容量、取料位置和栅格路径已建模。货位占用率/容量利用率与路径距离分别统计，尚不代表多车交通、货位优化、充电、急单策略或强化学习。</p>'
                  if self.has_warehouse_slots else
                  '<p>单AMR、逻辑中央仓，不代表已完成集群算法、货位优化、空间利用率或强化学习。</p>'))
                + f'<table>{body}</table>{self.layout.svg(self.vehicle, self.warehouse_slots, self.vehicles)}<h2>参数来源与假设</h2><pre>'
                + escape(json.dumps(self.config.parameter_sources, ensure_ascii=False, indent=2))
                + '</pre><p>同目录包含配置、逐事件记录、订单、需求、运输、库存与指标。horizon_complete只表示时域结束，不代表全部订单完成。</p></html>')
        (root / "report.html").write_text(html, encoding="utf-8")






























































