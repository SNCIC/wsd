import { Component, proxy, usePlugin } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { ActionManagerPlugin } from "@web/webclient/actions/action_plugin";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

export class MesPdaWorkbench extends Component {
    static template = "mes_core.PdaWorkbench";
    static props = { ...standardActionServiceProps };

    setup() {
        this.action = usePlugin(ActionManagerPlugin);
        const apps = this.collectApps();
        const ctx = this.props.action?.context || {};
        const requestedApp = ctx.default_pda_app || "";
        const initialApp = apps.some((a) => a.id === requestedApp) ? requestedApp : "";

        this.state = proxy({
            apps,
            activeAppId: initialApp,
            pdaContext: { ...ctx },
            scannerMode: true,
            soundEnabled: true,
        });
    }

    collectApps() {
        const entries = registry.category("mes_pda_apps").getEntries();
        return entries
            .map(([id, def]) => ({
                id,
                sequence: def.sequence ?? 50,
                title: def.title || id,
                subtitle: def.subtitle || "",
                icon: def.icon === undefined ? "smartphone" : (def.icon || ""),
                accent: def.accent || "primary",
                Component: def.Component,
            }))
            .sort((a, b) => a.sequence - b.sequence || a.id.localeCompare(b.id));
    }

    getActiveApp() {
        return this.state.apps.find((a) => a.id === this.state.activeAppId) || null;
    }

    get pdaAppProps() {
        return {
            pdaContext: this.state.pdaContext,
            scannerMode: this.state.scannerMode,
            soundEnabled: this.state.soundEnabled,
            onNavigate: (appId, ctx) => this.selectApp(appId, ctx),
        };
    }

    selectApp(appId, extraContext = {}) {
        this.state.activeAppId = appId || "";
        if (extraContext && Object.keys(extraContext).length) {
            this.state.pdaContext = { ...this.state.pdaContext, ...extraContext };
        }
    }

    goHome() {
        this.state.activeAppId = "";
    }

    toggleScannerMode() {
        this.state.scannerMode = !this.state.scannerMode;
    }

    toggleSound() {
        this.state.soundEnabled = !this.state.soundEnabled;
    }

    exitPda() {
        this.action.doAction("mes_core.mes_unit_action");
    }
}

registry.category("actions").add("mes_core_pda_workbench", MesPdaWorkbench);
