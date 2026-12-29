/** @odoo-module **/

import { proxy, t } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { X2ManyField, x2ManyField } from "@web/views/fields/x2many/x2many_field";
import { ListRenderer, listRendererProps } from "@web/views/list/list_renderer";

/**
 * Employee allocation rows of the batch work report, shown one block per
 * process instead of as one flat list.
 *
 * A batch work report holds one line per (manufacturing order, process node)
 * and every line carries its own allocation, whose weights add up to 100%.
 * Flattened into a single list, the operator cannot tell where one process
 * starts and the next one ends. Embedded x2many lists are StaticList
 * datapoints, which the web client never groups (grouping is driven by the
 * search model and only exists on top-level list views), so the renderer
 * regroups the records it is given.
 *
 * Rows are grouped by process node; a node reported on several orders is
 * then split per order, because the weights are balanced inside a line. The
 * headers fold, and each block carries its own "Add a line" link pre-filling
 * the line of the block: the line column itself is hidden, and an allocation
 * row is meaningless (and not savable) without its line.
 *
 * A line whose team is empty (or has no on-duty member) gets no row from the
 * server, but its block is still rendered from the wizard lines so an
 * employee can be added by hand: the blocks are not limited to the lines that
 * already carry an allocation row.
 */

const NO_PROCESS_KEY = "none";

// OWL 3: props are declared on the shared listRendererProps schema; declare
// the optional parentRecord passed by ProcessGroupedX2ManyField below.
listRendererProps.parentRecord ??= t.any().optional();

export class ProcessGroupedListRenderer extends ListRenderer {
    static rowsTemplate = "mes_batch_report.ProcessGroupedRows";

    setup() {
        super.setup();
        this.foldedGroups = proxy({});
    }

    /**
     * @returns {{key: string, label: string, count: number, folded: boolean,
     *            showOrders: boolean, lines: {
     *                key: string, lineId: number|false, label: string,
     *                records: object[]
     *            }[]}[]}
     */
    get processGroups() {
        const groups = new Map();
        const ensureGroup = (node) => {
            const key = node ? `node_${node.id}` : NO_PROCESS_KEY;
            let group = groups.get(key);
            if (!group) {
                group = {
                    key,
                    label: node ? node.display_name : _t("No process"),
                    count: 0,
                    lines: new Map(),
                };
                groups.set(key, group);
            }
            return group;
        };
        const ensureLineBlock = (group, lineKey, lineId, order) => {
            let lineBlock = group.lines.get(lineKey);
            if (!lineBlock) {
                lineBlock = {
                    key: `${group.key}_${lineKey}`,
                    lineId,
                    label: order ? order.display_name : _t("No order"),
                    records: [],
                };
                group.lines.set(lineKey, lineBlock);
            }
            return lineBlock;
        };
        for (const record of this.props.list.records) {
            const group = ensureGroup(record.data.node_id);
            const line = record.data.line_id;
            const lineKey = line ? `line_${line.id}` : "none";
            const lineBlock = ensureLineBlock(
                group,
                lineKey,
                line ? line.id : false,
                record.data.mo_id,
            );
            lineBlock.records.push(record);
            group.count++;
        }
        // A line with an empty team gets no allocation row, but keeps its
        // block: it is the only place the "add a line" link of that line can
        // live, the line column being hidden.
        for (const line of this.wizardLines) {
            const lineId = line.resId ?? line.data.id;
            if (!lineId) {
                continue;
            }
            const group = ensureGroup(line.data.node_id);
            ensureLineBlock(group, `line_${lineId}`, lineId, line.data.mo_id);
        }
        return [...groups.values()].map((group) => {
            const lines = [...group.lines.values()];
            return {
                ...group,
                lines,
                // The order name stays above every block: the line column is
                // hidden, so it is the only place telling which manufacturing
                // order the rows and the "add a line" link belong to.
                showOrders: true,
                folded: !!this.foldedGroups[group.key],
            };
        });
    }

    get addLabel() {
        const control = this.controls.find((control) => control.type === "create");
        return control ? control.string : _t("Add a line");
    }

    /**
     * Process lines of the wizard owning this field. They are read from the
     * parent record so a line whose team produced no allocation row still
     * gets a block (and an "add a line" link).
     */
    get wizardLines() {
        return this.props.parentRecord?.data?.line_ids?.records ?? [];
    }

    toggleGroup(key) {
        this.foldedGroups[key] = !this.foldedGroups[key];
    }

    /**
     * @param {KeyboardEvent} ev
     * @param {string} key
     */
    onGroupKeydown(ev, key) {
        if (["Enter", " ", "Space"].includes(ev.key)) {
            ev.preventDefault();
            this.toggleGroup(key);
        }
    }

    /**
     * Add a row to the block it is clicked in. The line default travels
     * through the onchange context, which is where the new x2many row takes
     * its defaults from.
     *
     * @param {{lineId: number|false}} lineBlock
     */
    addForLine(lineBlock) {
        if (!lineBlock.lineId) {
            return;
        }
        this.add({ context: { default_line_id: lineBlock.lineId } });
    }
}

export class ProcessGroupedField extends X2ManyField {
    static components = {
        ...X2ManyField.components,
        ListRenderer: ProcessGroupedListRenderer,
    };

    get rendererProps() {
        // The renderer needs the wizard lines to draw a block for the lines
        // that carry no allocation row (empty team).
        return {
            ...super.rendererProps,
            parentRecord: this.props.record,
        };
    }
}

export const processGroupedField = {
    ...x2ManyField,
    component: ProcessGroupedField,
};

registry.category("fields").add("process_grouped", processGroupedField);
