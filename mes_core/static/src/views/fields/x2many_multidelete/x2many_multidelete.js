/** @odoo-module **/

import { X2ManyField, x2ManyField } from "@web/views/fields/x2many/x2many_field";
import { ListRenderer, listRendererProps } from "@web/views/list/list_renderer";
import { t } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { StaticList } from "@web/model/relational_model/static_list";
import { x2ManyCommands } from "@web/core/orm_plugin";

/**
 * Embedded x2many lists are StaticList datapoints, which unlike DynamicList
 * have no toggleSelection() and whose selection getter always returns [].
 * The header "select all" checkbox and the checked state therefore must be
 * computed from the records themselves.
 */
function staticListSelection(list) {
    return list.records.filter((record) => record.selected);
}

// Owl validates every props key against the component's declared schema:
// declare the mesMultiDelete flag passed by X2ManyMultiDeleteField below as
// optional so other ListRenderer usages are unaffected.
listRendererProps.mesMultiDelete ??= t.any().optional();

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
    get mesSelection() {
        // StaticList.selection is always empty; read the records instead.
        const list = this.props.list;
        return list instanceof StaticList ? staticListSelection(list) : list.selection;
    },
    get mesSelectionCount() {
        return this.mesSelection.length;
    },
    get mesDeleteSelectedLabel() {
        return _t("Delete Selected (%s)", this.mesSelectionCount);
    },
    async deleteSelectedRows() {
        // Batch all DELETE commands in one mutex transaction instead of one
        // delete() per row: the list is re-rendered once, saved lines get a
        // single ORM delete set on form save, unsaved inline rows are simply
        // dropped. Mirrors StaticList.delete() with a multi-command payload.
        const list = this.props.list;
        const records = [...this.mesSelection];
        await list.model.mutex.exec(async () => {
            await list._applyCommands(
                records.map((record) => [
                    x2ManyCommands.DELETE,
                    record.resId || record._virtualId,
                ])
            );
            // All records of last page are deleted => reload the new last page
            if (list.count === list.offset) {
                await list._load({ offset: Math.max(list.offset - list.limit, 0) });
            }
            await list._onUpdate();
        });
    },
});

/**
 * One2many field widget adding multi-row delete to an embedded list.
 *
 * Native embedded x2many lists render without selection checkboxes
 * (ListRenderer.allowSelectors defaults to false; only standalone list
 * controllers enable them). This widget turns the selectors on and marks
 * the renderer with mesMultiDelete so the footer add-row cell (next to
 * "Add a line") renders a bulk delete button for the selected rows. Rows
 * are removed through the same StaticList.delete() path used by the
 * per-row cog menu: saved lines go through the ORM delete command on form
 * save, unsaved inline rows are simply dropped.
 */
export class X2ManyMultiDeleteField extends X2ManyField {
    static template = "mes_core.X2ManyMultiDelete";

    get rendererProps() {
        const props = super.rendererProps;
        // Only the embedded list renderer understands these props; passing them
        // to KanbanRenderer would fail Owl prop validation.
        if (this.props.viewMode === "list") {
            props.allowSelectors = true;
            props.mesMultiDelete = true;
        }
        return props;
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
