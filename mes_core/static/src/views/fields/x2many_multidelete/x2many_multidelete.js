/** @odoo-module **/

import { X2ManyField, x2ManyField } from "@web/views/fields/x2many/x2many_field";
import { ListRenderer } from "@web/views/list/list_renderer";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { StaticList } from "@web/model/relational_model/static_list";

/**
 * Embedded x2many lists are StaticList datapoints, which unlike DynamicList
 * have no toggleSelection() and whose selection getter always returns [].
 * The header "select all" checkbox and the checked state therefore must be
 * computed from the records themselves.
 */
function staticListSelection(list) {
    return list.records.filter((record) => record.selected);
}

patch(ListRenderer.prototype, {
    toggleSelection() {
        if (!(this.props.list instanceof StaticList)) {
            return super.toggleSelection(...arguments);
        }
        if (!this.canSelectRecord) {
            return;
        }
        const records = this.props.list.records;
        const select = staticListSelection(this.props.list).length < records.length;
        for (const record of records) {
            record.toggleSelection(select);
        }
    },
    get selectAll() {
        if (!(this.props.list instanceof StaticList)) {
            return super.selectAll;
        }
        const list = this.props.list;
        return list.records.length > 0 && staticListSelection(list).length === list.records.length;
    },
});

/**
 * One2many field widget adding multi-row delete to an embedded list.
 *
 * Native embedded x2many lists render without selection checkboxes
 * (ListRenderer.allowSelectors defaults to false; only standalone list
 * controllers enable them). This widget turns the selectors on and shows a
 * toolbar button that deletes every selected row through the same
 * StaticList.delete() path used by the per-row cog menu, so saved lines are
 * removed with the ORM delete command on form save and unsaved inline rows
 * are simply dropped.
 */
export class X2ManyMultiDeleteField extends X2ManyField {
    static template = "mes_core.X2ManyMultiDelete";

    get rendererProps() {
        const props = super.rendererProps;
        props.allowSelectors = true;
        return props;
    }

    get selection() {
        // StaticList.selection is always empty; read the records instead.
        return this.list instanceof StaticList ? staticListSelection(this.list) : this.list.selection;
    }

    get canDeleteSelection() {
        return !this.props.readonly && this.selection.length > 0;
    }

    get deleteSelectedLabel() {
        return _t("Delete Selected (%s)", this.selection.length);
    }

    async deleteSelected() {
        // StaticList.delete runs through the model mutex; iterate over a copy
        // because the live selection array shrinks as records are removed.
        for (const record of [...this.selection]) {
            // eslint-disable-next-line no-await-in-loop
            await this.list.delete(record);
        }
    }
}

// Must be registered as a descriptor spreading x2ManyField (not a bare
// component): extractProps/useSubView build the sub-view props (views,
// viewMode, relatedFields...) the widget relies on. A bare component breaks
// the generic Field wrapper with "Cannot read properties of undefined".
export const x2ManyMultiDeleteField = {
    ...x2ManyField,
    component: X2ManyMultiDeleteField,
};

registry.category("fields").add("x2many_multidelete", x2ManyMultiDeleteField);
