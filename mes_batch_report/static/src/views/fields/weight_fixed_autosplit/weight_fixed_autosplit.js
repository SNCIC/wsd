/** @odoo-module **/

import { registry } from "@web/core/registry";
import {
    BooleanToggleField,
    booleanToggleField,
} from "@web/views/fields/boolean_toggle/boolean_toggle_field";

/**
 * "Fixed weight" toggle of the employee allocation of a batch work report.
 *
 * The employee rows of one order line (one process of one manufacturing
 * order) split 100% between them. Pinning a row therefore has to rebalance
 * the other rows of the same line: the pinned row keeps its own weight, and
 * the percentage left over by the pinned rows is shared evenly between the
 * rows still unlocked (last share absorbing the 3-decimal rounding, like
 * mes_team.equal_split_weights).
 *
 * This cannot live in a server onchange: editing a cell of an embedded
 * x2many list triggers the onchange of the *line* model, whose response only
 * carries that line, so the rows whose weight the server recomputed are
 * never refreshed on screen. The shares are thus computed here and written
 * on the sibling records, from where they travel with the form save.
 */

const WEIGHT_TOTAL = 100.0;

function roundWeight(value) {
    return Math.round(value * 1000) / 1000;
}

/**
 * Split ``total`` into ``count`` even shares rounded to 3 decimals.
 *
 * @param {number} total
 * @param {number} count
 * @returns {number[]}
 */
function splitWeights(total, count) {
    if (count <= 0) {
        return [];
    }
    const base = roundWeight(total / count);
    const shares = Array(count - 1).fill(base);
    shares.push(roundWeight(total - base * (count - 1)));
    return shares;
}

/**
 * Employee rows sharing the order line of ``record``, or null when the record
 * is not rendered in an embedded list (then there is nothing to rebalance).
 *
 * @param {object} record
 * @returns {object[]|null}
 */
function getLineRows(record) {
    const parent = record._parentRecord;
    if (!parent) {
        return null;
    }
    const list = Object.values(parent.data).find(
        (value) => value && Array.isArray(value.records) && value.records.includes(record)
    );
    if (!list) {
        return null;
    }
    const line = record.data.line_id;
    const lineId = line ? line.id : false;
    return list.records.filter((row) => {
        const rowLine = row.data.line_id;
        return (rowLine ? rowLine.id : false) === lineId;
    });
}

export class WeightFixedAutosplitField extends BooleanToggleField {
    async onChange(newValue) {
        await super.onChange(newValue);
        await this._shareRemainingWeight();
    }

    /**
     * Give the unlocked rows their share of what the pinned rows left.
     */
    async _shareRemainingWeight() {
        const rows = getLineRows(this.props.record);
        if (!rows) {
            return;
        }
        const unlocked = rows.filter((row) => !row.data.weight_fixed);
        if (!unlocked.length) {
            return;
        }
        const lockedWeight = rows
            .filter((row) => row.data.weight_fixed)
            .reduce((total, row) => total + (row.data.weight || 0), 0);
        // Pinned weights over 100% are reported when the report is submitted:
        // clamping the remainder at 0 keeps that excess visible in the total
        // instead of hiding it behind a negative percentage.
        const remaining = Math.max(0, roundWeight(WEIGHT_TOTAL - lockedWeight));
        const shares = splitWeights(remaining, unlocked.length);
        for (const [index, row] of unlocked.entries()) {
            if (roundWeight(row.data.weight || 0) !== shares[index]) {
                // On an x2many row the save flag does nothing but skip the
                // server onchange: that onchange would send back the line
                // alone and re-lock the row it just recomputed.
                // eslint-disable-next-line no-await-in-loop
                await row.update({ weight: shares[index] }, { save: true });
            }
        }
    }
}

export const weightFixedAutosplitField = {
    ...booleanToggleField,
    component: WeightFixedAutosplitField,
};

registry.category("fields").add("weight_fixed_autosplit", weightFixedAutosplitField);
