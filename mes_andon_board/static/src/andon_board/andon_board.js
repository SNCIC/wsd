import { Component, onMounted, onWillStart, onWillUnmount, proxy, usePlugin } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { KeepLast } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { ActionManagerPlugin } from "@web/webclient/actions/action_plugin";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

export class MesAndonBoard extends Component {
    static template = "mes_andon_board.AndonBoard";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = usePlugin(ActionManagerPlugin);
        this.keepLast = new KeepLast();
        this.refreshTimerId = null;

        this.state = proxy({
            loading: false,
            error: "",
            selectedLineId: 0,
            refreshIntervalSec: 15,
            generatedAt: "",
            summary: {
                total_pass_today: 0,
                total_fail_today: 0,
                overall_fpy: 100.0,
                total_plan_qty: 0,
                total_produced_qty: 0,
                achievement_rate: 0.0,
                devices_total: 0,
                devices_online: 0,
                devices_offline: 0,
                devices_locked: 0,
                active_alerts_count: 0,
                l1_count: 0,
                l2_count: 0,
                l3_count: 0,
            },
            lines: [],
            devices: [],
            activeAlerts: [],
            filterLines: [],
        });

        onWillStart(async () => {
            await this.refreshBoard();
        });

        onMounted(() => {
            this.resetAutoRefresh();
        });

        onWillUnmount(() => {
            this.stopAutoRefresh();
        });
    }

    stopAutoRefresh() {
        if (this.refreshTimerId !== null) {
            window.clearInterval(this.refreshTimerId);
            this.refreshTimerId = null;
        }
    }

    resetAutoRefresh() {
        this.stopAutoRefresh();
        if (this.state.refreshIntervalSec > 0) {
            this.refreshTimerId = window.setInterval(() => {
                this.refreshBoard();
            }, this.state.refreshIntervalSec * 1000);
        }
    }

    async refreshBoard() {
        this.state.loading = true;
        this.state.error = "";
        try {
            const data = await this.keepLast.add(
                this.orm.call("mes.iot.device", "get_shopfloor_board_data", [], {
                    workcenter_id: this.state.selectedLineId || false,
                }),
            );
            this.state.generatedAt = data.generated_at || "";
            this.state.summary = data.summary || this.state.summary;
            this.state.lines = data.lines || [];
            this.state.devices = data.devices || [];
            this.state.activeAlerts = data.active_alerts || [];
            this.state.filterLines = data.filter_lines || [];
        } catch (err) {
            this.state.error = err?.data?.message || err?.message || _t("Failed to load shopfloor board data.");
        } finally {
            this.state.loading = false;
        }
    }

    onLineFilterChange(ev) {
        this.state.selectedLineId = Number(ev.target.value) || 0;
        this.refreshBoard();
    }

    onIntervalChange(ev) {
        this.state.refreshIntervalSec = Number(ev.target.value) || 0;
        this.resetAutoRefresh();
    }

    escalationBadgeClass(level) {
        if (level === "l3") {
            return "badge bg-danger";
        }
        if (level === "l2") {
            return "badge bg-warning text-dark";
        }
        if (level === "l1") {
            return "badge bg-info text-dark";
        }
        return "badge bg-secondary";
    }

    deviceStateClass(state) {
        if (state === "online") {
            return "o_mes_andon_board_device_online";
        }
        if (state === "locked") {
            return "o_mes_andon_board_device_locked";
        }
        return "o_mes_andon_board_device_offline";
    }

    openAlertForm(alertId) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "qms.andon.alert",
            res_id: alertId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    exitFullscreen() {
        this.action.doAction("mes_qms.qms_andon_alert_action");
    }
}

registry.category("actions").add("mes_andon_board_dashboard", MesAndonBoard);
