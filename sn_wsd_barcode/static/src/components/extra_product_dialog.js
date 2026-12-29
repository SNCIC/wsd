import { onWillStart, t, useProps } from "@odoo/owl";
import { CheckBox } from "@web/core/checkbox/checkbox";
import {
    ConfirmationDialog,
    confirmationDialogProps,
} from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";
import { user } from "@web/core/user";

export class ExtraProductDialog extends ConfirmationDialog {
    static template = "sn_wsd_barcode.ExtraProductDialog";
    static components = { ...ConfirmationDialog.components, CheckBox };
    props = useProps({
        ...confirmationDialogProps,
        body: t.string().optional(
            _t(
                "Following scanned products are not reserved for this transfer. Are you sure you want to add them?"
            )
        ),
        title: t.any().optional(_t("Add extra product?")),
        products: t.instanceOf(Map),
    });

    setup() {
        super.setup();
        onWillStart(async () => {
            this.displayUOM = await user.hasGroup("uom.group_uom");
        });
    }

    onCheckboxChange(productData) {
        productData.confirmed = !productData.confirmed;
    }
}
