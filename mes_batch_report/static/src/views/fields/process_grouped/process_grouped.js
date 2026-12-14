/** @odoo-module **/

import { useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { X2ManyField, x2ManyField } from "@web/views/fields/x2many/x2many_field";
import { ListRenderer } from "@web/views/list/list_renderer";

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
 */

const NO_PROCESS_KEY = "none";

export class ProcessGroupedListRenderer extends ListRenderer {
    static rowsTemplate = "mes_batch_report.ProcessGroupedRows";

    setup() {
        super.setup();
        this.foldedGroups = useState({});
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
        for (const record of this.props.list.records) {
            const node = record.data.node_id;
            const nodeKey = node ? `node_${node.id}` : NO_PROCESS_KEY;
            let group = groups.get(nodeKey);
            if (!group) {
                group = {
                    key: nodeKey,
                    label: node ? node.display_name : _t("No process"),
                    count: 0,
                    lines: new Map(),
                };
                groups.set(nodeKey, group);
            }
            const line = record.data.line_id;
            const lineKey = line ? `line_${line.id}` : "none";
            let lineBlock = group.lines.get(lineKey);
            if (!lineBlock) {
                const order = record.data.mo_id;
                lineBlock = {
                    key: `${nodeKey}_${lineKey}`,
                    lineId: line ? line.id : false,
                    label: order ? order.display_name : _t("No order"),
                    records: [],
                };
                group.lines.set(lineKey, lineBlock);
            }
            lineBlock.records.push(record);
            group.count++;
        }
        return [...groups.values()].map((group) => {
            const lines = [...group.lines.values()];
            return {
                ...group,
                lines,
                // The order name is only worth a sub-header when the block
                // holds more than one order.
                showOrders: lines.length > 1,
                folded: !!this.foldedGroups[group.key],
            };
        });
    }

    get addLabel() {
        const control = this.controls.find((control) => control.type === "create");
        return control ? control.string : _t("Add a line");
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
}

export const processGroupedField = {
    ...x2ManyField,
    component: ProcessGroupedField,
};

registry.category("fields").add("process_grouped", processGroupedField);
