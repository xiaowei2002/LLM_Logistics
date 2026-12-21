"""供料业务运行实体；订单、补货需求、运输任务分别记录。"""
from __future__ import annotations

from dataclasses import dataclass, field
from .supply_config import Point, SupplyOrderSpec, SupplyStationSpec


@dataclass
class SupplyOrder:
    spec: SupplyOrderSpec
    released: bool = False
    started_units: int = 0
    completed_units: int = 0
    completed_at_s: float | None = None


@dataclass
class SupplyStation:
    spec: SupplyStationSpec
    inventory: dict[str, int]
    reserved_in: dict[str, int]
    state: str = "idle_no_order"
    current_order_id: str | None = None
    finishes_at_s: float | None = None
    missing_materials: tuple[str, ...] = ()
    # V13：本工位产出的半成品缓存（被下游取走后减少）
    output: dict[str, int] = field(default_factory=dict)
    output_reserved: dict[str, int] = field(default_factory=dict)
    processing_time_s: float = 0.0
    material_starved_time_s: float = 0.0
    idle_no_order_time_s: float = 0.0
    completed_units: int = 0
    # V17：加工设备故障（设备级动态扰动）
    faulted_until_s: float | None = None
    fault_started_s: float | None = None
    paused_remaining_s: float | None = None
    fault_time_s: float = 0.0
    fault_count: int = 0
    # V24：缺料原因拆分——物料是否已经在路上（有在途补货）
    # V32：是否已经开工过——未开工前的"等料"不算停线，属于还没轮到
    has_started: bool = False
    pre_start_wait_s: float = 0.0
    waiting_in_transit: bool = False
    starved_in_transit_time_s: float = 0.0
    starved_no_request_time_s: float = 0.0
    # V25：缺料来源拆分——等上游半成品 vs 等仓库零件
    waiting_on_wip: bool = False
    starved_wip_time_s: float = 0.0
    starved_part_time_s: float = 0.0
    # V31：等WIP时上游是否其实有货（区分"上游没产出"与"有货没送到"）
    starved_wip_has_stock_s: float = 0.0
    starved_wip_no_stock_s: float = 0.0


@dataclass
class SupplyRequest:
    request_id: int
    station_id: str
    material_id: str
    quantity: int
    created_at_s: float
    need_by_s: float
    # V05：按“线边实物（不含已承诺补货）”推算的耗尽时刻，供min_coverage基线使用。
    stockout_at_s: float | None = None
    # V13：补货来源。slot=仓库货位；station=上游工位的产出缓存
    source_kind: str = "slot"
    source_station_id: str | None = None
    # V05：该需求所服务的订单中最高的优先级/是否急单，供加权迟到匹配使用。
    priority: int = 0
    urgent: bool = False
    delivered_quantity: int = 0
    allocated_quantity: int = 0
    first_assigned_at_s: float | None = None
    completed_at_s: float | None = None
    waiting_stock: bool = False

    @property
    def outstanding(self) -> int:
        return self.quantity - self.delivered_quantity

    @property
    def unallocated(self) -> int:
        return self.outstanding - self.allocated_quantity


@dataclass
class SupplyTransport:
    task_id: int
    request_id: int
    material_id: str
    quantity: int
    station_id: str
    assigned_at_s: float
    status: str = "assigned"
    picked_at_s: float | None = None
    completed_at_s: float | None = None
    # V02：任务被分配到的实际仓库货位；V01逻辑中央仓时为空。
    source_slot_id: str | None = None
    # V13：上游工位（取半成品时）
    source_station_id: str | None = None
    source_position: Point | None = None
    vehicle_id: str = "AMR_01"


@dataclass
class SupplyMotion:
    path: tuple[Point, ...]
    travelled_m: float = 0.0


@dataclass
class SupplyVehicle:
    position: Point
    state: str = "idle"
    task_id: int | None = None
    cargo_material_id: str | None = None
    cargo_quantity: int = 0
    motion: SupplyMotion | None = None
    total_distance_m: float = 0.0
    empty_distance_m: float = 0.0
    loaded_distance_m: float = 0.0
    busy_time_s: float = 0.0
    idle_time_s: float = 0.0
    # V06：电量、充电与故障状态。
    energy_wh: float = 0.0
    energy_used_wh: float = 0.0
    charging_time_s: float = 0.0
    charge_wait_s: float = 0.0
    charge_sessions: int = 0
    charge_completed_sessions: int = 0
    charger_id: str | None = None
    faulted_until_s: float | None = None
    repair_started_s: float | None = None
    fault_count: int = 0
    downtime_s: float = 0.0
    paused_motion: SupplyMotion | None = None
    paused_arrival_event: str | None = None
    low_battery_blocked: int = 0






