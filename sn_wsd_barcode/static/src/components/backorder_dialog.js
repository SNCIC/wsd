import { Dialog } from "@web/core/dialog/dialog";
import { Component, t, useProps } from "@odoo/owl";

export class BackorderDialog extends Component {
    static components = { Dialog };
    static template = "sn_wsd_barcode.BackorderDialog";
    props = useProps({
        displayUoM: t.boolean(),
        uncompletedLines: t.array(),
        onApply: t.function(),
        close: t.function(),
    });

    async _onApply() {
        await this.props.onApply();
        this.props.close();
    }
}
