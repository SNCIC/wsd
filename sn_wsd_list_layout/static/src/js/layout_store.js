/** @odoo-module **/

import { browser } from "@web/core/browser/browser";
import { session } from "@web/session";
import { user } from "@web/core/user";

const SAVE_DEBOUNCE = 800;

/**
 * Server-side named column layouts of a list view, with ir.filters-like
 * sharing semantics: private layouts belong to their creator, shared
 * ones (empty users) are selectable by everyone, and each user
 * independently picks the layout applied on a given view through a
 * selection row.
 */
export class ListLayoutStore {
    /**
     * @param {import("@web/core/utils/hooks").ORM} orm
     * @param {{resModel: string, viewId: number|false, relationalField: string|false}} identity
     */
    constructor(orm, identity) {
        this.orm = orm;
        this.identity = identity;
        // {layouts: [{id, name, shared, mine, isAuto, order, optional,
        //  widths, tableWidth}], selectedId: number|false}
        // Null while not loaded yet.
        this.data = null;
        this.saveTimer = null;
        this.pending = null;
    }

    get model() {
        return "sn.list.column.layout";
    }

    async load() {
        try {
            this.data = await this.orm.call(this.model, "get_layouts", [
                this.identity.resModel,
                this.identity.viewId,
                this.identity.relationalField,
            ]);
        } catch {
            // Never break the list view because of the layout storage.
            this.data = { layouts: [], selectedId: false };
        }
    }

    // ------------------------------------------------------------------
    // Accessors applied by the renderer
    // ------------------------------------------------------------------

    getSelectedLayout() {
        if (!this.data) {
            return null;
        }
        const selected = this.data.layouts.find(
            (layout) => layout.id === this.data.selectedId
        );
        if (selected) {
            return selected;
        }
        // The auto layout applies when nothing else is selected, and
        // covers the not-yet-created row of a first customization.
        return this.data.layouts.find((layout) => layout.isAuto && layout.mine) || null;
    }

    getOrder() {
        return this.getSelectedLayout()?.order || null;
    }

    getOptional() {
        const optional = this.getSelectedLayout()?.optional;
        return optional || null;
    }

    getWidths() {
        return this.getSelectedLayout()?.widths || null;
    }

    getTableWidth() {
        return this.getSelectedLayout()?.tableWidth || null;
    }

    getLayouts() {
        return this.data?.layouts || [];
    }

    getSelectedId() {
        return this.data?.selectedId || null;
    }

    /**
     * Sort the given columns following the selected layout order.
     * Columns missing from it (e.g. added by a module upgrade) keep
     * their relative arch order after the known ones.
     *
     * @param {Object[]} columns
     * @returns {Object[]}
     */
    orderColumns(columns) {
        const order = this.getOrder();
        if (!order || !order.length) {
            return columns;
        }
        const indexById = new Map(order.map((id, index) => [id, index]));
        return columns
            .map((column, position) => ({
                column,
                key: indexById.has(column.id)
                    ? indexById.get(column.id)
                    : order.length + position,
            }))
            .sort((left, right) => left.key - right.key)
            .map((entry) => entry.column);
    }

    // ------------------------------------------------------------------
    // Writes: adjustments go to the selected private layout, or spawn
    // one when nothing (or a shared layout) is selected - shared
    // layouts are never silently mutated.
    // ------------------------------------------------------------------

    /**
     * @param {Partial<{order: string[], optional: string[], widths: Object, tableWidth: string|false}>} patch
     */
    save(patch) {
        if (!this.data) {
            return;
        }
        const target = this.getWritableTarget();
        Object.assign(target, patch);
        if (this.pending) {
            Object.assign(this.pending.values, patch);
        } else {
            this.pending = { id: target.id, values: { ...patch } };
        }
        browser.clearTimeout(this.saveTimer);
        this.saveTimer = browser.setTimeout(() => this.flush(), SAVE_DEBOUNCE);
    }

    getWritableTarget() {
        const selected = this.getSelectedLayout();
        if (selected && !selected.shared) {
            return selected;
        }
        // No selection, or a shared layout is applied: work on a private
        // copy so shared layouts are only changed explicitly.
        let target = this.data.layouts.find(
            (layout) => layout.isAuto && layout.mine
        );
        if (!target) {
            target = {
                id: null,
                name: selected ? `${selected.name} (copy)` : "",
                shared: false,
                mine: true,
                manageable: true,
                isAuto: true,
                order: selected?.order || null,
                optional: selected?.optional || null,
                widths: selected?.widths || null,
                tableWidth: selected?.tableWidth || null,
            };
            this.data.layouts.push(target);
        } else if (target.id) {
            this.select(target);
        }
        return target;
    }

    async flush() {
        browser.clearTimeout(this.saveTimer);
        this.saveTimer = null;
        const pending = this.pending;
        this.pending = null;
        if (!pending) {
            return;
        }
        try {
            if (pending.id) {
                await this.orm.call(this.model, "save_layout", [pending.id, pending.values]);
            } else {
                const layout = this.data.layouts.find((l) => l.id === null);
                const values = { ...pending.values, isAuto: true };
                const id = await this.orm.call(this.model, "create_layout", [
                    this.identity.resModel,
                    layout?.name || "",
                    values,
                    this.identity.viewId,
                    this.identity.relationalField,
                ]);
                if (layout) {
                    layout.id = id;
                    layout.name = layout.name || "";
                }
                await this.orm.call(this.model, "select_layout", [
                    id,
                    this.identity.resModel,
                    this.identity.viewId,
                    this.identity.relationalField,
                ]);
            }
        } catch {
            // Layout persistence is best effort; keep the layout active
            // locally for the current session.
        }
    }

    // ------------------------------------------------------------------
    // Menu actions
    // ------------------------------------------------------------------

    async select(layoutOrId) {
        const layout = isNaN(Number(layoutOrId))
            ? layoutOrId
            : this.getLayouts().find((l) => l.id === Number(layoutOrId));
        if (!this.data) {
            return;
        }
        this.data.selectedId = layout?.id || false;
        try {
            await this.orm.call(this.model, "select_layout", [
                layout?.id || false,
                this.identity.resModel,
                this.identity.viewId,
                this.identity.relationalField,
            ]);
        } catch {
            // See flush().
        }
    }

    async clearSelection() {
        await this.flush();
        const auto = this.data?.layouts.find((l) => l.isAuto && l.mine);
        if (auto?.id) {
            await this.orm.call(this.model, "delete_layout", [auto.id]);
        }
        if (this.data) {
            this.data.layouts = this.data.layouts.filter((l) => l !== auto);
        }
        await this.select(null);
    }

    async saveAsNew(name) {
        await this.flush();
        // The renderer passes the current state through save() just
        // before; build the layout from the current in-memory state.
        const current = this.getWritableTarget();
        const values = {
            order: current.order,
            optional: current.optional,
            widths: current.widths,
            tableWidth: current.tableWidth,
            isAuto: false,
        };
        try {
            const id = await this.orm.call(this.model, "create_layout", [
                this.identity.resModel,
                name,
                values,
                this.identity.viewId,
                this.identity.relationalField,
            ]);
            this.data.layouts.push({
                id,
                name,
                shared: false,
                mine: true,
                ...values,
            });
            // Drop the auto layout it replaces, then select the new one.
            const auto = this.data.layouts.find(
                (l) => l.isAuto && l.mine && l.id && l.id !== id
            );
            if (auto?.id) {
                await this.orm.call(this.model, "delete_layout", [auto.id]);
                this.data.layouts = this.data.layouts.filter((l) => l !== auto);
            }
            await this.select(id);
        } catch {
            // See flush().
        }
    }

    async shareLayout(id, shared) {
        try {
            await this.orm.call(this.model, "share_layout", [id, shared]);
            const layout = this.data.layouts.find((l) => l.id === id);
            if (layout) {
                layout.shared = shared;
                layout.mine = !shared;
            }
        } catch {
            // See flush().
        }
    }

    async removeLayout(id) {
        await this.orm.call(this.model, "delete_layout", [id]);
        this.data.layouts = this.data.layouts.filter((l) => l.id !== id);
        if (this.data.selectedId === id) {
            await this.select(null);
        }
    }

    // ------------------------------------------------------------------
    // One-shot migration from the former client side storages (the core
    // optional fields localStorage key and the atliis column width one)
    // ------------------------------------------------------------------

    atliisStorageKey(viewKey) {
        return `atliis.list_column_widths.${session.db}.${user.userId}.${viewKey}`;
    }

    /**
     * Harvest the former core optional fields selection, when the server
     * has no layout for this view yet.
     *
     * @param {string} coreStorageKey the `optional_fields,...` key of the renderer
     * @returns {string[]|null} list of active optional field names
     */
    migrateOptional(coreStorageKey) {
        if (this.data && (this.data.layouts.length || this.data.selectedId)) {
            return null;
        }
        try {
            const rawValue = browser.localStorage.getItem(coreStorageKey);
            if (rawValue === null) {
                return null;
            }
            const optional = rawValue ? rawValue.split(",") : [];
            this.save({ optional });
            browser.localStorage.removeItem(coreStorageKey);
            return optional;
        } catch {
            return null;
        }
    }

    /**
     * Harvest the former atliis column widths, when no layout with
     * widths applies. Called from the renderer with the live table,
     * because the stored widths are indexed by header position and must
     * be mapped back to column names.
     *
     * @param {HTMLElement} table
     * @param {Object[]} columns active columns of the renderer
     * @param {string} viewKey the renderer view key (part of the atliis storage key)
     * @returns {Object|null} mapping column name -> width in px
     */
    migrateWidths(table, columns, viewKey) {
        if (this.getWidths()) {
            return null;
        }
        try {
            const rawValue = browser.localStorage.getItem(this.atliisStorageKey(viewKey));
            if (!rawValue) {
                return null;
            }
            const payload = JSON.parse(rawValue);
            const headers = [...table.querySelectorAll("thead th")];
            const hash = `${columns.map((column) => column.id).join("/")}/${headers.length}`;
            if (!payload || !Array.isArray(payload.widths) || payload.hash !== hash) {
                return null;
            }
            const widths = {};
            headers.forEach((th, index) => {
                const width = payload.widths[index];
                if (th.dataset.name && Number.isFinite(width) && width > 0) {
                    widths[th.dataset.name] = Math.floor(width);
                }
            });
            if (!Object.keys(widths).length) {
                return null;
            }
            const patch = { widths };
            if (payload.tableWidth) {
                patch.tableWidth = payload.tableWidth;
            }
            this.save(patch);
            browser.localStorage.removeItem(this.atliisStorageKey(viewKey));
            return widths;
        } catch {
            return null;
        }
    }
}
