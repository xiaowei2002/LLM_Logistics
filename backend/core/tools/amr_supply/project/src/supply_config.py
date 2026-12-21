"""供料算例配置。

V01 允许把中央仓建模成一个库存点；V02 在同一配置接口中增加仓内货位。
这样旧配置仍可直接运行，新配置可以表达货位容量、位置和货位级库存。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
import json
import math
from pathlib import Path
from typing import Any

Point = tuple[int, int]

# V05：五条非学习派单基线。legacy_fifo仅作为旧配置别名保留，映射到V03的字典序规则。
DISPATCH_POLICIES = frozenset({
    "global_lexicographic", "fifo", "nearest_vehicle", "earliest_need", "min_coverage",
    "starvation_first", "legacy_fifo", "random_vehicle", "shortest_task",
    "npr", "mtt", "lit", "mup", "mpp", "least_slack", "wip_first", "urgent_first", "feed_starved",
})
DISPATCH_ALIASES = {"legacy_fifo": "global_lexicographic"}


def _integer(value: Any, name: str, minimum: int = 0) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name}必须是大于等于{minimum}的整数")


def _number(value: Any, name: str, *, positive: bool = False) -> None:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or (value <= 0 if positive else value < 0)):
        raise ValueError(f"{name}必须是{'正' if positive else '非负'}有限数值")


def _identifier(value: Any, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name}必须是非空字符串")


@dataclass(frozen=True)
class SupplyMaterialSpec:
    material_id: str
    label: str
    unit: str = "piece"
    # V16：单件重量（kg）。用于按 AMR 载重折算每趟可装件数；默认 1kg 保持旧配置行为。
    weight_kg: float = 1.0
    # V17：每箱件数；>1 时补货与运输按整箱取放（不做逐箱事件）
    bin_pieces: int = 1


@dataclass(frozen=True)
class SupplyProductSpec:
    product_id: str
    label: str
    # 表示当前加工单元每件输出需要领用的输入，不默认代表整车/整厂BOM。
    material_requirements: dict[str, int]


@dataclass(frozen=True)
class SupplyStationSpec:
    station_id: str
    label: str
    position: Point
    processing_times_s: dict[str, float]
    inventory_capacity: dict[str, int]
    initial_inventory: dict[str, int]
    reorder_points: dict[str, int]
    target_stocks: dict[str, int]
    # V13：本工位产出的半成品物料（流水线上一道工序的 WIP）；终检工位为 None
    produces: str | None = None
    # V13：产出缓存容量，防止上游无限生产
    output_capacity: int = 2


@dataclass(frozen=True)
class SupplyOrderSpec:
    order_id: str
    station_id: str
    product_id: str
    quantity: int
    release_time_s: float
    due_time_s: float | None = None
    priority: int = 0
    urgent: bool = False


@dataclass(frozen=True)
class SupplyInboundSpec:
    receipt_id: str
    material_id: str
    quantity: int
    arrival_time_s: float
    # V02：指定入库货位；为空时由仿真器按剩余容量自动分配。
    slot_id: str | None = None


@dataclass(frozen=True)
class SupplyWarehouseSlotSpec:
    """仓内一个可由AMR到达的存储货位/取料服务点。"""

    slot_id: str
    position: Point
    capacity_pieces: int
    initial_inventory: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class SupplyWarehouseSpec:
    position: Point
    initial_inventory: dict[str, int]
    # V01为空；V02非空时，initial_inventory必须等于各货位库存之和。
    slots: tuple[SupplyWarehouseSlotSpec, ...] = ()


@dataclass(frozen=True)
class SupplyVehicleSpec:
    home_position: Point
    capacity_pieces: int = 6
    # V16：额定载重（kg）。>0 时每趟件数还受 floor(capacity_kg / 单件重量) 限制；0 表示不限制。
    capacity_kg: float = 0.0
    # V17：每趟最多箱数；0 表示不限制
    capacity_bins: int = 0
    # V18：上下料时间的均匀抖动上界（秒）：实际 = base + U(0, jitter)
    service_jitter_s: float = 0.0
    speed_m_s: float = 1.0
    pickup_time_s: float = 2.0
    dropoff_time_s: float = 2.0
    vehicle_id: str = "AMR_01"


@dataclass(frozen=True)
class SupplyGridSpec:
    width: int
    height: int
    cell_size_m: float
    obstacles: tuple[Point, ...] = ()
    # V36：主干道单向双路径——每条车道行只允许一个水平方向（+1 向东，-1 向西）
    lane_rows: tuple[tuple[int, int], ...] = ()
    # 路口单元：在主干道行上允许垂直进出的位置
    intersection_cells: tuple[Point, ...] = ()
    # 车道约束只作用于该 x 及右侧（避免限制仓库内部通行）
    lane_min_x: int = 0


@dataclass(frozen=True)
class SupplyChargerSpec:
    """V06：充电位。同一充电位同一时刻只能停一台车（由节点时间预约保证）。"""

    charger_id: str
    position: Point
    power_w: float = 2400.0
    # 充电机效率：从电网取1 Wh，实际进入电池 efficiency Wh。
    efficiency: float = 0.9


@dataclass(frozen=True)
class SupplyBatterySpec:
    """V06：电池与能耗参数。

    能耗按“移动距离×单位里程能耗 + 非充电停留时间的待机功耗”计；
    充电按“充电功率×效率”补回电池。容量/功率均为可配置假设值。
    """

    capacity_wh: float = 1200.0
    energy_per_m_wh: float = 12.0
    idle_power_w: float = 40.0
    # 低于该电量且空闲时去充电（机会充电）。
    charge_threshold_pct: float = 25.0
    # 充到该电量离开充电位。
    charge_target_pct: float = 90.0
    # 绝对下限：低于该电量不允许再被派运输任务（只能去充电）。
    reserve_pct: float = 12.0


@dataclass(frozen=True)
class SupplyFaultSpec:
    """V06：AMR 随机故障。指数间隔 + 对数正态修复时长，按 seed 可复现。"""

    enabled: bool = False
    mtbf_s: float = 3600.0
    mttr_mean_s: float = 300.0
    mttr_sigma: float = 0.45
    # V18：按论文口径支持"均匀故障间隔 + 正态修复(可截断)"；默认0表示沿用指数/对数正态
    mtbf_min_s: float = 0.0
    mtbf_max_s: float = 0.0
    repair_dist: str = "lognormal"
    mttr_min_s: float = 0.0
    mttr_max_s: float = 0.0
    seed: int = 0
    # 故障时是否允许带货；为 True 时货物留在车上，修复后继续送，不回仓瞬移。
    keep_cargo: bool = True


@dataclass(frozen=True)
class SupplyConfig:
    scenario_name: str
    horizon_s: float
    materials: tuple[SupplyMaterialSpec, ...]
    products: tuple[SupplyProductSpec, ...]
    stations: tuple[SupplyStationSpec, ...]
    orders: tuple[SupplyOrderSpec, ...]
    warehouse: SupplyWarehouseSpec
    vehicle: SupplyVehicleSpec
    grid: SupplyGridSpec
    inbound_receipts: tuple[SupplyInboundSpec, ...] = ()
    # V03：为空时沿用V01/V02单AMR；非空时作为车队配置。
    vehicles: tuple[SupplyVehicleSpec, ...] = ()
    # V04：车队任务分配基线。默认值取V03唯一规则（global_lexicographic），
    # 保证任何未写该字段的V03旧配置行为不变；legacy_fifo为别名，同样映射到该规则。
    dispatch_policy: str = "global_lexicographic"
    # V05：普通订单等待老化，单位“优先级/秒”。0表示不老化（与V04排序完全一致）。
    order_aging_per_s: float = 0.0
    # V05：急单的固定优先级加成。默认取大数，使带/不带aging时都严格高于普通单。
    urgent_priority_boost: float = 1000000.0
    # V06：充电位、电池与故障。默认全关，旧配置行为不变。
    chargers: tuple[SupplyChargerSpec, ...] = ()
    battery: SupplyBatterySpec | None = None
    faults: SupplyFaultSpec | None = None
    # V17：加工设备故障（与AMR故障分开配置）
    machine_faults: SupplyFaultSpec | None = None
    # V15：路径规划器。"uniform"=BFS等速（默认，保持旧配置行为）；"astar"=时间代价A*（含转向惩罚/动力学）
    path_planner: str = "uniform"
    # V21：预热窗口（秒）。只统计该时刻之后的缺料停工，排除空线填充的暂态
    warmup_s: float = 0.0
    # V22：半成品固定批量转运（件/趟）；0 表示沿用逐单需求公式
    wip_batch: int = 0
    # V33：物料齐套才释放工单（看板拉动），未齐套的工单留在待释放队列，不算停线
    material_gated_release: bool = False
    # V36：路口锁区占用延长（秒），给路口协调留出安全时隙
    intersection_hold_s: float = 0.0
    # V45：只统计"已开工工位"的缺料；未开工前的等待单独计入 pre_start_wait_s
    count_after_start_only: bool = False
    # V45：首次开工前要求的最低半成品缓冲（看板量），避免开一下停一下
    start_min_wip: int = 1
    # V47：WIP 按设备缓存目标补货（忽略当前订单剩余量），让批量/缓存真正生效
    wip_buffer_target: bool = False
    # V48：滚动预约窗口（格数），0 表示整条路径一次性预约
    reservation_window_cells: int = 0
    fast_dispatch_estimate: bool = False
    lane_directions: dict = field(default_factory=dict)
    # V49：路口附近的滚动窗口（格数），0 表示与直道相同
    reservation_intersection_window_cells: int = 0
    schema_version: int = 1
    parameter_sources: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _identifier(self.scenario_name, "scenario_name")
        _number(self.horizon_s, "horizon_s", positive=True)
        if self.dispatch_policy not in DISPATCH_POLICIES:
            raise ValueError(f"dispatch_policy必须是{'/'.join(sorted(DISPATCH_POLICIES))}之一")
        if self.path_planner not in {"uniform", "astar"}:
            raise ValueError("path_planner必须是uniform或astar")
        _number(self.warmup_s, "warmup_s")
        if self.warmup_s < 0:
            raise ValueError("warmup_s不得为负")
        if type(self.start_min_wip) is not int or self.start_min_wip < 1:
            raise ValueError("start_min_wip必须是>=1的整数")
        if type(self.count_after_start_only) is not bool:
            raise ValueError("count_after_start_only必须是布尔值")
        _number(self.intersection_hold_s, "intersection_hold_s")
        if self.intersection_hold_s < 0:
            raise ValueError("intersection_hold_s不得为负")
        if type(self.material_gated_release) is not bool:
            raise ValueError("material_gated_release必须是布尔值")
        if type(self.wip_batch) is not int or self.wip_batch < 0:
            raise ValueError("wip_batch必须是非负整数")
        _number(self.order_aging_per_s, "order_aging_per_s")
        _number(self.urgent_priority_boost, "urgent_priority_boost")
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("仅支持供料配置schema_version=1")
        for name, objects, key in (("materials", self.materials, "material_id"),
                                   ("products", self.products, "product_id"),
                                   ("stations", self.stations, "station_id"),
                                   ("orders", self.orders, "order_id"),
                                   ("inbound_receipts", self.inbound_receipts, "receipt_id")):
            if name in {"materials", "products", "stations"} and not objects:
                raise ValueError(f"{name}不能为空")
            values = [getattr(obj, key) for obj in objects]
            for value in values:
                _identifier(value, key)
            if len(values) != len(set(values)):
                raise ValueError(f"{name}含重复ID")
        mids = {m.material_id for m in self.materials}
        products = {p.product_id: p for p in self.products}
        stations = {s.station_id: s for s in self.stations}
        for m in self.materials:
            if m.unit != "piece":
                raise ValueError("V01载荷按件数计量，物料unit暂只支持piece")
            _number(m.weight_kg, f"materials.{m.material_id}.weight_kg", positive=True)
            _integer(m.bin_pieces, f"materials.{m.material_id}.bin_pieces", 1)

        def quantities(mapping, name, *, positive=False):
            if not isinstance(mapping, dict) or set(mapping) - mids:
                raise ValueError(f"{name}含未知物料或不是字典")
            for mid, value in mapping.items():
                _integer(value, f"{name}.{mid}", 1 if positive else 0)

        for p in self.products:
            if not p.material_requirements:
                raise ValueError("产品必须明确当前加工操作的输入物料")
            quantities(p.material_requirements, p.product_id, positive=True)
        quantities(self.warehouse.initial_inventory, "warehouse.initial_inventory")
        slot_ids = [slot.slot_id for slot in self.warehouse.slots]
        for slot_id in slot_ids:
            _identifier(slot_id, "warehouse.slot_id")
        if len(slot_ids) != len(set(slot_ids)):
            raise ValueError("仓库货位含重复ID")
        slot_inventory_totals = {mid: 0 for mid in mids}
        for slot in self.warehouse.slots:
            _integer(slot.capacity_pieces, f"warehouse.slots.{slot.slot_id}.capacity_pieces", 1)
            quantities(slot.initial_inventory, f"warehouse.slots.{slot.slot_id}.initial_inventory")
            if sum(slot.initial_inventory.values()) > slot.capacity_pieces:
                raise ValueError(f"仓库货位{slot.slot_id}初始库存超过容量")
            for mid, quantity in slot.initial_inventory.items():
                slot_inventory_totals[mid] += quantity
        if self.warehouse.slots and slot_inventory_totals != {
                mid: self.warehouse.initial_inventory.get(mid, 0) for mid in mids}:
            raise ValueError("启用仓内货位时，warehouse.initial_inventory必须等于各货位初始库存之和")
        for s in self.stations:
            if (not isinstance(s.processing_times_s, dict) or not s.processing_times_s
                    or set(s.processing_times_s) - set(products)):
                raise ValueError(f"工位{s.station_id}的可加工产品无效")
            for pid, duration in s.processing_times_s.items():
                _number(duration, f"{s.station_id}.{pid}.processing_time_s", positive=True)
            used = {mid for pid in s.processing_times_s for mid in products[pid].material_requirements}
            for name in ("inventory_capacity", "initial_inventory", "reorder_points", "target_stocks"):
                quantities(getattr(s, name), f"{s.station_id}.{name}")
            if any(set(getattr(s, name)) != used for name in
                   ("inventory_capacity", "reorder_points", "target_stocks")):
                raise ValueError(f"工位{s.station_id}容量和补货规则必须覆盖且仅覆盖该工位用料")
            if set(s.initial_inventory) - used:
                raise ValueError(f"工位{s.station_id}初始库存包含不使用的物料")
            for mid in used:
                capacity = s.inventory_capacity[mid]
                target, reorder = s.target_stocks[mid], s.reorder_points[mid]
                required = max(products[pid].material_requirements.get(mid, 0) for pid in s.processing_times_s)
                if not (0 <= reorder < target <= capacity and target >= required
                        and s.initial_inventory.get(mid, 0) <= capacity):
                    raise ValueError(f"工位{s.station_id}/{mid}须满足0<=补货点<目标<=容量，目标足够一次加工")
        for o in self.orders:
            if o.station_id not in stations or o.product_id not in stations[o.station_id].processing_times_s:
                raise ValueError(f"订单{o.order_id}的工位/产品不兼容")
            _integer(o.quantity, f"{o.order_id}.quantity", 1)
            _number(o.release_time_s, f"{o.order_id}.release_time_s")
            _integer(o.priority, f"{o.order_id}.priority")
            if type(o.urgent) is not bool:
                raise ValueError(f"{o.order_id}.urgent必须是布尔值")
            if o.due_time_s is not None:
                _number(o.due_time_s, f"{o.order_id}.due_time_s")
                if o.due_time_s < o.release_time_s:
                    raise ValueError("订单交期不得早于释放时刻")
        for receipt in self.inbound_receipts:
            if receipt.material_id not in mids:
                raise ValueError("入库事件含未知物料")
            _integer(receipt.quantity, "receipt.quantity", 1)
            _number(receipt.arrival_time_s, "receipt.arrival_time_s")
            if receipt.slot_id is not None and receipt.slot_id not in slot_ids:
                raise ValueError("入库事件指定了未知仓库货位")
        _integer(self.vehicle.capacity_pieces, "vehicle.capacity_pieces", 1)
        _number(self.vehicle.capacity_kg, "vehicle.capacity_kg")
        if self.vehicle.capacity_kg < 0:
            raise ValueError("vehicle.capacity_kg不得为负")
        if type(self.vehicle.capacity_bins) is not int or self.vehicle.capacity_bins < 0:
            raise ValueError("vehicle.capacity_bins必须是非负整数")
        _number(self.vehicle.service_jitter_s, "vehicle.service_jitter_s")
        if self.vehicle.service_jitter_s < 0:
            raise ValueError("vehicle.service_jitter_s不得为负")
        _number(self.vehicle.speed_m_s, "vehicle.speed_m_s", positive=True)
        _number(self.vehicle.pickup_time_s, "vehicle.pickup_time_s")
        _number(self.vehicle.dropoff_time_s, "vehicle.dropoff_time_s")
        vehicle_specs = self.vehicles or (self.vehicle,)
        vehicle_ids = [v.vehicle_id for v in vehicle_specs]
        for vehicle_id in vehicle_ids:
            _identifier(vehicle_id, "vehicle.vehicle_id")
        if len(vehicle_ids) != len(set(vehicle_ids)):
            raise ValueError("AMR车队含重复vehicle_id")
        for vehicle in vehicle_specs:
            _integer(vehicle.capacity_pieces, f"vehicle[{vehicle.vehicle_id}].capacity_pieces", 1)
            _number(vehicle.capacity_kg, f"vehicle[{vehicle.vehicle_id}].capacity_kg")
            if vehicle.capacity_kg < 0:
                raise ValueError("vehicle.capacity_kg不得为负")
            if type(vehicle.capacity_bins) is not int or vehicle.capacity_bins < 0:
                raise ValueError("vehicle.capacity_bins必须是非负整数")
            _number(vehicle.service_jitter_s, f"vehicle[{vehicle.vehicle_id}].service_jitter_s")
            if vehicle.service_jitter_s < 0:
                raise ValueError("vehicle.service_jitter_s不得为负")
            _number(vehicle.speed_m_s, f"vehicle[{vehicle.vehicle_id}].speed_m_s", positive=True)
            _number(vehicle.pickup_time_s, f"vehicle[{vehicle.vehicle_id}].pickup_time_s")
            _number(vehicle.dropoff_time_s, f"vehicle[{vehicle.vehicle_id}].dropoff_time_s")
        _integer(self.grid.width, "grid.width", 2)
        _integer(self.grid.height, "grid.height", 2)
        _number(self.grid.cell_size_m, "grid.cell_size_m", positive=True)

        def point(value, name):
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise ValueError(f"{name}必须是[x,y]")
            for coordinate in value:
                _integer(coordinate, name)
            if not (value[0] < self.grid.width and value[1] < self.grid.height):
                raise ValueError(f"{name}越出地图")

        for p in self.grid.obstacles:
            point(p, "grid.obstacle")
        if len(self.grid.obstacles) != len(set(map(tuple, self.grid.obstacles))):
            raise ValueError("地图障碍坐标重复")
        service = [tuple(self.warehouse.position), *(tuple(s.position) for s in self.stations)]
        if len(service) != len(set(service)):
            raise ValueError("仓库和工位服务点必须区分")
        slot_positions = [tuple(slot.position) for slot in self.warehouse.slots]
        if len(slot_positions) != len(set(slot_positions)):
            raise ValueError("仓库货位服务点坐标不得重复")
        if set(slot_positions) & set(tuple(p) for p in service):
            raise ValueError("仓库货位不得与仓库入口或工位服务点重合")
        for p in [*service, *slot_positions, self.vehicle.home_position]:
            point(p, "service/home position")
            if tuple(p) in set(map(tuple, self.grid.obstacles)):
                raise ValueError("服务点或停车点落在障碍物上")
        for vehicle in self.vehicles:
            point(vehicle.home_position, f"vehicle[{vehicle.vehicle_id}].home_position")
            if tuple(vehicle.home_position) in set(map(tuple, self.grid.obstacles)):
                raise ValueError("AMR停车点落在障碍物上")
        if not isinstance(self.parameter_sources, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) for k, v in self.parameter_sources.items()):
            raise ValueError("parameter_sources必须是字符串映射")
        self._validate_energy_and_faults(point)

    def _validate_energy_and_faults(self, point) -> None:
        """V06：充电位、电池与故障参数。未配置时完全不改变旧行为。"""
        if self.chargers:
            if self.battery is None:
                raise ValueError("配置了chargers就必须同时配置battery")
            if len(self.chargers) != len({c.charger_id for c in self.chargers}):
                raise ValueError("充电位ID重复")
            if len({tuple(c.position) for c in self.chargers}) != len(self.chargers):
                raise ValueError("充电位坐标重复")
            for charger in self.chargers:
                _identifier(charger.charger_id, "charger.charger_id")
                _number(charger.power_w, f"charger[{charger.charger_id}].power_w", positive=True)
                _number(charger.efficiency, f"charger[{charger.charger_id}].efficiency", positive=True)
                if charger.efficiency > 1:
                    raise ValueError("充电效率不能大于1")
                point(charger.position, f"charger[{charger.charger_id}].position")
                if tuple(charger.position) in {tuple(p) for p in self.grid.obstacles}:
                    raise ValueError(f"充电位{charger.charger_id}落在障碍物上")
            reserved_points = ({tuple(self.warehouse.position)}
                               | {tuple(s.position) for s in self.stations}
                               | {tuple(slot.position) for slot in self.warehouse.slots})
            if {tuple(c.position) for c in self.chargers} & reserved_points:
                raise ValueError("充电位不得与仓库入口/货位/工位服务点重合")
        elif self.battery is not None:
            raise ValueError("配置了battery就必须至少配置一个charger")

        if self.battery is not None:
            battery = self.battery
            _number(battery.capacity_wh, "battery.capacity_wh", positive=True)
            _number(battery.energy_per_m_wh, "battery.energy_per_m_wh", positive=True)
            _number(battery.idle_power_w, "battery.idle_power_w")
            for name in ("charge_threshold_pct", "charge_target_pct", "reserve_pct"):
                value = getattr(battery, name)
                _number(value, f"battery.{name}", positive=True)
                if value > 100:
                    raise ValueError(f"battery.{name}不能大于100")
            if not (battery.reserve_pct < battery.charge_threshold_pct < battery.charge_target_pct):
                raise ValueError("须满足 reserve_pct < charge_threshold_pct < charge_target_pct")

        if self.faults is not None:
            faults = self.faults
            if type(faults.enabled) is not bool:
                raise ValueError("faults.enabled必须是布尔值")
            if faults.enabled:
                _number(faults.mtbf_s, "faults.mtbf_s", positive=True)
                _number(faults.mttr_mean_s, "faults.mttr_mean_s", positive=True)
                _number(faults.mttr_sigma, "faults.mttr_sigma")
                _integer(faults.seed, "faults.seed")
                if type(faults.keep_cargo) is not bool:
                    raise ValueError("faults.keep_cargo必须是布尔值")
                self._validate_fault_distribution(faults, "faults")

        if self.machine_faults is not None:
            machine_faults = self.machine_faults
            if type(machine_faults.enabled) is not bool:
                raise ValueError("machine_faults.enabled必须是布尔值")
            if machine_faults.enabled:
                _number(machine_faults.mtbf_s, "machine_faults.mtbf_s", positive=True)
                _number(machine_faults.mttr_mean_s, "machine_faults.mttr_mean_s", positive=True)
                _number(machine_faults.mttr_sigma, "machine_faults.mttr_sigma")
                _integer(machine_faults.seed, "machine_faults.seed")
                self._validate_fault_distribution(machine_faults, "machine_faults")

    @staticmethod
    def _validate_fault_distribution(spec: "SupplyFaultSpec", name: str) -> None:
        if spec.mtbf_max_s:
            _number(spec.mtbf_min_s, f"{name}.mtbf_min_s", positive=True)
            _number(spec.mtbf_max_s, f"{name}.mtbf_max_s", positive=True)
            if spec.mtbf_min_s >= spec.mtbf_max_s:
                raise ValueError(f"{name}.mtbf_min_s必须小于mtbf_max_s")
        if spec.repair_dist not in {"lognormal", "normal"}:
            raise ValueError(f"{name}.repair_dist必须是lognormal或normal")

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def effective_dispatch_policy(self) -> str:
        """把legacy_fifo等别名归一到实际执行的规则名。"""
        return DISPATCH_ALIASES.get(self.dispatch_policy, self.dispatch_policy)

    @classmethod
    def from_dict(cls, data: dict) -> "SupplyConfig":
        if not isinstance(data, dict):
            raise ValueError("配置根节点必须是对象")
        unknown = set(data) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"未知供料配置字段: {sorted(unknown)}")
        args = dict(data)
        for name, constructor in (("materials", SupplyMaterialSpec), ("products", SupplyProductSpec),
                                  ("stations", SupplyStationSpec), ("orders", SupplyOrderSpec),
                                  ("inbound_receipts", SupplyInboundSpec)):
            args[name] = tuple(constructor(**{**obj, **({"position": tuple(obj["position"])}
                              if name == "stations" else {})}) for obj in data.get(name, []))
        warehouse_data = dict(data["warehouse"])
        warehouse_data["position"] = tuple(warehouse_data["position"])
        warehouse_data["slots"] = tuple(
            SupplyWarehouseSlotSpec(**{**slot, "position": tuple(slot["position"])})
            for slot in warehouse_data.get("slots", [])
        )
        args["warehouse"] = SupplyWarehouseSpec(**warehouse_data)
        args["vehicle"] = SupplyVehicleSpec(**{**data["vehicle"], "home_position": tuple(data["vehicle"]["home_position"])})
        args["vehicles"] = tuple(
            SupplyVehicleSpec(**{**vehicle, "home_position": tuple(vehicle["home_position"])})
            for vehicle in data.get("vehicles", [])
        )
        args["grid"] = SupplyGridSpec(**{**data["grid"], "obstacles": tuple(map(tuple, data["grid"].get("obstacles", [])))})
        args["chargers"] = tuple(
            SupplyChargerSpec(**{**charger, "position": tuple(charger["position"])})
            for charger in data.get("chargers", [])
        )
        args["battery"] = SupplyBatterySpec(**data["battery"]) if data.get("battery") else None
        args["faults"] = SupplyFaultSpec(**data["faults"]) if data.get("faults") else None
        args["machine_faults"] = (SupplyFaultSpec(**data["machine_faults"])
                                  if data.get("machine_faults") else None)
        return cls(**args)

    @classmethod
    def load(cls, path: str | Path) -> "SupplyConfig":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8-sig")))





















