/** @odoo-module **/

import { registry } from "@web/core/registry";

// Community Odoo 19 views (purchase, account, crm, project...) declare
// widget="res_partner_many2one" on partner fields, but the widget is only
// shipped with Enterprise. The web client then falls back to the plain
// many2one and logs "Missing widget: res_partner_many2one" on every form.
// Register the plain many2one under that name so the forms behave the same
// and the console stays clean; an Enterprise definition, if any, wins.
const fields = registry.category("fields");
if (!fields.contains("res_partner_many2one")) {
    fields.add("res_partner_many2one", fields.get("many2one"));
}
