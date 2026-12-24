/** @odoo-module **/

import { registry } from "@web/core/registry";

// Community Odoo 19 views (purchase, account, crm, project...) declare
// widget="res_partner_many2one" on partner fields, but the widget is only
// shipped with the partner_autocomplete addon (or Enterprise). Without it
// the web client falls back to the plain many2one and logs "Missing widget:
// res_partner_many2one" on every form. Register the plain many2one under
// that name so the forms behave the same and the console stays clean; a
// real definition, if any, wins.
//
// The registration is deferred past the synchronous module-start sweep:
// partner_autocomplete adds its widget WITHOUT a contains() guard, so an
// eager alias makes that module crash ("key already exists") and takes the
// whole web client down with it. A microtask runs right after the bundle
// finished starting its modules and still long before the first view
// renders, so the alias only claims the name when nobody else did.
const fields = registry.category("fields");
queueMicrotask(() => {
    if (!fields.contains("res_partner_many2one")) {
        fields.add("res_partner_many2one", fields.get("many2one"));
    }
});
