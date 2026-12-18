"""Canonical Pydantic models. These are the source of truth for the API contract.

TypeScript types in ``frontend/src/types/api.gen.ts`` are generated from the OpenAPI schema
these models produce (``scripts/gen-types.sh``). The canonical model is intentionally free of
styling and layout concerns: graph coordinates are UI state, not network facts.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION: Literal[1] = 1

DataStatus = Literal["available", "unavailable", "permission_required", "not_applicable", "error"]
InterfaceKind = Literal["wifi", "ethernet", "loopback", "tunnel", "virtual", "other"]
EvidenceKind = Literal[
    "system_interface", "system_route", "wifi_association", "neighbor_cache", "icmp_response", "inferred"
]
AddressFamily = Literal["ipv4", "ipv6"]
GatewayKind = Literal["ip", "link", "mac", "interface", "local", "other"]
ScopeKind = Literal["host", "link", "unique_local", "private", "shared", "multicast", "global", "other"]
FeatureState = Literal["ok", "partial", "stale", "failing", "pending", "unsupported"]
ErrorKind = Literal[
    "missing_command", "nonzero_exit", "timeout", "permission_denied", "parse_error", "unsupported", "error"
]
IcmpResult = Literal["responded", "did_not_respond", "error", "not_attempted"]
ObservationStatus = Literal[
    "responded_to_ping", "observed_in_neighbor_cache", "no_icmp_response", "not_recently_observed"
]
DeviceSource = Literal["arp", "ndp", "icmp"]


class ApiModel(BaseModel):
    # Serialized responses always include every field, so the serialization schema (used to
    # generate the TypeScript types) marks fields with defaults as required too.
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)


# --------------------------------------------------------------------------------------
# Snapshot
# --------------------------------------------------------------------------------------


class InterfaceAddress(ApiModel):
    family: AddressFamily
    ip: str
    prefix_length: int | None = Field(description="None when the netmask could not be interpreted")
    network: str | None = Field(description="Derived network in CIDR form, e.g. 192.0.2.0/24")
    scope: str | None = Field(default=None, description="IPv6 zone (interface) for scoped addresses")
    scope_kind: ScopeKind
    peer: str | None = Field(default=None, description="Point-to-point destination address")
    broadcast: str | None = None
    flags: list[str] = Field(default_factory=list, description="e.g. autoconf, secured, temporary")


class InterfaceInfo(ApiModel):
    id: str = Field(description="Dynamic OS interface name, e.g. en0. Never assumed.")
    index: int | None
    kind: InterfaceKind
    display_name: str
    hardware_port: str | None = Field(description="macOS hardware port name from networksetup")
    os_type: str | None = Field(description="Interface type reported by `ifconfig -v`")
    flags: list[str]
    admin_up: bool
    running: bool
    link_active: bool | None = Field(description="From ifconfig `status:`; None when not reported")
    mtu: int | None
    media: str | None
    current_mac: str | None = Field(description="Address assigned to the interface now; may be private")
    current_mac_status: DataStatus
    current_mac_locally_administered: bool | None = Field(
        description="True when the U/L bit is set. A format fact, not proof of a privacy mode."
    )
    hardware_mac: str | None = Field(description="Permanent address reported by networksetup, if any")
    hardware_mac_status: DataStatus
    private_mac_mode: Literal["off", "fixed", "rotating", "unknown"] = Field(
        description="Always 'unknown' unless a reliable API confirms the mode"
    )
    addresses: list[InterfaceAddress]
    default_route_families: list[AddressFamily] = Field(
        description="Families whose kernel-selected default route uses this interface"
    )
    is_significant: bool = Field(description="Display hint: active, has a routable address, or carries a default route")


class RouteInfo(ApiModel):
    id: str
    family: AddressFamily
    destination: str = Field(description="'default' rows are normalized to 0.0.0.0/0 or ::/0")
    destination_raw: str = Field(description="Destination exactly as netstat printed it")
    destination_scope: str | None
    prefix_length: int | None
    gateway: str | None
    gateway_raw: str | None
    gateway_kind: GatewayKind
    gateway_scope: str | None
    gateway_interface_id: str | None = Field(description="Interface a link#N gateway refers to")
    interface_id: str | None
    flags: list[str]
    is_default: bool
    is_scoped: bool = Field(description="Interface-scoped route (flag I)")
    is_selected_default: bool = Field(description="The default route the kernel selects for unscoped traffic")
    is_on_link: bool = Field(description="No gateway flag: destination is reached directly on the link")
    is_host: bool
    is_link_layer_entry: bool = Field(
        description="ARP/NDP neighbor host entry: gateway is a MAC (resolved) or link#N (unresolved)"
    )
    is_multicast: bool
    is_loopback: bool
    has_expiry: bool


class GatewayInfo(ApiModel):
    id: str
    ip: str
    family: AddressFamily
    scope: str | None
    interface_id: str | None
    mac: str | None
    mac_status: DataStatus = Field(
        description="available | unavailable (unresolved) | not_applicable (no link layer, e.g. tunnel)"
    )
    mac_source: Literal["arp", "ndp"] | None
    neighbor_state: str | None
    route_ids: list[str]
    is_selected_default: bool
    is_router: bool | None = Field(description="IPv6 NDP router flag, when known")


class NeighborInfo(ApiModel):
    id: str
    ip: str
    family: AddressFamily
    scope: str | None
    interface_id: str | None
    mac: str | None
    source: Literal["arp", "ndp"]
    state: str | None
    is_permanent: bool
    is_expired: bool
    is_router: bool
    is_self: bool
    is_multicast: bool
    is_broadcast: bool
    observed_at: datetime = Field(description="When this collector read the entry; not proof of recent traffic")


class WifiAssociation(ApiModel):
    interface_id: str
    status: DataStatus
    associated: bool | None
    ssid: str | None
    ssid_status: DataStatus
    bssid: str | None
    bssid_status: DataStatus
    channel: int | None
    channel_band: str | None
    channel_width: str | None
    rssi_dbm: int | None
    noise_dbm: int | None
    signal_status: DataStatus
    phy_mode: str | None
    security: str | None
    tx_rate_mbps: float | None
    sources: list[str]
    message: str | None


class DataWarning(ApiModel):
    code: str
    message: str
    feature: str
    severity: Literal["info", "warning", "error"] = "warning"


class FeatureStatus(ApiModel):
    feature: str
    label: str
    state: FeatureState
    last_attempt_at: datetime | None
    last_success_at: datetime | None
    interval_seconds: float | None
    error_kind: ErrorKind | None = None
    message: str | None = None


class HostInfo(ApiModel):
    display_name: str = Field(description="Local display only; not a unique identifier")
    platform: str
    os_version: str | None
    architecture: str | None


class NetworkSnapshot(ApiModel):
    schema_version: Literal[1] = SCHEMA_VERSION
    captured_at: datetime
    is_demo: bool
    host: HostInfo
    interfaces: list[InterfaceInfo]
    routes: list[RouteInfo]
    gateways: list[GatewayInfo]
    neighbors: list[NeighborInfo]
    wifi_associations: list[WifiAssociation]
    warnings: list[DataWarning]
    collection: list[FeatureStatus]


class Freshness(ApiModel):
    state: Literal["live", "stale", "failing", "starting"]
    last_success_at: datetime | None = Field(description="Last successful core (interfaces + routes) collection")
    message: str | None


# --------------------------------------------------------------------------------------
# Derived models: devices and graph
# --------------------------------------------------------------------------------------


class IcmpObservation(ApiModel):
    result: IcmpResult
    ip: str
    at: datetime
    rtt_ms: float | None
    job_id: str | None
    message: str | None


class DeviceAddress(ApiModel):
    ip: str
    family: AddressFamily
    scope: str | None
    sources: list[DeviceSource]
    neighbor_state: str | None
    in_neighbor_cache: bool
    last_observed_at: datetime


class DeviceInfo(ApiModel):
    key: str = Field(description="App-local identity: interface + network context + MAC (or IP)")
    interface_id: str | None
    network: str | None = Field(description="Network context used to avoid merging devices across networks")
    mac: str | None
    mac_locally_administered: bool | None
    addresses: list[DeviceAddress]
    hostname: str | None
    label: str
    label_confidence: Literal["high", "medium", "low"]
    label_basis: str
    roles: list[Literal["default_gateway", "route_next_hop", "ipv6_router"]]
    evidence: list[EvidenceKind]
    sources: list[DeviceSource]
    first_observed_at: datetime
    last_observed_at: datetime
    in_current_neighbor_cache: bool
    in_current_network: bool = Field(description="False for devices remembered from a previous network context")
    observation_status: ObservationStatus
    last_icmp: IcmpObservation | None


GraphNodeType = Literal["host", "interface", "gateway", "access_point", "device", "device_group"]


class GraphNode(ApiModel):
    id: str
    type: GraphNodeType
    label: str
    sublabel: str | None
    entity_id: str | None = Field(description="ID of the snapshot/device entity this node represents")
    interface_id: str | None
    status: Literal["active", "inactive", "unknown", "warning"]
    badges: list[str]
    default_visible: bool
    hidden_count: int | None = None


class GraphEdge(ApiModel):
    id: str
    source: str
    target: str
    evidence_kind: EvidenceKind
    line_style: Literal["solid", "dashed", "dotted"]
    label: str | None
    explanation: str
    source_reference: str
    route_ids: list[str]
    default_visible: bool


class NetworkGraph(ApiModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]


# --------------------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------------------

DiscoveryState = Literal["idle", "running", "completed", "cancelled", "failed"]


class DiscoveryTargetOption(ApiModel):
    cidr: str
    address_count: int
    probe_count: int
    contains_self: bool
    contains_gateway: bool
    label: str


class EligibleSubnet(ApiModel):
    interface_id: str
    interface_display_name: str
    network: str
    address_count: int
    self_ip: str
    within_limit: bool
    targets: list[DiscoveryTargetOption]


class IneligibleNote(ApiModel):
    interface_id: str
    reason: str


class EligibleSubnetsResponse(ApiModel):
    subnets: list[EligibleSubnet]
    ineligible: list[IneligibleNote]
    max_addresses: int
    is_demo: bool


class DiscoveryJobRequest(ApiModel):
    interface_id: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z][A-Za-z0-9._-]*$")
    cidr: str = Field(min_length=1, max_length=43)


class DiscoveryProbeResult(ApiModel):
    ip: str
    result: IcmpResult
    rtt_ms: float | None
    probed_at: datetime | None
    message: str | None
    mac: str | None


class DiscoveryLimits(ApiModel):
    concurrency: int
    rate_per_second: float
    timeout_ms: int
    max_addresses: int


class DiscoveryJob(ApiModel):
    id: str
    interface_id: str
    cidr: str
    state: DiscoveryState
    is_simulated: bool
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    total: int
    completed: int
    responded: int
    did_not_respond: int
    errors: int
    not_attempted: int
    cancel_reason: str | None
    error_summary: list[str]
    limits: DiscoveryLimits
    results_included: bool
    results: list[DiscoveryProbeResult]


# --------------------------------------------------------------------------------------
# Route lookup and gateway resolution
# --------------------------------------------------------------------------------------


class RouteLookupRequest(ApiModel):
    destination: str = Field(min_length=1, max_length=64, examples=["198.51.100.8"])


class RouteLookupResult(ApiModel):
    destination: str
    family: AddressFamily
    looked_up_at: datetime
    status: Literal["ok", "no_route", "error", "unsupported"]
    interface_id: str | None
    gateway: str | None
    gateway_kind: GatewayKind | None
    gateway_scope: str | None
    route_destination: str | None = Field(description="Matched destination as reported by the kernel")
    route_mask: str | None
    route_cidr: str | None
    flags: list[str]
    source_address: str | None
    source_address_status: DataStatus
    mtu: int | None
    matched_route_id: str | None
    match_confidence: Literal["exact", "none"]
    match_explanation: str
    message: str | None
    note: str


class GatewayResolveRequest(ApiModel):
    gateway_id: str = Field(min_length=1, max_length=200)


class GatewayResolveResponse(ApiModel):
    gateway_id: str
    icmp_result: IcmpResult
    rtt_ms: float | None
    gateway: GatewayInfo | None
    message: str


# --------------------------------------------------------------------------------------
# Service responses
# --------------------------------------------------------------------------------------


class StateBundle(ApiModel):
    schema_version: Literal[1] = SCHEMA_VERSION
    revision: int
    snapshot: NetworkSnapshot
    graph: NetworkGraph
    devices: list[DeviceInfo]
    freshness: Freshness
    discovery: DiscoveryJob | None


class SnapshotResponse(ApiModel):
    revision: int
    freshness: Freshness
    snapshot: NetworkSnapshot


class GraphResponse(ApiModel):
    revision: int
    graph: NetworkGraph


class DevicesResponse(ApiModel):
    revision: int
    devices: list[DeviceInfo]


class HealthResponse(ApiModel):
    status: Literal["ok", "degraded", "starting"]
    app_version: str
    schema_version: Literal[1] = SCHEMA_VERSION
    platform: str
    platform_supported: bool
    os_version: str | None
    mode: Literal["live", "fixture"]
    is_demo: bool
    revision: int
    freshness: Freshness
    features: list[FeatureStatus]
    started_at: datetime


class RefreshResponse(ApiModel):
    status: Literal["completed"]
    revision: int
    freshness: Freshness


class CommandDiagnostic(ApiModel):
    command: str
    status: str
    returncode: int | None
    duration_ms: float
    started_at: datetime
    stdout: str | None = None
    stderr: str | None = None


class DiagnosticsResponse(ApiModel):
    debug_enabled: bool
    privacy_note: str
    features: list[FeatureStatus]
    commands: list[CommandDiagnostic]


class ApiErrorDetail(ApiModel):
    code: str
    message: str
    field: str | None = None


class ApiError(ApiModel):
    error: ApiErrorDetail


class EventEnvelope(ApiModel):
    """WebSocket message wrapper. ``payload`` type depends on ``event_type``:

    * ``state`` -> StateBundle (sent on connect and whenever the network state changes)
    * ``freshness`` -> FreshnessEvent (collection finished without material changes)
    * ``discovery`` -> DiscoveryJob
    """

    event_type: Literal["state", "freshness", "discovery"]
    schema_version: Literal[1] = SCHEMA_VERSION
    sent_at: datetime
    revision: int
    payload: dict[str, Any]


class FreshnessEvent(ApiModel):
    freshness: Freshness
    collection: list[FeatureStatus]
