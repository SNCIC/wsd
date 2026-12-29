import { BarcodePlugin } from "@barcodes/barcode_plugin";
import { Component, usePlugin, useProps, xml } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useBus } from "@web/core/utils/hooks";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

/**
 * Writes every scanned barcode into its field, so that an onchange on that
 * field can react to it. Replaces the `barcode_handler` field widget that
 * 20.0 removed together with `barcodes.barcode_events_mixin`; it is used on
 * the scrap forms (stock.move flagged is_scrap).
 */
export class ScanHandlerField extends Component {
    static template = xml`<t/>`;
    props = useProps(standardFieldProps);

    setup() {
        const barcode = usePlugin(BarcodePlugin);
        useBus(barcode.bus, "barcode_scanned", (ev) => this.onBarcodeScanned(ev));
    }

    onBarcodeScanned(event) {
        const { barcode } = event.detail;
        this.props.record.update({ [this.props.name]: barcode });
    }
}

export const scanHandlerField = {
    component: ScanHandlerField,
};

registry.category("fields").add("sn_wsd_barcode_scan_handler", scanHandlerField);
