import { Component, onWillStart, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { Dialog } from "@web/core/dialog/dialog";
import { useChildRef } from "@web/core/utils/hooks";
import { Mutex } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

const WEIGHT_TOTAL = 100.0;

function equalSplitWeights(total, count) {
    // 3-decimal split, the last share absorbs the rounding residual
    if (count <= 0) return [];
    const base = Math.round((total / count) * 1000) / 1000;
    const shares = new Array(count - 1).fill(base);
    shares.push(Math.round((total - base * (count - 1)) * 1000) / 1000);
    return shares;
}

function equalSplitQuantities(total, count, rounding = 1.0) {
    // whole unit steps, the last row absorbs the residual (1000 / 3 -> 333,
    // 333, 334)
    if (count <= 0) return [];
    const step = rounding || 1.0;
    const base = Math.floor(((total || 0) + 1e-9) / (step * count)) * step;
    const shares = new Array(count - 1).fill(base);
    shares.push(Math.round(((total || 0) - base * (count - 1)) * 1e6) / 1e6);
    return shares;
}

export class WorkbenchConfirmDialog extends Component {
    static template = "mes_batch_report.WorkbenchConfirmDialog";
    static components = { Dialog };
    static props = {
        close: Function,
        title: String,
        body: String,
        confirmLabel: String,
        cancelLabel: String,
        onConfirm: Function,
        onCancel: Function,
    };

    setup() {
        this.modalRef = useChildRef();
    }

    confirm() {
        this.props.onConfirm?.();
        this.props.close();
    }

    cancel() {
        this.props.onCancel?.();
        this.props.close();
    }
}

export class MesBatchReportWorkbench extends Component {
    static template = "mes_batch_report.Workbench";
    static components = { WorkbenchConfirmDialog };
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.dialog = useService("dialog");
        this.action = useService("action");
        this.submitMutex = new Mutex();
        this.previewMutex = new Mutex();
        this.previewRequest = 0;
        this.previewTimer = null;

        this.state = useState({
            loading: true,
            busy: false,
            moIds: (this.props.action?.params?.mo_ids || []).map(Number),
            mode: "qty",
            teamId: 0,
            teamName: "",
            shift: "day",
            reportType: "normal",
            teams: [],
            teamMembers: [],
            lines: [],
            currentKey: "",
            preview: {},
            startTime: this._localNow(),
            endTime: "",
        });

        onWillStart(async () => {
            // the team picker is optional: mes_team may not be installed
            try {
                this.state.teams = await this.orm.searchRead(
                    "mes.team", [["active", "=", true]],
                    ["id", "display_name", "shift"],
                    { order: "code, id" });
            } catch {
                this.state.teams = [];
            }
            await this.reload();
        });
    }

    _localNow() {
        const now = new Date();
        now.setSeconds(0, 0);
        const pad = (n) => String(n).padStart(2, "0");
        return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}`;
    }

    // ------------------------------------------------------------------
    // state helpers
    // ------------------------------------------------------------------
    get lineKey() {
        return (line) => `${line.mo_id}-${line.node_id}`;
    }

    get currentLine() {
        return this.state.lines.find((l) => this.lineKey(l) === this.state.currentKey);
    }

    get checkedLines() {
        return this.state.lines.filter((l) => l.checked);
    }

    get groupedLines() {
        const groups = [];
        const byMo = new Map();
        for (const line of this.state.lines) {
            if (!byMo.has(line.mo_id)) {
                const group = {
                    mo_id: line.mo_id,
                    mo_name: line.mo_name,
                    product_name: line.product_name,
                    plan_qty: line.plan_qty,
                    lines: [],
                };
                byMo.set(line.mo_id, group);
                groups.push(group);
            }
            byMo.get(line.mo_id).lines.push(line);
        }
        return groups;
    }

    get errorCount() {
        return this.state.lines.filter((l) => this.lineError(l)).length;
    }

    get totalAmount() {
        return this.state.lines.reduce(
            (sum, l) => sum + (this.previewOf(l).total_amount || 0), 0);
    }

    get totalReceipt() {
        return this.state.lines.reduce(
            (sum, l) => sum + (this.previewOf(l).expected_receipt_qty || 0), 0);
    }

    get canSubmit() {
        return !this.state.busy && !this.state.loading && !this.errorCount
            && this.state.lines.some((l) => (l.qty_good + l.qty_ng + l.qty_scrap) > 0);
    }

    previewOf(line) {
        return this.state.preview[this.lineKey(line)] || {};
    }

    lineError(line) {
        return this.previewOf(line).error || "";
    }

    lineAmount(line) {
        // server-computed crew pay of the line (undefined before the first
        // preview response lands)
        return this.previewOf(line).total_amount;
    }

    lineEmployees(line) {
        const preview = this.previewOf(line);
        const amounts = new Map(
            (preview.employees || []).map((row) => [row.employee_id, row.amount]));
        return line.employees.map((row) => ({
            ...row,
            amount: amounts.has(row.employee_id) ? amounts.get(row.employee_id) : 0,
        }));
    }

    availableEmployees(line) {
        const present = new Set(line.employees.map((row) => row.employee_id));
        return this.state.teamMembers.filter((m) => !present.has(m.employee_id));
    }

    isWeightMode() {
        return this.state.mode === "weight";
    }

    // ------------------------------------------------------------------
    // data loading
    // ------------------------------------------------------------------
    _stateLines() {
        return this.state.lines.map((line) => ({
            mo_id: line.mo_id,
            node_id: line.node_id,
            workcenter_id: line.workcenter_id,
            qty_good: line.qty_good,
            qty_ng: line.qty_ng,
            qty_scrap: line.qty_scrap,
            employees: line.employees.map((row) => ({
                employee_id: row.employee_id,
                qty: row.qty,
                qty_hand_fixed: row.qty_hand_fixed,
                weight: row.weight,
                weight_fixed: row.weight_fixed,
            })),
        }));
    }

    _serverState() {
        return {
            mo_ids: this.state.moIds,
            team_id: this.state.teamId || false,
            qty_calc_mode: this.state.mode,
            shift: this.state.shift,
            report_type: this.state.reportType,
            start_time: this.state.startTime || false,
            end_time: this.state.endTime || false,
            lines: this._stateLines(),
        };
    }

    _applyLoad(data) {
        this.state.teamId = data.team_id || 0;
        this.state.teamName = data.team_name || "";
        this.state.shift = data.shift || "day";
        this.state.teamMembers = data.team_members || [];
        this.state.lines = data.lines.map((line) => ({
            ...line,
            checked: false,
            employees: line.employees.map((row) => ({
                ...row,
                qty_hand_fixed: false,
            })),
        }));
        if (!this.state.lines.some((l) => this.lineKey(l) === this.state.currentKey)) {
            this.state.currentKey = this.state.lines.length
                ? this.lineKey(this.state.lines[0]) : "";
        }
    }

    async reload() {
        this.state.loading = true;
        try {
            const data = await this.orm.call(
                "mes.batch.work.report.wizard", "mes_wizard_load",
                [this.state.moIds],
                {
                    team_id: this.state.teamId || false,
                    qty_calc_mode: this.state.mode,
                    shift: this.state.shift,
                    report_type: this.state.reportType,
                    start_time: this.state.startTime || false,
                    current_lines: this.state.lines.length ? this._stateLines() : null,
                });
            this._applyLoad(data);
        } finally {
            this.state.loading = false;
        }
        await this.requestPreview();
    }

    // ------------------------------------------------------------------
    // preview (debounced, server-authoritative; stale responses dropped)
    // ------------------------------------------------------------------
    schedulePreview() {
        clearTimeout(this.previewTimer);
        this.previewTimer = setTimeout(() => this.requestPreview(), 350);
    }

    async requestPreview() {
        const requestId = ++this.previewRequest;
        await this.previewMutex.exec(async () => {
            try {
                const result = await this.orm.call(
                    "mes.batch.work.report.wizard", "mes_wizard_preview",
                    [this._serverState()]);
                if (requestId !== this.previewRequest) return; // stale, dropped
                const map = {};
                for (const line of result.lines) {
                    map[`${line.mo_id}-${line.node_id}`] = line;
                }
                this.state.preview = map;
            } catch (error) {
                if (requestId === this.previewRequest) {
                    this.notifyError(error);
                }
            }
        });
    }

    notifyError(error) {
        const message = error?.data?.message || error?.message || _t("Unexpected error.");
        this.notification.add(message, { type: "danger", sticky: true });
    }

    // ------------------------------------------------------------------
    // top bar actions
    // ------------------------------------------------------------------
    async onModeChange(ev) {
        const mode = ev.target.value;
        if (mode === this.state.mode) return;
        const touched = this.state.lines.some(
            (l) => l.employees.some((r) => r.qty_hand_fixed || r.weight_fixed));
        if (touched) {
            const affected = this.state.lines.filter((l) => l.employees.length).length;
            const confirmed = await new Promise((resolve) => {
                this.dialog.add(WorkbenchConfirmDialog, {
                    title: _t("Switch calc mode"),
                    body: _t(
                        "Switching re-shares %(count)s process lines evenly: the hand-adjusted quantities and the fixed ratios are reset (the crew lists and the line quantities are kept). Continue?",
                        { count: affected }),
                    confirmLabel: _t("Re-share"),
                    cancelLabel: _t("Keep current"),
                    onConfirm: () => resolve(true),
                    onCancel: () => resolve(false),
                });
            });
            ev.target.value = this.state.mode;
            if (!confirmed) return;
        }
        this.state.mode = mode;
        for (const line of this.state.lines) {
            this.resplitLine(line);
        }
        await this.requestPreview();
    }

    async onTeamChange(ev) {
        this.state.teamId = Number(ev.target.value) || 0;
        await this.reload();
    }

    onShiftChange(ev) {
        this.state.shift = ev.target.value;
        this.schedulePreview();
    }

    onReportTypeChange(ev) {
        this.state.reportType = ev.target.value;
        this.schedulePreview();
    }

    onStartTimeChange(ev) {
        this.state.startTime = ev.target.value;
        // a new report date may resolve another rate version / pay ratio
        this.schedulePreview();
    }

    onEndTimeChange(ev) {
        this.state.endTime = ev.target.value;
    }

    // ------------------------------------------------------------------
    // line actions
    // ------------------------------------------------------------------
    selectLine(line) {
        this.state.currentKey = this.lineKey(line);
    }

    toggleCheck(line, checked) {
        line.checked = checked;
    }

    toggleGroup(group, checked) {
        for (const line of group.lines) line.checked = checked;
    }

    onLineQty(line, ev) {
        line.qty_good = Math.max(0, Number(ev.target.value) || 0);
        // the rows never hand-adjusted re-share what is left
        this.resplitQty(line);
        this.schedulePreview();
    }

    onLineNg(line, ev) {
        line.qty_ng = Math.max(0, Number(ev.target.value) || 0);
        this.schedulePreview();
    }

    onLineScrap(line, ev) {
        line.qty_scrap = Math.max(0, Number(ev.target.value) || 0);
        this.schedulePreview();
    }

    resplitQty(line) {
        // mirror of the server resplit: hand-adjusted rows keep their
        // quantity, the auto rows share what is left in whole unit steps
        const autos = line.employees.filter((row) => !row.qty_hand_fixed);
        if (!autos.length) return;
        const handTotal = line.employees
            .filter((row) => row.qty_hand_fixed)
            .reduce((sum, row) => sum + row.qty, 0);
        const shares = equalSplitQuantities(
            Math.max(line.qty_good - handTotal, 0), autos.length, line.uom_rounding);
        autos.forEach((row, i) => { row.qty = shares[i]; });
    }

    resplitLine(line) {
        // explicit "re-split this line": clear the hand / fixed flags and
        // share evenly (mode aware)
        if (!line.employees.length) return;
        for (const row of line.employees) {
            row.qty_hand_fixed = false;
            row.weight_fixed = false;
        }
        if (this.isWeightMode()) {
            const weights = equalSplitWeights(WEIGHT_TOTAL, line.employees.length);
            line.employees.forEach((row, i) => {
                row.qty = line.qty_good;
                row.weight = weights[i];
            });
        } else {
            const shares = equalSplitQuantities(
                line.qty_good, line.employees.length, line.uom_rounding);
            line.employees.forEach((row, i) => { row.qty = shares[i]; });
        }
    }

    async resplitCurrent() {
        const line = this.currentLine;
        if (!line) return;
        this.resplitLine(line);
        await this.requestPreview();
    }

    // ------------------------------------------------------------------
    // crew actions (current line, or the checked lines for batch ops)
    // ------------------------------------------------------------------
    _addEmployee(line, employeeId) {
        const member = this.state.teamMembers.find(
            (m) => m.employee_id === employeeId);
        if (!member || line.employees.some((r) => r.employee_id === employeeId)) return;
        line.employees.push({
            employee_id: member.employee_id,
            employee_name: member.employee_name,
            qty: 0,
            qty_hand_fixed: false,
            weight: 0,
            weight_fixed: false,
        });
        if (this.isWeightMode()) {
            // the newcomer joins the pool of the unfixed rows
            this.redistributeWeights(line);
        } else {
            // the newcomer claims the pending quantity (the rows never
            // hand-adjusted re-share what is left)
            this.resplitQty(line);
        }
    }

    async addEmployee(line, ev) {
        const employeeId = Number(ev.target.value) || 0;
        ev.target.value = "0";
        if (!employeeId) return;
        this._addEmployee(line, employeeId);
        await this.requestPreview();
    }

    _removeEmployee(line, employeeId) {
        const index = line.employees.findIndex(
            (row) => row.employee_id === employeeId);
        if (index < 0) return;
        line.employees.splice(index, 1);
        if (this.isWeightMode() && line.employees.length) {
            // the freed share returns to the pool: fixed rows keep theirs,
            // the unfixed rows share the remainder
            this.redistributeWeights(line);
        }
    }

    async removeEmployee(line, employeeId) {
        this._removeEmployee(line, employeeId);
        await this.requestPreview();
    }

    onRowQty(line, row, ev) {
        row.qty = Math.max(0, Number(ev.target.value) || 0);
        row.qty_hand_fixed = true;
        this.schedulePreview();
    }

    onRowWeight(line, row, ev) {
        row.weight = Math.max(0, Number(ev.target.value) || 0);
        row.weight_fixed = true;
        this.redistributeWeights(line);
        this.schedulePreview();
    }

    onRowFixed(line, row, ev) {
        row.weight_fixed = ev.target.checked;
        if (!row.weight_fixed) {
            row.weight = 0; // back into the pool, re-shared below
        }
        this.redistributeWeights(line);
        this.schedulePreview();
    }

    redistributeWeights(line) {
        const rows = line.employees;
        if (!rows.length) return;
        const fixed = rows.filter((row) => row.weight_fixed && row.weight > 0);
        const unfixed = rows.filter((row) => !fixed.includes(row));
        if (!unfixed.length) return;
        const remaining = Math.round(
            (WEIGHT_TOTAL - fixed.reduce((sum, row) => sum + row.weight, 0)) * 1000) / 1000;
        const shares = equalSplitWeights(Math.max(remaining, 0), unfixed.length);
        unfixed.forEach((row, i) => { row.weight = shares[i]; });
    }

    // ------------------------------------------------------------------
    // batch crew ops on the checked lines
    // ------------------------------------------------------------------
    async batchAdd(ev) {
        const employeeId = Number(ev.target.value) || 0;
        ev.target.value = "0";
        if (!employeeId || !this.checkedLines.length) return;
        for (const line of this.checkedLines) {
            this._addEmployee(line, employeeId);
        }
        await this.requestPreview();
    }

    async batchRemove(ev) {
        const employeeId = Number(ev.target.value) || 0;
        ev.target.value = "0";
        if (!employeeId || !this.checkedLines.length) return;
        for (const line of this.checkedLines) {
            this._removeEmployee(line, employeeId);
        }
        await this.requestPreview();
    }

    // ------------------------------------------------------------------
    // submit
    // ------------------------------------------------------------------
    submitReport() {
        return this.submitMutex.exec(async () => {
            if (!this.canSubmit) return;
            this.state.busy = true;
            try {
                await this.requestPreview();
                const action = await this.orm.call(
                    "mes.batch.work.report.wizard",
                    "mes_wizard_submit", [this._serverState()]);
                this.notification.add(
                    _t("Batch work report submitted successfully."),
                    { type: "success" });
                if (action && action.res_model) {
                    this.action.doAction(action);
                } else {
                    await this.reload();
                }
            } catch (error) {
                // the batch was rolled back server side; the console keeps
                // its state so the flagged order / process can be fixed
                this.notifyError(error);
            } finally {
                this.state.busy = false;
            }
        });
    }

    cancel() {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "mrp.production",
            views: [[false, "list"]],
            target: "current",
        });
    }
}

registry.category("actions").add("mes_batch_report.workbench", MesBatchReportWorkbench);
