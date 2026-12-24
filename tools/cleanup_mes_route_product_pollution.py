"""Remove the product-level pollution left by the old route clone logic.

Cloning a route (MO override, new version, Kingdee import) used to copy the
source ``product_ids`` m2m onto the new route, so every product kept every
derived route as an "applicable" route. The model code is fixed; this one-off
script cleans the existing rows.

Rules:
* MO override routes with execution history are never unlinked: only their
  product bindings are removed, so ``mes.route.product.record`` gets
  ``unbound_on`` stamped and the MO / work report history stays intact.
* A draft version may be unlinked only when it is unreferenced and has no
  work reports.
* Unrelated standard routes (for example RT203140 / route 1955) are left alone.

Environment (defaults are the production case of 2026-12-24):
    ROUTE_CLEAN_APPLY           "1" writes; anything else is a dry run
    ROUTE_CLEAN_UNBIND_ROUTES   comma ids of routes to unbind from products
                                default: 2161,2169,2127
    ROUTE_CLEAN_DELETE_ROUTES   comma ids of unreferenced draft routes to
                                unlink, default: 2168

Run through the Odoo shell, dry run first:

    python odoo-bin shell -c odoo.conf -d <db> --no-http \\
        < myaddons/tools/cleanup_mes_route_product_pollution.py

    ROUTE_CLEAN_APPLY=1 ... < myaddons/tools/cleanup_mes_route_product_pollution.py
"""

import os

from odoo import fields

APPLY = os.environ.get("ROUTE_CLEAN_APPLY", "") == "1"


def _ids(variable, default):
    raw = os.environ.get(variable, default)
    result = []
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit():
            result.append(int(part))
    return result


UNBIND_ROUTE_IDS = _ids("ROUTE_CLEAN_UNBIND_ROUTES", "2161,2169,2127")
DELETE_ROUTE_IDS = _ids("ROUTE_CLEAN_DELETE_ROUTES", "2168")


def run(env):
    Route = env["mes.route"].with_context(active_test=False, mes_skip_route_lock=True)
    Production = env["mrp.production"].sudo().with_context(active_test=False)
    Unit = env["mes.unit"].sudo().with_context(active_test=False)
    Report = env["mes.work.report"].sudo().with_context(active_test=False)

    print("unbind routes: %s" % (UNBIND_ROUTE_IDS or "none"))
    for route in Route.browse(UNBIND_ROUTE_IDS).exists():
        product_ids = route.product_ids.ids
        print("  %s [%s] state=%s override=%s products=%s" % (
            route.id, route.display_name, route.state, route.is_mo_override,
            len(product_ids)))
        if not APPLY or not product_ids:
            continue
        route.write({
            "product_ids": [fields.Command.unlink(pid) for pid in product_ids],
        })
        print("    unbound %s product(s)" % len(product_ids))

    print("delete draft routes: %s" % (DELETE_ROUTE_IDS or "none"))
    for route in Route.browse(DELETE_ROUTE_IDS).exists():
        problems = []
        if route.state != "draft":
            problems.append("state=%s" % route.state)
        if route._get_referenced_route_ids():
            problems.append("referenced by MO/unit")
        if route.node_ids:
            reports = Report.search_count([("node_id", "in", route.node_ids.ids)])
            if reports:
                problems.append("work reports=%s" % reports)
        if route.product_ids:
            print("  %s [%s] is draft but still bound to %s product(s)" % (
                route.id, route.display_name, len(route.product_ids)))
        if problems:
            print("  %s [%s] kept: %s" % (
                route.id, route.display_name, ", ".join(problems)))
            continue
        print("  %s [%s] deletable" % (route.id, route.display_name))
        if APPLY:
            route.unlink()
            print("    deleted")

    if not APPLY:
        print("dry run: nothing written (ROUTE_CLEAN_APPLY=1 writes)")
    else:
        env.cr.commit()


run(env)  # noqa: F821 - provided by the Odoo shell
