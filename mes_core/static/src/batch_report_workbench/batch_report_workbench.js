import { Component, onWillStart, proxy, usePlugin, useProps } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { NotificationPlugin } from "@web/core/notifications/notification_plugin";
import { registry } from "@web/core/registry";
import { Mutex } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { session } from "@web/session";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

export class MesBatchReportWorkbench extends Component {
    static template = "mes_core.BatchReportWorkbench";
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.notification = usePlugin(NotificationPlugin);
        this.submitMutex = new Mutex();
        // Team features live in the optional mes_team addon; degrade gracefully
        // when it is not installed (hide picker, skip mes.team / team fields).
        this.hasTeamModule = (session.installed_modules || []).includes("mes_team");

        this.state = proxy({
            mos: [],
            nodes: [],
            workcenters: [],
            teams: [],
            recentReports: [],
            selectedMoId: 0,
            selectedNodeId: 0,
            selectedWorkcenterId: 0,
            selectedTeamId: 0,
            allocationMode: "weight",
            reportType: "normal",
            shift: "day",
            qtyGood: 0,
            qtyNg: 0,
            qtyScrap: 0,
            busy: false,
        });

        onWillStart(async () => {
            await this.loadData();
        });
    }

    async loadData() {
        const workcenterFields = ["id", "name", "station_code"];
        if (this.hasTeamModule) {
            workcenterFields.push("current_team_id");
        }
        const reportFields = ["id", "name", "mo_id", "node_id", "report_type", "qty_good", "qty_ng", "qty_scrap", "state"];
        if (this.hasTeamModule) {
            reportFields.splice(4, 0, "team_id");
        }
        const [mos, nodes, workcenters, teams, recentReports] = await Promise.all([
            this.orm.searchRead(
                "mrp.production",
                [["state", "in", ["confirmed", "progress", "to_close"]]],
                ["id", "name", "product_id", "product_qty", "mes_route_id"],
                { order: "id desc", limit: 50 },
            ),
            this.orm.searchRead(
                "mes.route.node",
                [["track_mode", "=", "batch_report"]],
                ["id", "code", "name", "track_mode", "route_id", "workcenter_ids"],
                { order: "sequence, id" },
            ),
            this.orm.searchRead(
                "mrp.workcenter",
                [],
                workcenterFields,
                { order: "sequence, id" },
            ),
            this.hasTeamModule
                ? this.orm.searchRead(
                      "mes.team",
                      [["active", "=", true]],
                      ["id", "code", "name", "shift", "default_allocation_mode", "active_member_count"],
                      { order: "code, id" },
                  )
                : [],
            this.orm.searchRead(
                "mes.work.report",
                [],
                reportFields,
                { order: "id desc", limit: 15 },
            ),
        ]);
        this.state.mos = mos;
        this.state.nodes = nodes;
        this.state.workcenters = workcenters;
        this.state.teams = teams;
        this.state.recentReports = recentReports;
        if (mos.length && !this.state.selectedMoId) {
            this.state.selectedMoId = mos[0].id;
        }
        this._syncSelectedNodeForMo();
        this._syncSelectedWorkcenterForNode();
        if (workcenters.length && !this.state.selectedWorkcenterId) {
            const fallback = workcenters[0];
            this.state.selectedWorkcenterId = fallback.id;
            if (fallback.current_team_id && !this.state.selectedTeamId) {
                this.state.selectedTeamId = fallback.current_team_id[0];
            }
        }
    }

    getFilteredNodes() {
        const mo = this.state.mos.find((m) => m.id === this.state.selectedMoId);
        const routeId = mo?.mes_route_id ? mo.mes_route_id[0] : 0;
        if (!routeId) {
            return [];
        }
        return this.state.nodes.filter(
            (n) => n.track_mode === "batch_report" && n.route_id && n.route_id[0] === routeId
        );
    }

    getFilteredWorkcenters() {
        // the node's workcenter list is a preference, not a restriction:
        // every station stays selectable, the node's defaults just come first
        const node = this.state.nodes.find((n) => n.id === this.state.selectedNodeId);
        const defaults = node?.workcenter_ids;
        if (!defaults || !defaults.length) {
            return this.state.workcenters;
        }
        const defaultIds = new Set(defaults.map((wc) => Array.isArray(wc) ? wc[0] : wc));
        return [
            ...this.state.workcenters.filter((wc) => defaultIds.has(wc.id)),
            ...this.state.workcenters.filter((wc) => !defaultIds.has(wc.id)),
        ];
    }

    _syncSelectedNodeForMo() {
        const filtered = this.getFilteredNodes();
        if (!filtered.some((n) => n.id === this.state.selectedNodeId)) {
            this.state.selectedNodeId = filtered.length ? filtered[0].id : 0;
        }
    }

    _syncSelectedWorkcenterForNode() {
        // switching node defaults the work center to the node's first
        // preferred station; any other station stays selectable
        const node = this.state.nodes.find((n) => n.id === this.state.selectedNodeId);
        const defaults = node?.workcenter_ids;
        if (defaults?.length) {
            const first = Array.isArray(defaults[0]) ? defaults[0][0] : defaults[0];
            this.state.selectedWorkcenterId = first;
        } else if (!this.state.workcenters.some((wc) => wc.id === this.state.selectedWorkcenterId)) {
            this.state.selectedWorkcenterId = this.state.workcenters.length ? this.state.workcenters[0].id : 0;
        }
    }

    onMoChange(ev) {
        this.state.selectedMoId = Number(ev.target.value) || 0;
        this._syncSelectedNodeForMo();
        this._syncSelectedWorkcenterForNode();
    }

    onNodeChange(ev) {
        this.state.selectedNodeId = Number(ev.target.value) || 0;
        this._syncSelectedWorkcenterForNode();
    }

    onWorkcenterChange(ev) {
        const wcId = Number(ev.target.value) || 0;
        this.state.selectedWorkcenterId = wcId;
        const wc = this.state.workcenters.find((w) => w.id === wcId);
        if (wc?.current_team_id) {
            this.state.selectedTeamId = wc.current_team_id[0];
        }
    }

    onTeamChange(ev) {
        const teamId = Number(ev.target.value) || 0;
        this.state.selectedTeamId = teamId;
        const team = this.state.teams.find((t) => t.id === teamId);
        if (team) {
            this.state.shift = team.shift;
            this.state.allocationMode = team.default_allocation_mode;
        }
    }

    setReportType(reportType) {
        this.state.reportType = reportType;
    }

    submitReport() {
        if (!this.state.selectedMoId || !this.state.selectedNodeId || !this.state.selectedWorkcenterId) {
            this.notification.add(_t("Please select MO, process node, and work center."), { type: "warning" });
            return;
        }
        return this.submitMutex.exec(() => this.createAndConfirmReport());
    }

    async createAndConfirmReport() {
        this.state.busy = true;
        try {
            const vals = {
                mo_id: this.state.selectedMoId,
                node_id: this.state.selectedNodeId,
                workcenter_id: this.state.selectedWorkcenterId,
                allocation_mode: this.state.allocationMode,
                report_type: this.state.reportType,
                shift: this.state.shift,
                qty_good: Number(this.state.qtyGood) || 0,
                qty_ng: Number(this.state.qtyNg) || 0,
                qty_scrap: Number(this.state.qtyScrap) || 0,
            };
            if (this.hasTeamModule) {
                vals.team_id = this.state.selectedTeamId || false;
            }
            await this.orm.call("mes.work.report", "action_create_and_confirm", [vals]);
            this.notification.add(_t("Batch work report confirmed."), { type: "success" });
            this.state.qtyGood = 0;
            this.state.qtyNg = 0;
            this.state.qtyScrap = 0;
            await this.loadData();
        } catch (err) {
            const msg = err?.data?.message || err?.message || _t("Failed to confirm work report.");
            this.notification.add(msg, { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }
}

registry.category("actions").add("mes_core_batch_report_workbench", MesBatchReportWorkbench);
