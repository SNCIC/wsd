import { Component, onWillStart, onWillUnmount, proxy, usePlugin } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { NotificationPlugin } from "@web/core/notifications/notification_plugin";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useRef } from "@web/owl2/utils";
import { ActionManagerPlugin } from "@web/webclient/actions/action_plugin";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

const NODE_WIDTH = 204;
const NODE_HEIGHT = 84;

const NODE_TYPE_META = [
    { type: "start", label: "首站投产 (Start)", short: "首站", color: "#0284c7" },
    { type: "normal", label: "普通工序 (Normal)", short: "工序", color: "#4f46e5" },
    { type: "inspect", label: "检测/测试 (Inspect)", short: "检测", color: "#0d9488" },
    { type: "repair", label: "维修站 (Repair)", short: "维修", color: "#dc2626" },
    { type: "sample", label: "抽检站 (Sample)", short: "抽检", color: "#d97706" },
    { type: "pack", label: "末站包装 (Pack)", short: "包装", color: "#16a34a" },
];

const EDGE_STYLE_META = {
    pass: { label: "PASS", color: "#16a34a", dash: "" },
    fail: { label: "NG / FAIL", color: "#dc2626", dash: "7,4" },
    sample: { label: "抽检", color: "#d97706", dash: "4,3" },
    rework_limit: { label: "超次报废", color: "#7c3aed", dash: "6,3" },
};

const TEMPLATE_CATEGORY_META = [
    { key: "frequent", label: "常用" },
    { key: "all", label: "全部" },
    { key: "smt", label: "SMT" },
    { key: "dip", label: "DIP" },
    { key: "assembly", label: "总装" },
    { key: "test", label: "测试" },
    { key: "molding", label: "注塑" },
    { key: "quality", label: "品质/维修" },
    { key: "packing", label: "包装" },
    { key: "general", label: "通用" },
];

export class MesRouteDesigner extends Component {
    static template = "mes_core.RouteDesigner";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = usePlugin(ActionManagerPlugin);
        this.notification = usePlugin(NotificationPlugin);
        this.canvasWrapRef = useRef("canvasWrapRef");

        this.nodeTypeMeta = NODE_TYPE_META;
        this.edgeStyleMeta = EDGE_STYLE_META;
        this.templateCategoryMeta = TEMPLATE_CATEGORY_META;

        const actionParams = this.props.action?.params || {};
        const actionContext = this.props.action?.context || {};
        const routeId = Number(
            actionParams.route_id || actionContext.default_route_id || actionContext.active_id || 0
        );

        this.state = proxy({
            routeId,
            route: null,
            nodes: [],
            edges: [],
            workcenters: [],
            operationTemplates: [],
            templateSearch: "",
            templateCategory: "frequent",
            zoom: 1,
            busy: false,
            statusMsg: "",
            selectedKind: null, // 'node' | 'edge' | null
            selectedId: null,
            nodeForm: null,
            edgeForm: null,
            // Live drag / connect state
            draggingNodeId: null,
            dragOffsetX: 0,
            dragOffsetY: 0,
            connectingFromId: null,
            connectingFromPort: "right", // 'top' | 'right' | 'bottom' | 'left'
            connectStartX: 0,
            connectStartY: 0,
            connectCursorX: 0,
            connectCursorY: 0,
            // Drop-on-canvas quick create node + edge popover
            quickCreate: null,
        });

        this._boundPointerMove = this._onWindowPointerMove.bind(this);
        this._boundPointerUp = this._onWindowPointerUp.bind(this);
        window.addEventListener("mousemove", this._boundPointerMove);
        window.addEventListener("mouseup", this._boundPointerUp);

        onWillStart(async () => {
            await this.loadGraph();
        });

        onWillUnmount(() => {
            window.removeEventListener("mousemove", this._boundPointerMove);
            window.removeEventListener("mouseup", this._boundPointerUp);
        });
    }

    async loadGraph() {
        if (!this.state.routeId) {
            const routes = await this.orm.searchRead("mes.route", [], ["id"], { limit: 1 });
            if (routes.length) {
                this.state.routeId = routes[0].id;
            } else {
                return;
            }
        }
        this.state.busy = true;
        try {
            const data = await this.orm.call("mes.route", "get_dag_graph_data", [[this.state.routeId]]);
            this._applyGraphData(data);
        } finally {
            this.state.busy = false;
        }
    }

    _applyGraphData(data) {
        this.state.route = data.route;
        this.state.nodes = data.nodes || [];
        this.state.edges = data.edges || [];
        this.state.workcenters = data.workcenters || [];
        this.state.operationTemplates = data.operation_templates || [];
        if (this.state.selectedKind === "node" && this.state.selectedId) {
            const found = this.state.nodes.find((n) => n.id === this.state.selectedId);
            if (found) {
                this._loadNodeForm(found);
            } else {
                this.clearSelection();
            }
        } else if (this.state.selectedKind === "edge" && this.state.selectedId) {
            const found = this.state.edges.find((e) => e.id === this.state.selectedId);
            if (found) {
                this._loadEdgeForm(found);
            } else {
                this.clearSelection();
            }
        }
    }

    get isRouteLocked() {
        return Boolean(this.state.route?.is_structure_locked);
    }

    get isSelectedNodeLocked() {
        // Hard lock: standard route locked / MO closed — nothing can be modified.
        const form = this.state.nodeForm;
        return Boolean((form?.is_locked && !form?.is_exec_locked) || this.isRouteLocked);
    }

    get isNodeIdentityLocked() {
        // Operation identity (code/name/type) is frozen as soon as the node has execution records.
        const form = this.state.nodeForm;
        return Boolean(form?.is_locked || this.isRouteLocked);
    }

    get isSelectedEdgeLocked() {
        return Boolean(this.state.edgeForm?.is_locked || this.isRouteLocked);
    }

    getNodeMeta(nodeType) {
        return NODE_TYPE_META.find((m) => m.type === nodeType) || NODE_TYPE_META[1];
    }

    getEdgeMeta(condType) {
        return EDGE_STYLE_META[condType] || EDGE_STYLE_META.pass;
    }

    getEdgeLabel(edge) {
        const meta = this.getEdgeMeta(edge.condition_type);
        if (edge.condition_type === "sample" && edge.sample_rate > 0) {
            return `${meta.label} 1/${edge.sample_rate}`;
        }
        if (edge.is_dynamic_return) {
            const back = this.getNodeById(edge.to_node_id);
            return `${meta.label} ↩ 回流至 ${back ? back.code : ""}`;
        }
        // Converging edges: name the source station so each branch is identifiable at a glance
        const converging = this.state.edges.filter((e) => e.to_node_id === edge.to_node_id).length > 1;
        if (converging) {
            const src = this.getNodeById(edge.from_node_id);
            return `${meta.label} ← ${src ? src.code : ""}`;
        }
        return meta.label;
    }

    getNodeById(nodeId) {
        return this.state.nodes.find((n) => n.id === nodeId);
    }

    getPortCoords(node, port) {
        switch (port) {
            case "top":
                return { x: node.pos_x + NODE_WIDTH / 2, y: node.pos_y, nx: 0, ny: -1 };
            case "bottom":
                return { x: node.pos_x + NODE_WIDTH / 2, y: node.pos_y + NODE_HEIGHT, nx: 0, ny: 1 };
            case "left":
                return { x: node.pos_x, y: node.pos_y + NODE_HEIGHT / 2, nx: -1, ny: 0 };
            case "right":
            default:
                return { x: node.pos_x + NODE_WIDTH, y: node.pos_y + NODE_HEIGHT / 2, nx: 1, ny: 0 };
        }
    }

    getEdgeGroupInfo(edge) {
        // Edges converging on the same target node: fan arrowheads apart and stagger labels
        const siblings = this.state.edges
            .filter((e) => e.to_node_id === edge.to_node_id)
            .sort((a, b) => a.id - b.id);
        return { idx: siblings.findIndex((e) => e.id === edge.id), count: siblings.length };
    }

    getEdgeSourceGroupInfo(edge) {
        // Edges fanning out of the same source node (e.g. repair station returns): spread anchors and lanes
        const siblings = this.state.edges
            .filter((e) => e.from_node_id === edge.from_node_id)
            .sort((a, b) => a.id - b.id);
        return { idx: siblings.findIndex((e) => e.id === edge.id), count: siblings.length };
    }

    getBelowLaneIndex(edge) {
        // Global deterministic lane number for every edge routed through the below-canvas bus area
        // (converging edges + dynamic returns), so no two edges ever share or crowd the same lane.
        const qualified = this.state.edges
            .filter((e) => {
                const converging = this.state.edges.filter((x) => x.to_node_id === e.to_node_id).length > 1;
                return converging || e.is_dynamic_return;
            })
            .sort((a, b) => a.id - b.id);
        return qualified.findIndex((e) => e.id === edge.id);
    }

    getEdgeGeometry(edge) {
        const src = this.getNodeById(edge.from_node_id);
        const dst = this.getNodeById(edge.to_node_id);
        if (!src || !dst) {
            return { path: "", midX: 0, midY: 0 };
        }
        const { idx, count } = this.getEdgeGroupInfo(edge);
        if (count > 1) {
            // Converging edges (e.g. multiple NG branches into one repair station):
            // orthogonal bus routing — down from source, across a dedicated lane, up into target bottom.
            // Anchors spread along the target's bottom edge and lanes stack at different depths.
            const p1 = this.getPortCoords(src, "bottom");
            const p2 = this.getPortCoords(dst, "bottom");
            p2.x = dst.pos_x + (NODE_WIDTH * (idx + 1)) / (count + 1);
            const laneY = Math.max(src.pos_y, dst.pos_y) + NODE_HEIGHT + 34 + this.getBelowLaneIndex(edge) * 38;
            const path = `M ${p1.x} ${p1.y} L ${p1.x} ${laneY} L ${p2.x} ${laneY} L ${p2.x} ${p2.y}`;
            // Keep the label near the source's drop line, away from the crowded converge area
            const midX = p1.x + Math.max((p2.x - p1.x) * 0.3, 0) + 8;
            return { path, midX, midY: laneY };
        }
        const scx = src.pos_x + NODE_WIDTH / 2;
        const scy = src.pos_y + NODE_HEIGHT / 2;
        const dcx = dst.pos_x + NODE_WIDTH / 2;
        const dcy = dst.pos_y + NODE_HEIGHT / 2;
        const dx = dcx - scx;
        const dy = dcy - scy;

        // Pick best ports among top/bottom/left/right based on relative direction
        let fromPort = "right";
        let toPort = "left";
        if (Math.abs(dy) > Math.abs(dx) * 0.75) {
            if (dy >= 0) {
                fromPort = "bottom";
                toPort = "top";
            } else {
                fromPort = "top";
                toPort = "bottom";
            }
        } else if (dx < 0) {
            // Backward return edge on roughly same row -> crisp straight orthogonal polyline underneath.
            // Spread sibling returns across the source's bottom edge and stack lanes at distinct depths.
            if (Math.abs(dy) < NODE_HEIGHT) {
                const { idx: sIdx, count: sCount } = this.getEdgeSourceGroupInfo(edge);
                const p1 = this.getPortCoords(src, "bottom");
                if (sCount > 1) {
                    p1.x = src.pos_x + (NODE_WIDTH * (sIdx + 1)) / (sCount + 1);
                }
                const p2 = this.getPortCoords(dst, "bottom");
                const dropY = Math.max(src.pos_y, dst.pos_y) + NODE_HEIGHT + 34 + this.getBelowLaneIndex(edge) * 38;
                const midX = (p1.x + p2.x) / 2;
                const path = `M ${p1.x} ${p1.y} L ${p1.x} ${dropY} L ${p2.x} ${dropY} L ${p2.x} ${p2.y}`;
                return { path, midX, midY: dropY };
            }
            fromPort = "left";
            toPort = "right";
        }

        const p1 = this.getPortCoords(src, fromPort);
        const p2 = this.getPortCoords(dst, toPort);
        const path = `M ${p1.x} ${p1.y} L ${p2.x} ${p2.y}`;
        const midX = (p1.x + p2.x) / 2;
        const midY = (p1.y + p2.y) / 2;
        return { path, midX, midY };
    }

    getConnectingPreviewPath() {
        if (!this.state.connectingFromId) {
            return "";
        }
        const src = this.getNodeById(this.state.connectingFromId);
        if (!src) {
            return "";
        }
        const p1 = this.getPortCoords(src, this.state.connectingFromPort || "right");
        return `M ${p1.x} ${p1.y} L ${this.state.connectCursorX} ${this.state.connectCursorY}`;
    }

    _toCanvasCoords(ev) {
        const wrap = this.canvasWrapRef.el;
        if (!wrap) {
            return { x: 80, y: 80 };
        }
        const rect = wrap.getBoundingClientRect();
        const x = (ev.clientX - rect.left + wrap.scrollLeft) / this.state.zoom;
        const y = (ev.clientY - rect.top + wrap.scrollTop) / this.state.zoom;
        return { x, y };
    }

    _filterTemplates(category, searchText, preferRepair = false) {
        const q = (searchText || "").trim().toLowerCase();
        let list = [...this.state.operationTemplates];
        if (q) {
            list = list.filter(
                (t) =>
                    (t.code || "").toLowerCase().includes(q) ||
                    (t.name || "").toLowerCase().includes(q) ||
                    (t.category || "").toLowerCase().includes(q)
            );
        } else if (category === "frequent") {
            const used = list
                .filter((t) => (t.usage_count || 0) > 0)
                .sort((a, b) => (b.usage_count || 0) - (a.usage_count || 0));
            list = used.length ? used.slice(0, 12) : list.slice(0, 12);
        } else if (category && category !== "all") {
            list = list.filter((t) => t.category === category);
        }
        if (preferRepair) {
            list.sort((a, b) => {
                const ar = a.node_type === "repair" ? 0 : 1;
                const br = b.node_type === "repair" ? 0 : 1;
                if (ar !== br) {
                    return ar - br;
                }
                return (b.usage_count || 0) - (a.usage_count || 0);
            });
        }
        return list;
    }

    get filteredTemplates() {
        return this._filterTemplates(this.state.templateCategory, this.state.templateSearch, false);
    }

    get quickCreateTemplates() {
        const qc = this.state.quickCreate;
        if (!qc) {
            return [];
        }
        return this._filterTemplates(qc.category, "", qc.conditionType === "fail");
    }

    setTemplateCategory(catKey) {
        this.state.templateCategory = catKey;
    }

    onTemplateSearchInput(ev) {
        this.state.templateSearch = ev.target.value;
    }

    // ---- Palette Drag & Quick-Add ----
    onPaletteDragStart(nodeType, ev) {
        ev.dataTransfer.setData("text/plain", `type:${nodeType}`);
        ev.dataTransfer.effectAllowed = "copy";
    }

    onTemplateDragStart(templateId, ev) {
        ev.dataTransfer.setData("text/plain", `tpl:${templateId}`);
        ev.dataTransfer.effectAllowed = "copy";
    }

    onCanvasDragOver(ev) {
        ev.preventDefault();
        ev.dataTransfer.dropEffect = "copy";
    }

    async onCanvasDrop(ev) {
        ev.preventDefault();
        const payload = ev.dataTransfer.getData("text/plain");
        if (!payload) {
            return;
        }
        const { x, y } = this._toCanvasCoords(ev);
        const posX = Math.max(20, x - NODE_WIDTH / 2);
        const posY = Math.max(20, y - NODE_HEIGHT / 2);
        if (payload.startsWith("tpl:")) {
            const tplId = Number(payload.slice(4));
            if (tplId) {
                await this.addNodeFromTemplateAt(tplId, posX, posY);
            }
        } else {
            const nodeType = payload.startsWith("type:") ? payload.slice(5) : payload;
            await this.addNodeAt(nodeType, posX, posY);
        }
    }

    async onPaletteClick(nodeType) {
        const maxX = this.state.nodes.reduce((m, n) => Math.max(m, n.pos_x), -200);
        const targetX = maxX < 0 ? 60 : maxX + 260;
        await this.addNodeAt(nodeType, targetX, 100);
    }

    async onTemplateClick(templateId) {
        const maxX = this.state.nodes.reduce((m, n) => Math.max(m, n.pos_x), -200);
        const targetX = maxX < 0 ? 60 : maxX + 260;
        await this.addNodeFromTemplateAt(templateId, targetX, 100);
    }

    async addNodeFromTemplateAt(templateId, posX, posY) {
        if (this.isRouteLocked) {
            this.notification.add(_t("This route is locked and cannot be modified directly."), { type: "warning" });
            return;
        }
        this.state.busy = true;
        try {
            const res = await this.orm.call("mes.route", "create_dag_node", [
                [this.state.routeId],
                {
                    template_id: templateId,
                    pos_x: Math.round(posX),
                    pos_y: Math.round(posY),
                },
            ]);
            this._applyGraphData(res.graph);
            this.selectNode(res.node_id);
            this._flashStatus(_t("Added standard operation"));
        } catch (err) {
            this.notification.add(err.message || _t("Failed to add node"), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    async addNodeAt(nodeType, posX, posY) {
        if (this.isRouteLocked) {
            this.notification.add(_t("This route is locked and cannot be modified directly."), { type: "warning" });
            return;
        }
        const meta = this.getNodeMeta(nodeType);
        const idx = this.state.nodes.length + 1;
        this.state.busy = true;
        try {
            const res = await this.orm.call("mes.route", "create_dag_node", [
                [this.state.routeId],
                {
                    name: `${meta.short} ${idx}`,
                    node_type: nodeType,
                    track_mode: this.state.route?.default_track_mode || "sn_pass",
                    pos_x: Math.round(posX),
                    pos_y: Math.round(posY),
                },
            ]);
            this._applyGraphData(res.graph);
            this.selectNode(res.node_id);
            this._flashStatus(_t("Added node"));
        } catch (err) {
            this.notification.add(err.message || _t("Failed to add node"), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    // ---- Node Dragging ----
    onNodeMouseDown(node, ev) {
        if (ev.button !== 0) {
            return;
        }
        ev.stopPropagation();
        this.selectNode(node.id);
        const { x, y } = this._toCanvasCoords(ev);
        this.state.draggingNodeId = node.id;
        this.state.dragOffsetX = x - node.pos_x;
        this.state.dragOffsetY = y - node.pos_y;
    }

    // ---- Edge Port Connection (supports top / right / bottom / left) ----
    onPortMouseDown(node, port, ev) {
        if (ev.button !== 0 || this.isRouteLocked) {
            return;
        }
        ev.stopPropagation();
        ev.preventDefault();
        const { x, y } = this._toCanvasCoords(ev);
        this.state.quickCreate = null;
        this.state.connectingFromId = node.id;
        this.state.connectingFromPort = port;
        this.state.connectStartX = x;
        this.state.connectStartY = y;
        this.state.connectCursorX = x;
        this.state.connectCursorY = y;
    }

    async onNodeMouseUp(targetNode, ev) {
        if (this.state.connectingFromId && this.state.connectingFromId !== targetNode.id) {
            ev.stopPropagation();
            const fromId = this.state.connectingFromId;
            this.state.connectingFromId = null;
            await this.createEdge(fromId, targetNode.id);
        }
    }

    _onWindowPointerMove(ev) {
        if (this.state.draggingNodeId) {
            const node = this.getNodeById(this.state.draggingNodeId);
            if (!node) {
                return;
            }
            const { x, y } = this._toCanvasCoords(ev);
            node.pos_x = Math.max(16, Math.round(x - this.state.dragOffsetX));
            node.pos_y = Math.max(16, Math.round(y - this.state.dragOffsetY));
        } else if (this.state.connectingFromId) {
            const { x, y } = this._toCanvasCoords(ev);
            this.state.connectCursorX = x;
            this.state.connectCursorY = y;
        }
    }

    async _onWindowPointerUp() {
        if (this.state.draggingNodeId) {
            const node = this.getNodeById(this.state.draggingNodeId);
            this.state.draggingNodeId = null;
            if (node) {
                try {
                    await this.orm.call("mes.route", "save_dag_positions", [
                        [this.state.routeId],
                        { [String(node.id)]: { pos_x: node.pos_x, pos_y: node.pos_y } },
                    ]);
                    this._flashStatus(_t("Position saved"));
                } catch (err) {
                    this.notification.add(err.message || _t("Failed to save position"), { type: "danger" });
                }
            }
        }
        if (this.state.connectingFromId) {
            const fromId = this.state.connectingFromId;
            const dx = this.state.connectCursorX - this.state.connectStartX;
            const dy = this.state.connectCursorY - this.state.connectStartY;
            const dist = Math.hypot(dx, dy);
            const dropX = this.state.connectCursorX;
            const dropY = this.state.connectCursorY;
            this.state.connectingFromId = null;
            // Dropped on blank canvas -> open quick-create node + edge popover
            if (dist > 24 && !this.isRouteLocked) {
                const src = this.getNodeById(fromId);
                this.state.quickCreate = {
                    fromNodeId: fromId,
                    posX: Math.max(20, Math.round(dropX - NODE_WIDTH / 2)),
                    posY: Math.max(20, Math.round(dropY - NODE_HEIGHT / 2)),
                    popX: Math.max(20, Math.round(dropX)),
                    popY: Math.max(20, Math.round(dropY)),
                    conditionType: "pass",
                    isDynamicReturn: src?.node_type === "repair",
                    category: "frequent",
                    customName: "",
                    customType: "normal",
                };
            }
        }
    }

    closeQuickCreate() {
        this.state.quickCreate = null;
    }

    setQuickCreateField(field, value) {
        if (this.state.quickCreate) {
            this.state.quickCreate[field] = value;
        }
    }

    async quickCreateFromTemplate(templateId) {
        const qc = this.state.quickCreate;
        if (!qc || this.isRouteLocked) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await this.orm.call("mes.route", "create_dag_node_and_edge", [
                [this.state.routeId],
                qc.fromNodeId,
                {
                    template_id: templateId,
                    pos_x: qc.posX,
                    pos_y: qc.posY,
                },
                {
                    condition_type: qc.conditionType,
                    is_dynamic_return: qc.isDynamicReturn,
                },
            ]);
            this.state.quickCreate = null;
            this._applyGraphData(res.graph);
            this.selectNode(res.node_id);
            this._flashStatus(_t("Created node & connected edge"));
        } catch (err) {
            this.notification.add(err.message || _t("Failed to create node and edge"), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    async quickCreateCustomNode() {
        const qc = this.state.quickCreate;
        if (!qc || this.isRouteLocked) {
            return;
        }
        const meta = this.getNodeMeta(qc.customType);
        const name = (qc.customName || "").trim() || `${meta.short} ${this.state.nodes.length + 1}`;
        this.state.busy = true;
        try {
            const res = await this.orm.call("mes.route", "create_dag_node_and_edge", [
                [this.state.routeId],
                qc.fromNodeId,
                {
                    name,
                    node_type: qc.customType,
                    track_mode: this.state.route?.default_track_mode || "sn_pass",
                    pos_x: qc.posX,
                    pos_y: qc.posY,
                },
                {
                    condition_type: qc.conditionType,
                    is_dynamic_return: qc.isDynamicReturn,
                },
            ]);
            this.state.quickCreate = null;
            this._applyGraphData(res.graph);
            this.selectNode(res.node_id);
            this._flashStatus(_t("Created temporary node & connected edge"));
        } catch (err) {
            this.notification.add(err.message || _t("Failed to create node and edge"), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    async createEdge(fromNodeId, toNodeId) {
        const src = this.getNodeById(fromNodeId);
        const defaultCond = src?.node_type === "sample" ? "pass" : "pass";
        const isDynamicReturn = src?.node_type === "repair";
        this.state.busy = true;
        try {
            const res = await this.orm.call("mes.route", "create_dag_edge", [
                [this.state.routeId],
                {
                    from_node_id: fromNodeId,
                    to_node_id: toNodeId,
                    condition_type: defaultCond,
                    is_dynamic_return: isDynamicReturn,
                },
            ]);
            this._applyGraphData(res.graph);
            this.selectEdge(res.edge_id);
            this._flashStatus(_t("Connected edge"));
        } catch (err) {
            this.notification.add(err.message || _t("Failed to connect edge"), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    // ---- Selection & Property Forms ----
    clearSelection() {
        this.state.selectedKind = null;
        this.state.selectedId = null;
        this.state.nodeForm = null;
        this.state.edgeForm = null;
        this.state.quickCreate = null;
    }

    selectNode(nodeId) {
        const node = this.getNodeById(nodeId);
        if (!node) {
            return;
        }
        this.state.selectedKind = "node";
        this.state.selectedId = node.id;
        this.state.edgeForm = null;
        this._loadNodeForm(node);
    }

    _loadNodeForm(node) {
        this.state.nodeForm = {
            id: node.id,
            code: node.code,
            name: node.name,
            node_type: node.node_type,
            track_mode: node.track_mode,
            gate_policy: node.gate_policy,
            workcenter_ids: [...(node.workcenter_ids || [])],
            is_panel_split: Boolean(node.is_panel_split),
            min_stay_minutes: node.min_stay_minutes || 0,
            max_rework_count: node.max_rework_count || 3,
            piece_unit_price: node.piece_unit_price || 0,
            is_locked: Boolean(node.is_locked),
            is_exec_locked: Boolean(node.is_exec_locked),
        };
    }

    selectEdge(edgeId, ev) {
        if (ev) {
            ev.stopPropagation();
        }
        const edge = this.state.edges.find((e) => e.id === edgeId);
        if (!edge) {
            return;
        }
        this.state.selectedKind = "edge";
        this.state.selectedId = edge.id;
        this.state.nodeForm = null;
        this._loadEdgeForm(edge);
    }

    _loadEdgeForm(edge) {
        this.state.edgeForm = {
            id: edge.id,
            from_node_id: edge.from_node_id,
            to_node_id: edge.to_node_id,
            condition_type: edge.condition_type,
            sample_rate: edge.sample_rate || 0,
            is_dynamic_return: Boolean(edge.is_dynamic_return),
            priority: edge.priority || 10,
            is_locked: Boolean(edge.is_locked),
        };
    }

    toggleWorkcenter(wcId) {
        if (!this.state.nodeForm) {
            return;
        }
        const list = this.state.nodeForm.workcenter_ids;
        const idx = list.indexOf(wcId);
        if (idx >= 0) {
            list.splice(idx, 1);
        } else {
            list.push(wcId);
        }
    }

    setNodeField(field, value) {
        if (this.state.nodeForm) {
            this.state.nodeForm[field] = value;
        }
    }

    setNodeNumberField(field, rawValue, fallback = 0) {
        if (this.state.nodeForm) {
            this.state.nodeForm[field] = Number(rawValue) || fallback;
        }
    }

    setEdgeField(field, value) {
        if (this.state.edgeForm) {
            this.state.edgeForm[field] = value;
        }
    }

    setEdgeNumberField(field, rawValue, fallback = 0) {
        if (this.state.edgeForm) {
            this.state.edgeForm[field] = Number(rawValue) || fallback;
        }
    }

    async saveNodeForm() {
        if (!this.state.nodeForm) {
            return;
        }
        this.state.busy = true;
        try {
            const f = this.state.nodeForm;
            const data = await this.orm.call("mes.route", "update_dag_node", [
                [this.state.routeId],
                f.id,
                {
                    code: f.code,
                    name: f.name,
                    node_type: f.node_type,
                    track_mode: f.track_mode,
                    gate_policy: f.gate_policy,
                    workcenter_ids: f.workcenter_ids,
                    is_panel_split: f.is_panel_split,
                    min_stay_minutes: Number(f.min_stay_minutes) || 0,
                    max_rework_count: Number(f.max_rework_count) || 0,
                    piece_unit_price: Number(f.piece_unit_price) || 0,
                },
            ]);
            this._applyGraphData(data);
            this._flashStatus(_t("Node updated"));
        } catch (err) {
            this.notification.add(err.message || _t("Failed to update node"), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    async deleteSelectedNode() {
        if (!this.state.nodeForm) {
            return;
        }
        this.state.busy = true;
        try {
            const data = await this.orm.call("mes.route", "delete_dag_node", [
                [this.state.routeId],
                this.state.nodeForm.id,
            ]);
            this.clearSelection();
            this._applyGraphData(data);
            this._flashStatus(_t("Node deleted"));
        } finally {
            this.state.busy = false;
        }
    }

    async saveEdgeForm() {
        if (!this.state.edgeForm) {
            return;
        }
        this.state.busy = true;
        try {
            const f = this.state.edgeForm;
            const data = await this.orm.call("mes.route", "update_dag_edge", [
                [this.state.routeId],
                f.id,
                {
                    condition_type: f.condition_type,
                    sample_rate: Number(f.sample_rate) || 0,
                    is_dynamic_return: f.is_dynamic_return,
                    priority: Number(f.priority) || 10,
                },
            ]);
            this._applyGraphData(data);
            this._flashStatus(_t("Edge updated"));
        } catch (err) {
            this.notification.add(err.message || _t("Failed to update edge"), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    async deleteSelectedEdge() {
        if (!this.state.edgeForm) {
            return;
        }
        this.state.busy = true;
        try {
            const data = await this.orm.call("mes.route", "delete_dag_edge", [
                [this.state.routeId],
                this.state.edgeForm.id,
            ]);
            this.clearSelection();
            this._applyGraphData(data);
            this._flashStatus(_t("Edge deleted"));
        } finally {
            this.state.busy = false;
        }
    }

    // ---- Toolbar Actions ----
    async onAutoLayout() {
        this.state.busy = true;
        try {
            const data = await this.orm.call("mes.route", "action_auto_layout_dag", [[this.state.routeId]]);
            this._applyGraphData(data);
            this._flashStatus(_t("Auto layout applied"));
        } finally {
            this.state.busy = false;
        }
    }

    zoomIn() {
        this.state.zoom = Math.min(1.5, Math.round((this.state.zoom + 0.1) * 10) / 10);
    }

    zoomOut() {
        this.state.zoom = Math.max(0.5, Math.round((this.state.zoom - 0.1) * 10) / 10);
    }

    zoomReset() {
        this.state.zoom = 1;
    }

    openRouteForm() {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "mes.route",
            res_id: this.state.routeId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    _flashStatus(msg) {
        this.state.statusMsg = msg;
        setTimeout(() => {
            if (this.state.statusMsg === msg) {
                this.state.statusMsg = "";
            }
        }, 2500);
    }
}

registry.category("actions").add("mes_core_route_designer", MesRouteDesigner);
