/** @odoo-module **/

import { browser } from "@web/core/browser/browser";
import { _t } from "@web/core/l10n/translation";
import {
    onMounted,
    onPatched,
    onWillStart,
    onWillUnmount,
    usePlugin,
} from "@odoo/owl";
import { NotificationPlugin } from "@web/core/notifications/notification_plugin";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { useExternalListener } from "@web/owl2/utils";
import { ListRenderer } from "@web/views/list/list_renderer";
import { ListLayoutStore } from "./layout_store";

const DRAG_THRESHOLD = 6;

/**
 * Server-side layout of list views, on top of the core ListRenderer:
 *
 * - column order: header cells are dragged to reorder the columns, and
 *   the order is restored from the server layout;
 * - optional columns: the gear dropdown selection is stored on the
 *   server instead of the browser localStorage;
 * - column widths: the former atliis_list_column_width_saver behaviour,
 *   absorbed here with the same storage.
 *
 * The layout of a view is private to the user who customized it, until
 * it is explicitly saved for everyone from the gear dropdown.
 */
patch(ListRenderer.prototype, {
    setup() {
        super.setup(...arguments);
        const nested = this.props.nestedKeyOptionalFieldsData;
        this.layoutStore = new ListLayoutStore(useService("orm"), {
            resModel: this.props.list.resModel,
            viewId: nested ? false : this.env.config.viewId || false,
            relationalField: nested ? nested.field : false,
        });
        this.layoutViewKey = this.createViewKey();
        this.notificationService = usePlugin(NotificationPlugin);
        this.layoutResizeActive = false;

        onWillStart(() => this.layoutStore.load());

        // Column widths: save the layout once a manual resize is over.
        // The starting left click is ignored, like atliis did.
        const originalStartResize = this.columnWidths.onStartResize.bind(this.columnWidths);
        this.columnWidths.onStartResize = (ev) => {
            this.layoutResizeActive = true;
            originalStartResize(ev);
        };
        const stopLayoutResize = (ev) => {
            if (!this.layoutResizeActive) {
                return;
            }
            if (ev.type === "pointerdown" && ev.button === 0) {
                return;
            }
            browser.setTimeout(() => {
                this.layoutResizeActive = false;
                this.saveColumnWidths();
            });
        };
        useExternalListener(window, "pointerup", stopLayoutResize);
        useExternalListener(window, "pointerdown", stopLayoutResize);
        useExternalListener(window, "keydown", stopLayoutResize);
        const originalResetWidths = this.columnWidths.resetWidths.bind(this.columnWidths);
        this.columnWidths.resetWidths = () => {
            this.layoutStore.save({ widths: {}, tableWidth: null });
            originalResetWidths();
        };

        // The core width algorithm rewrites the header widths on every
        // render, so the stored ones are reapplied right after it.
        const restoreLayout = () => {
            browser.setTimeout(() => {
                this.applyStoredColumnWidths();
                this.mountColumnDrag();
                this.mountLayoutMenu();
            });
        };
        onMounted(restoreLayout);
        onPatched(restoreLayout);

        // The gear dropdown content is (re)built by the Dropdown component
        // each time it opens, in a popover teleported at the body level;
        // the share/reset entries are injected there by observing the body.
        this.layoutMenuObserver = new MutationObserver(() =>
            this.injectLayoutMenuEntries()
        );
        onMounted(() => {
            this.layoutMenuObserver.observe(document.body, {
                childList: true,
                subtree: true,
            });
        });
        onWillUnmount(() => this.layoutMenuObserver.disconnect());
    },

    // ------------------------------------------------------------------
    // Column order
    // ------------------------------------------------------------------

    processAllColumn() {
        return this.layoutStore.orderColumns(super.processAllColumn(...arguments));
    },

    getActiveColumns() {
        return this.layoutStore.orderColumns(super.getActiveColumns(...arguments));
    },

    getHeaderOffset() {
        return this.hasSelectors ? 1 : 0;
    },

    /**
     * Column dragging is bound at the DOM level on the header cells, like
     * the column filter buttons of sn_wsd_list, so that list renderer
     * subclasses with their own template are covered as well.
     */
    mountColumnDrag() {
        const table = this.tableRef && this.tableRef.el;
        if (!table) {
            return;
        }
        for (const th of table.querySelectorAll("thead th[data-name]")) {
            if (th.dataset.layoutDragBound) {
                continue;
            }
            th.dataset.layoutDragBound = "1";
            th.addEventListener("pointerdown", (ev) => {
                this.onColumnDragStart(ev, th);
            });
        }
    },

    onColumnDragStart(ev, th) {
        if (ev.button !== 0 || ev.pointerType === "touch") {
            return;
        }
        if (ev.target.closest(".o_resize, .o_column_filter_button, button, input")) {
            return;
        }
        const startX = ev.clientX;
        const table = this.tableRef.el;
        let dragging = false;
        const move = (moveEv) => {
            if (!dragging) {
                if (Math.abs(moveEv.clientX - startX) < DRAG_THRESHOLD) {
                    return;
                }
                dragging = true;
                th.classList.add("o_column_dragging");
            }
            moveEv.preventDefault();
            this.updateColumnDropIndicator(moveEv.clientX);
        };
        const stop = (stopEv) => {
            window.removeEventListener("pointermove", move);
            window.removeEventListener("pointerup", stop);
            window.removeEventListener("pointercancel", stop);
            this.clearColumnDropIndicator();
            if (!dragging) {
                return;
            }
            th.classList.remove("o_column_dragging");
            this.preventReorder = true;
            browser.setTimeout(() => (this.preventReorder = false));
            this.finishColumnDrag(th, stopEv.clientX ?? startX);
        };
        window.addEventListener("pointermove", move);
        window.addEventListener("pointerup", stop);
        window.addEventListener("pointercancel", stop);
    },

    /**
     * @param {number} clientX
     * @returns {{index: number, before: boolean}|null} insertion point in
     *          this.columns, null when the pointer is outside the headers
     */
    getDropTarget(clientX) {
        const table = this.tableRef.el;
        const headers = [...table.querySelectorAll("thead th")];
        const offset = this.getHeaderOffset();
        for (let index = 0; index < headers.length; index++) {
            const rect = headers[index].getBoundingClientRect();
            if (clientX < rect.left || clientX > rect.right) {
                continue;
            }
            const columnIndex = index - offset;
            if (columnIndex < 0) {
                return { index: 0, before: true };
            }
            if (columnIndex >= this.columns.length) {
                return { index: this.columns.length - 1, before: false };
            }
            return { index: columnIndex, before: clientX < rect.left + rect.width / 2 };
        }
        return null;
    },

    updateColumnDropIndicator(clientX) {
        this.clearColumnDropIndicator();
        const table = this.tableRef.el;
        const headers = [...table.querySelectorAll("thead th")];
        const target = this.getDropTarget(clientX);
        if (!target) {
            return;
        }
        const th = headers[target.index + this.getHeaderOffset()];
        th.classList.add(target.before ? "o_column_drop_before" : "o_column_drop_after");
    },

    clearColumnDropIndicator() {
        const table = this.tableRef && this.tableRef.el;
        if (!table) {
            return;
        }
        for (const th of table.querySelectorAll(
            ".o_column_drop_before, .o_column_drop_after"
        )) {
            th.classList.remove("o_column_drop_before", "o_column_drop_after");
        }
    },

    finishColumnDrag(th, clientX) {
        const table = this.tableRef.el;
        const headers = [...table.querySelectorAll("thead th")];
        const from = headers.indexOf(th) - this.getHeaderOffset();
        const target = this.getDropTarget(clientX);
        if (from < 0 || from >= this.columns.length || !target) {
            return;
        }
        let to = target.before ? target.index : target.index + 1;
        if (to > from) {
            to--;
        }
        if (to === from) {
            return;
        }
        const [moved] = this.columns.splice(from, 1);
        this.columns.splice(to, 0, moved);
        this.layoutStore.save(this.buildLayoutSnapshot());
        this.render();
    },

    // ------------------------------------------------------------------
    // Optional columns
    // ------------------------------------------------------------------

    computeOptionalActiveFields() {
        const stored = this.layoutStore.getOptional();
        if (stored) {
            return this.buildOptionalActiveFields(new Set(stored));
        }
        const migrated = this.layoutStore.migrateOptional(this.keyOptionalFields);
        if (migrated) {
            return this.buildOptionalActiveFields(new Set(migrated));
        }
        return super.computeOptionalActiveFields(...arguments);
    },

    buildOptionalActiveFields(activeNames) {
        const optionalActiveFields = {};
        for (const col of this.allColumns) {
            if (col.type === "field" && col.optional) {
                optionalActiveFields[col.name] = activeNames.has(col.name);
            }
        }
        return optionalActiveFields;
    },

    getActiveOptionalNames() {
        return this.allColumns
            .filter(
                (col) =>
                    col.type === "field" &&
                    col.optional &&
                    this.optionalActiveFields[col.name]
            )
            .map((col) => col.name);
    },

    saveOptionalActiveFields() {
        this.layoutStore.save(this.buildLayoutSnapshot());
    },

    /**
     * Full layout state, sent with every save so that a layout row is
     * never created with missing keys (which would reset the parts of
     * the layout the current change does not touch).
     */
    buildLayoutSnapshot() {
        return {
            order: this.columns.map((column) => column.id),
            optional: this.getActiveOptionalNames(),
        };
    },

    // ------------------------------------------------------------------
    // Column widths
    // ------------------------------------------------------------------

    applyStoredColumnWidths() {
        const table = this.tableRef && this.tableRef.el;
        if (!table) {
            return;
        }
        let widths = this.layoutStore.getWidths();
        if (!widths) {
            widths = this.layoutStore.migrateWidths(
                table,
                this.columns,
                this.layoutViewKey
            );
        }
        if (!widths) {
            return;
        }
        table.style.tableLayout = "fixed";
        for (const th of table.querySelectorAll("thead th[data-name]")) {
            const width = widths[th.dataset.name];
            if (width) {
                th.style.width = `${Math.floor(width)}px`;
            }
        }
        const tableWidth = this.layoutStore.getTableWidth();
        if (tableWidth) {
            table.style.width = tableWidth;
        }
    },

    collectColumnWidths() {
        const table = this.tableRef && this.tableRef.el;
        if (!table) {
            return null;
        }
        const widths = {};
        for (const th of table.querySelectorAll("thead th[data-name]")) {
            widths[th.dataset.name] = Math.floor(th.getBoundingClientRect().width);
        }
        return { widths, tableWidth: table.style.width || null };
    },

    saveColumnWidths() {
        const collected = this.collectColumnWidths();
        if (collected) {
            this.layoutStore.save({ ...this.buildLayoutSnapshot(), ...collected });
        }
    },

    // ------------------------------------------------------------------
    // Gear dropdown: named layout list and actions
    // ------------------------------------------------------------------

    mountLayoutMenu() {
        this.injectLayoutMenuEntries();
    },

    injectLayoutMenuEntries() {
        const optionalNames = new Set(
            this.allColumns
                .filter((col) => col.type === "field" && col.optional)
                .map((col) => col.name)
        );
        if (!optionalNames.size) {
            return;
        }
        // The optional columns dropdown is rendered as a popover at the
        // body level; recognize it by its optional field checkboxes.
        for (const menu of document.querySelectorAll(".o_popover.o-dropdown--menu")) {
            if (menu.querySelector(".o_list_layout_menu_entries")) {
                continue;
            }
            const checkboxes = [...menu.querySelectorAll("input[type=checkbox][name]")];
            const isOptionalColumnsMenu = checkboxes.some((cb) =>
                optionalNames.has(cb.name)
            );
            if (!isOptionalColumnsMenu) {
                continue;
            }
            menu.appendChild(this.buildLayoutMenu());
        }
    },

    buildLayoutMenu() {
        const wrapper = document.createElement("div");
        wrapper.className = "o_list_layout_menu_entries";
        wrapper.appendChild(this.makeMenuDivider());
        const title = document.createElement("div");
        title.className = "o_list_layout_menu_title";
        title.textContent = _t("Layouts");
        wrapper.appendChild(title);
        for (const layout of this.layoutStore.getLayouts()) {
            wrapper.appendChild(this.makeLayoutItem(layout));
        }
        const clear = this.makeMenuEntry(_t("Stop using a layout"), () =>
            this.clearListLayoutSelection()
        );
        clear.classList.add("o_list_layout_clear");
        wrapper.appendChild(clear);
        wrapper.appendChild(this.makeMenuDivider());
        wrapper.appendChild(this.makeLayoutSaveRow());
        return wrapper;
    },

    makeLayoutItem(layout) {
        const item = document.createElement("a");
        item.setAttribute("role", "menuitem");
        item.setAttribute("tabindex", "-1");
        item.setAttribute("href", "#");
        item.className = "o-dropdown-item o_list_layout_item d-flex align-items-center gap-1";
        const selected = this.layoutStore.getSelectedId() === layout.id;
        const name = document.createElement("span");
        name.className = "text-truncate flex-grow-1";
        name.textContent = layout.name || _t("My layout");
        item.innerHTML = `<i class="fa fa-fw ${selected ? "fa-check" : ""}"></i>`;
        item.appendChild(name);
        if (layout.shared) {
            const badge = document.createElement("span");
            badge.className = "badge rounded-pill text-bg-light o_list_layout_badge";
            badge.textContent = _t("Shared");
            item.appendChild(badge);
        }
        const actions = document.createElement("span");
        actions.className = "o_list_layout_item_actions d-flex gap-1";
        item.appendChild(actions);
        item.addEventListener("click", (ev) => {
            ev.stopPropagation();
            ev.preventDefault();
            this.closeLayoutMenu();
            this.selectListLayout(layout.id);
        });
        if (layout.manageable) {
            const share = document.createElement("i");
            share.className = `fa fa-fw ${layout.shared ? "lock" : "share"}`;
            share.setAttribute(
                "title",
                layout.shared ? _t("Make private") : _t("Share with everyone")
            );
            share.addEventListener("click", (ev) => {
                ev.stopPropagation();
                ev.preventDefault();
                this.shareListLayout(layout.id, !layout.shared);
                this.refreshLayoutMenu();
            });
            actions.appendChild(share);
            const del = document.createElement("i");
            del.className = "fa fa-fw fa-trash-o";
            del.setAttribute("title", _t("Delete this layout"));
            del.addEventListener("click", (ev) => {
                ev.stopPropagation();
                ev.preventDefault();
                if (layout.shared && !window.confirm(
                    _t("This layout is shared: everyone using it will fall back to their default columns. Delete it anyway?")
                )) {
                    return;
                }
                this.removeListLayout(layout.id);
            });
            actions.appendChild(del);
        }
        return item;
    },

    makeLayoutSaveRow() {
        const row = document.createElement("div");
        row.className = "o_list_layout_save_row px-2 pb-2";
        const input = document.createElement("input");
        input.type = "text";
        input.className = "o_input o_list_layout_name_input w-100 mb-2";
        input.placeholder = _t("Layout name");
        const button = document.createElement("button");
        button.type = "button";
        button.className = "btn btn-primary w-100";
        button.textContent = _t("Save as new layout");
        button.addEventListener("click", (ev) => {
            ev.stopPropagation();
            const name = input.value.trim();
            if (!name) {
                input.focus();
                return;
            }
            this.closeLayoutMenu();
            this.saveLayoutAsNew(name);
        });
        input.addEventListener("keydown", (ev) => {
            if (ev.key === "Enter") {
                ev.preventDefault();
                ev.stopPropagation();
                button.click();
            }
        });
        row.appendChild(input);
        row.appendChild(button);
        return row;
    },

    makeMenuDivider() {
        const divider = document.createElement("div");
        divider.setAttribute("role", "separator");
        divider.className = "dropdown-divider";
        return divider;
    },

    makeMenuEntry(label, action) {
        const entry = document.createElement("a");
        entry.setAttribute("role", "menuitem");
        entry.setAttribute("tabindex", "-1");
        entry.setAttribute("href", "#");
        entry.className = "o-dropdown-item d-flex align-items-center";
        entry.textContent = label;
        entry.addEventListener("click", (ev) => {
            ev.stopPropagation();
            ev.preventDefault();
            this.closeLayoutMenu();
            action();
        });
        return entry;
    },

    closeLayoutMenu() {
        const toggle = document.querySelector(
            ".o_optional_columns_dropdown button[aria-expanded=true]"
        );
        toggle?.click();
    },

    refreshLayoutMenu() {
        const menu = document.querySelector(".o_list_layout_menu_entries");
        if (menu) {
            menu.replaceWith(this.buildLayoutMenu());
        }
    },

    async selectListLayout(layoutId) {
        await this.layoutStore.flush();
        await this.layoutStore.select(layoutId);
        this.render();
    },

    async saveLayoutAsNew(name) {
        this.layoutStore.save(this.buildLayoutSnapshot());
        await this.layoutStore.saveAsNew(name);
        this.notificationService.add(_t("Layout saved."), { type: "success" });
        this.render();
    },

    async shareListLayout(layoutId, shared) {
        await this.layoutStore.shareLayout(layoutId, shared);
    },

    async removeListLayout(layoutId) {
        // The effective layout may be the auto one, which has no
        // selection row: compare against the applied layout.
        const effective = this.layoutStore.getSelectedLayout();
        const wasSelected = effective?.id === layoutId;
        await this.layoutStore.removeLayout(layoutId);
        this.closeLayoutMenu();
        if (wasSelected) {
            this.render();
        }
    },

    async clearListLayoutSelection() {
        await this.layoutStore.clearSelection();
        this.render();
    },
});
