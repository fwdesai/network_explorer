import {
  Background,
  BaseEdge,
  ControlButton,
  Controls,
  EdgeLabelRenderer,
  getBezierPath,
  Handle,
  Panel,
  Position,
  ReactFlow,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
  type OnNodesChange,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { ChevronDown, ChevronRight, LayoutGrid } from "lucide-react";
import { type HTMLAttributes, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useHighlights } from "../hooks/useHighlights";
import { LINE_STYLE_LABEL } from "../lib/format";
import { assignSlots, placeNodes, sameSizes, type Size } from "../lib/layout";
import { useStore } from "../store";
import type { GraphEdge, GraphNode, InterfaceInfo, Selection } from "../types";
import { interfaceIcon, NODE_ICONS } from "./ui";

type MapNodeData = { node: GraphNode; kind: InterfaceInfo["kind"] | null; highlighted: boolean };
type MapNode = Node<MapNodeData, "network">;
type MapEdgeData = { edge: GraphEdge; highlighted: boolean };
type MapEdge = Edge<MapEdgeData, "evidence">;

const TYPE_NAMES: Record<GraphNode["type"], string> = {
  host: "This Mac",
  interface: "Interface",
  gateway: "Gateway",
  access_point: "Wi-Fi access point",
  device: "Observed device",
  device_group: "Grouped devices",
};

export function selectionForNode(node: GraphNode): Selection {
  switch (node.type) {
    case "host":
      return { kind: "host" };
    case "interface":
      return { kind: "interface", id: node.entity_id ?? node.id.slice(3) };
    case "gateway":
      return { kind: "gateway", id: node.entity_id ?? node.id.slice(3) };
    case "access_point":
      return { kind: "access_point", interfaceId: node.interface_id ?? "" };
    case "device_group":
      return { kind: "group", interfaceId: node.interface_id ?? "" };
    default:
      return { kind: "device", key: node.entity_id ?? node.id.slice(4) };
  }
}

function nodeIdForSelection(selection: Selection | null): string | null {
  switch (selection?.kind) {
    case "host":
      return "host";
    case "interface":
      return `if:${selection.id}`;
    case "gateway":
      return `gw:${selection.id}`;
    case "device":
      return `dev:${selection.key}`;
    case "access_point":
      return `ap:${selection.interfaceId}`;
    case "group":
      return `group:${selection.interfaceId}`;
    default:
      return null;
  }
}

type NodeBoxProps = HTMLAttributes<HTMLDivElement> & { node: GraphNode; kind: InterfaceInfo["kind"] | null };

/**
 * The box drawn for a map node. NodeMeasurer renders the same box off-screen to size the layout, so anything that
 * changes a box's size must live here (selection and highlight styles only change colors and shadows).
 */
function NodeBox({ node, kind, className, children, ...rest }: NodeBoxProps) {
  const Icon = node.type === "interface" && kind ? interfaceIcon(kind) : NODE_ICONS[node.type];
  return (
    <div
      className={`map-node map-node-${node.type} status-${node.status}${className ? ` ${className}` : ""}`}
      title={node.sublabel ?? undefined}
      {...rest}
    >
      {children}
      <Icon aria-hidden size={18} className="map-node-icon" />
      <div className="map-node-text">
        <div className="map-node-kind">{TYPE_NAMES[node.type]}</div>
        <div className="map-node-label">{node.label}</div>
        {node.sublabel ? <div className="map-node-sublabel">{node.sublabel}</div> : null}
        {node.badges.length ? (
          <div className="map-node-badges">
            {node.badges.slice(0, 3).map((badge) => (
              <span key={badge} className="mini-badge">
                {badge}
              </span>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );
}

const NetworkNodeView = memo(function NetworkNodeView({ data, selected }: NodeProps<MapNode>) {
  const { node, kind, highlighted } = data;
  const hasLeft = node.type === "interface" || node.type === "gateway" || node.type === "access_point";
  const hasRight = node.type === "host" || node.type === "interface" || node.type === "gateway";
  const hasTop = node.type === "device" || node.type === "device_group";
  const state = `${selected ? "selected" : ""}${highlighted ? " highlighted" : ""}`.trim();
  return (
    <NodeBox node={node} kind={kind} className={state || undefined}>
      {hasLeft ? <Handle id="l" type="target" position={Position.Left} isConnectable={false} className="map-handle" /> : null}
      {hasTop ? <Handle id="t" type="target" position={Position.Top} isConnectable={false} className="map-handle" /> : null}
      {hasRight ? <Handle id="r" type="source" position={Position.Right} isConnectable={false} className="map-handle" /> : null}
      {node.type === "interface" ? (
        <Handle id="b" type="source" position={Position.Bottom} isConnectable={false} className="map-handle" />
      ) : null}
    </NodeBox>
  );
});

const kindOf = (node: GraphNode, kinds: Map<string, InterfaceInfo["kind"]>) =>
  node.interface_id ? (kinds.get(node.interface_id) ?? null) : null;

/**
 * Off-screen copies of the node boxes, measured before the browser paints. The layout spaces nodes by these real
 * sizes, so a box with a long IPv6 address or wrapped badges pushes its neighbors away instead of overlapping them.
 */
const NodeMeasurer = memo(function NodeMeasurer({
  nodes,
  kinds,
  onMeasure,
}: {
  nodes: GraphNode[];
  kinds: Map<string, InterfaceInfo["kind"]>;
  onMeasure: (sizes: Record<string, Size>) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const sizes: Record<string, Size> = {};
    for (const box of ref.current?.querySelectorAll<HTMLElement>("[data-measure-id]") ?? []) {
      const { offsetWidth: width, offsetHeight: height } = box;
      if (box.dataset.measureId && width > 0 && height > 0) sizes[box.dataset.measureId] = { width, height };
    }
    onMeasure(sizes);
  }, [nodes, kinds, onMeasure]);
  return (
    <div ref={ref} className="map-measure" aria-hidden="true">
      {nodes.map((node) => (
        <NodeBox key={node.id} node={node} kind={kindOf(node, kinds)} data-measure-id={node.id} />
      ))}
    </div>
  );
});

const DASH: Record<GraphEdge["line_style"], string | undefined> = { solid: undefined, dashed: "7 5", dotted: "1.5 5" };

const EvidenceEdgeView = memo(function EvidenceEdgeView(props: EdgeProps<MapEdge>) {
  const { id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data } = props;
  const [path, labelX, labelY] = getBezierPath({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition });
  if (!data) return null;
  const { edge, highlighted } = data;
  return (
    <>
      <BaseEdge
        id={id}
        path={path}
        interactionWidth={16}
        className={`evidence-edge evidence-${edge.line_style} evidence-kind-${edge.evidence_kind}${highlighted ? " highlighted" : ""}`}
        style={{ strokeDasharray: DASH[edge.line_style] }}
      />
      {edge.label ? (
        <EdgeLabelRenderer>
          <div
            className={`edge-label${highlighted ? " highlighted" : ""}`}
            style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)` }}
          >
            {edge.label}
          </div>
        </EdgeLabelRenderer>
      ) : null}
    </>
  );
});

const LEGEND_SHORT: Record<GraphEdge["line_style"], string> = {
  solid: "system-verified",
  dashed: "seen on the same link (ARP/NDP)",
  dotted: "inferred / not verified",
};

const nodeTypes = { network: NetworkNodeView };
const edgeTypes = { evidence: EvidenceEdgeView };

export function Legend() {
  const [open, setOpen] = useState(true);
  const [details, setDetails] = useState(false);
  return (
    <div className="legend" role="region" aria-label="Map legend">
      <button type="button" className="legend-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {open ? <ChevronDown aria-hidden size={14} /> : <ChevronRight aria-hidden size={14} />}
        Legend
      </button>
      {open ? (
        <>
          <ul>
            {(["solid", "dashed", "dotted"] as const).map((style) => (
              <li key={style}>
                <svg width="46" height="10" aria-hidden>
                  <line x1="2" y1="5" x2="44" y2="5" className={`legend-line evidence-${style}`} strokeDasharray={DASH[style]} />
                </svg>
                <span>
                  <strong>{style[0].toUpperCase() + style.slice(1)}</strong> — {LEGEND_SHORT[style]}
                </span>
              </li>
            ))}
          </ul>
          <button type="button" className="link-button small" aria-expanded={details} onClick={() => setDetails((v) => !v)}>
            {details ? "Less" : "What do these mean?"}
          </button>
          {details ? (
            <ul className="legend-details">
              <li>Solid: verified by the system — the interface list, the routing table or an OS-reported Wi-Fi association.</li>
              <li>
                Dashed: the address is in this interface's ARP/NDP cache, so it was on the same link recently. Not a physical
                wire, a Wi-Fi association, or a path through the router.
              </li>
              <li>Dotted: inferred (for example matching MACs or an ICMP-only reply) or no longer in the cache.</li>
              <li>
                Gateways are next hops of routes, not necessarily the Wi-Fi access point. An access point is drawn only when
                macOS reveals the BSSID. Devices are observed addresses; no device type is claimed. Positions are for
                readability only.
              </li>
            </ul>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

export function NetworkMap() {
  const bundle = useStore((s) => s.bundle);
  const showAll = useStore((s) => s.showAllInterfaces);
  const setShowAll = useStore((s) => s.setShowAllInterfaces);
  const selection = useStore((s) => s.selection);
  const select = useStore((s) => s.select);
  const layoutSlots = useStore((s) => s.layoutSlots);
  const dragged = useStore((s) => s.draggedPositions);
  const setLayoutSlots = useStore((s) => s.setLayoutSlots);
  const resetLayout = useStore((s) => s.resetLayout);
  const setDraggedPosition = useStore((s) => s.setDraggedPosition);
  const setViewport = useStore((s) => s.setViewport);
  const [initialViewport] = useState(() => useStore.getState().viewport);
  const highlights = useHighlights();

  const graphNodes = bundle?.graph.nodes;
  const graphEdges = bundle?.graph.edges;
  const kinds = useMemo(() => new Map((bundle?.snapshot.interfaces ?? []).map((i) => [i.id, i.kind])), [bundle]);
  const visibleNodes = useMemo(() => (graphNodes ?? []).filter((n) => showAll || n.default_visible), [graphNodes, showAll]);
  const visibleIds = useMemo(() => new Set(visibleNodes.map((n) => n.id)), [visibleNodes]);
  // Slots are stable across refreshes; coordinates follow the measured box sizes, so boxes never overlap.
  const slots = useMemo(() => assignSlots(visibleNodes, layoutSlots), [visibleNodes, layoutSlots]);
  useEffect(() => {
    if (slots !== layoutSlots) setLayoutSlots(slots);
  }, [slots, layoutSlots, setLayoutSlots]);
  const [sizes, setSizes] = useState<Record<string, Size>>({});
  const onMeasure = useCallback(
    (measured: Record<string, Size>) => setSizes((current) => (sameSizes(current, measured) ? current : measured)),
    [],
  );
  const positions = useMemo(() => placeNodes(visibleNodes, slots, sizes), [visibleNodes, slots, sizes]);

  const selectedNodeId = nodeIdForSelection(selection);
  const [rfNodes, setRfNodes] = useState<MapNode[]>([]);
  useEffect(() => {
    setRfNodes((previous) => {
      const byId = new Map(previous.map((n) => [n.id, n]));
      return visibleNodes.map((node) => {
        const old = byId.get(node.id);
        const position = old?.dragging ? old.position : (dragged[node.id] ?? positions[node.id] ?? { x: 0, y: 0 });
        return {
          ...(old ?? {}),
          id: node.id,
          type: "network" as const,
          position,
          data: { node, kind: kindOf(node, kinds), highlighted: highlights.nodeIds.has(node.id) },
          selected: node.id === selectedNodeId,
          ariaLabel: `${TYPE_NAMES[node.type]}: ${node.label}${node.sublabel ? `, ${node.sublabel}` : ""}`,
        };
      });
    });
  }, [visibleNodes, positions, dragged, highlights, selectedNodeId, kinds]);

  const rfEdges: MapEdge[] = useMemo(
    () =>
      (graphEdges ?? [])
        .filter((e) => visibleIds.has(e.source) && visibleIds.has(e.target))
        .map((edge) => {
          const toDevice = edge.target.startsWith("dev:") || edge.target.startsWith("group:");
          return {
            id: edge.id,
            source: edge.source,
            target: edge.target,
            type: "evidence" as const,
            sourceHandle: toDevice ? "b" : "r",
            targetHandle: toDevice ? "t" : "l",
            data: { edge, highlighted: highlights.edgeIds.has(edge.id) || (selection?.kind === "edge" && selection.id === edge.id) },
            ariaLabel: `${LINE_STYLE_LABEL[edge.line_style]}: ${edge.explanation}`,
            focusable: true,
          };
        }),
    [graphEdges, visibleIds, highlights, selection],
  );

  // Keyboard selection (focus a node, press Enter) arrives as a "select" change; mirror it into the store.
  const nodesById = useRef(new Map<string, GraphNode>());
  nodesById.current = new Map(visibleNodes.map((n) => [n.id, n]));
  const onNodesChange: OnNodesChange<MapNode> = useCallback(
    (changes) => {
      setRfNodes((nodes) => changes.applyTo(nodes));
      const picked = changes.getByType("select").find((change) => change.selected);
      const node = picked ? nodesById.current.get(picked.id) : undefined;
      if (node) select(selectionForNode(node));
    },
    [select],
  );

  if (!bundle) return null;
  const hiddenCount = (graphNodes?.length ?? 0) - visibleNodes.length;

  return (
    <>
      <NodeMeasurer nodes={visibleNodes} kinds={kinds} onMeasure={onMeasure} />
      <div className="map" aria-label="Network map">
        <ReactFlow<MapNode, MapEdge>
          nodes={rfNodes}
          edges={rfEdges}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          onNodesChange={onNodesChange}
          onNodeClick={(_, node) => select(selectionForNode(node.data.node))}
          onEdgeClick={(_, edge) => select({ kind: "edge", id: edge.id })}
          onNodeDragStop={(_, node) => setDraggedPosition(node.id, node.position)}
          onMoveEnd={(_, viewport) => setViewport(viewport)}
          nodesConnectable={false}
          edgesReconnectable={false}
          deleteKeyCode={null}
          fitView={!initialViewport}
          fitViewOptions={{ padding: 0.15, maxZoom: 1.1 }}
          defaultViewport={initialViewport ?? undefined}
          minZoom={0.15}
          maxZoom={2.5}
          elevateEdgesOnSelect={false}
          elevateNodesOnSelect
        >
          <Background gap={24} size={1} />
          <Controls showInteractive={false} position="bottom-right">
            <ControlButton onClick={resetLayout} title="Reset layout" aria-label="Reset layout">
              <LayoutGrid size={14} aria-hidden />
            </ControlButton>
          </Controls>
          <Panel position="top-right" className="map-panel">
            <label className="checkbox">
              <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />
              Show all interfaces
            </label>
            {hiddenCount > 0 ? <span className="muted small">{hiddenCount} hidden</span> : null}
          </Panel>
          <Panel position="bottom-left">
            <Legend />
          </Panel>
        </ReactFlow>
      </div>
    </>
  );
}
