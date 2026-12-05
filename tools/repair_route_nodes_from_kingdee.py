"""Fill the process nodes of the routes the lean MES migration left empty.

The Kingdee route sync of the **legacy** MES wrote the operation sequence of an
imported route into the route flow graph (``route_flow_json``) only: it never
created a ``sn.wsd.process.route.operation`` row. The lean MES migration rebuilt
``mes.route`` from those operation rows, so every route that came from the
account ended up with no ``mes.route.node`` at all (1608 of them on ZONE0),
while the account still holds the operations of each route.

This script reads the operation lines of every mirrored route that has no node
from the Kingdee account of **its own company** and rebuilds the nodes, the pass
edges and the piece unit prices, the same way the console import does.

Read only on Kingdee: it calls ``BillQuery`` and never saves, audits, disables
or deletes a bill. Nothing is pushed back either: the routes are written with
the ``sn_kingdee_syncing`` context, so they stay out of the push queue.

Every account keeps its own route numbers (``RT203675`` is a 表盖 route of 南锦
and a PCBA route of 中南), so a route is always read from the account bound to
``route.company_id``, never from the account of the user running the script.

Environment:
    ROUTE_NODES_APPLY           "1" writes; anything else is a dry run
    ROUTE_NODES_COMPANY         comma separated company ids, default: every
                                company bound to an account
    ROUTE_NODES_CHUNK           route numbers per account query, default 40
    ROUTE_NODES_ACTIVATE        "1" also activates the routes the account has
                                audited (FDocumentStatus C, not disabled) and
                                that are still in draft: the migration left them
                                draft because a route without nodes cannot be
                                activated. Routes the account keeps in another
                                state stay draft.
    ROUTE_NODES_INCLUDE_DISABLED "1" also fills the routes disabled in the account

Run it with the Odoo shell, dry run first:

    /opt/odoo/venv/bin/python /opt/odoo/odoo19/odoo-bin shell \\
        -c /etc/odoo/odoo-erp.conf -d <db> --no-http \\
        < myaddons/tools/repair_route_nodes_from_kingdee.py

    ROUTE_NODES_APPLY=1 ... < myaddons/tools/repair_route_nodes_from_kingdee.py
"""

import os

from odoo import _, fields

CLIENT_MODEL = "sn.wsd.kingdee.client"
ROUTE_FORM_ID = "ENG_Route"

APPLY = os.environ.get("ROUTE_NODES_APPLY", "") == "1"
ACTIVATE = os.environ.get("ROUTE_NODES_ACTIVATE", "") == "1"
INCLUDE_DISABLED = os.environ.get("ROUTE_NODES_INCLUDE_DISABLED", "") == "1"

try:
    CHUNK = max(1, int(os.environ.get("ROUTE_NODES_CHUNK", "40") or 40))
except ValueError:
    CHUNK = 40

HEADER_FIELDS = "FNumber,FName,FMATERIALID.FNumber,FDocumentStatus,FForbidStatus"
ENTRY_FIELDS = (
    "FNumber,FSeqType,FSeqNumber,FOperNumber,FProcessId.FNumber,"
    "FProcessId.FName,FOperDescription,F_GYGX_Price"
)

FORBIDDEN_STATUS = "B"
AUDITED_STATUS = "C"


def chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def kingdee_filter(codes):
    escaped = ", ".join("'%s'" % (code or "").replace("'", "''") for code in codes)
    return "FNumber in (%s)" % escaped


def read_account_routes(client, codes):
    """Headers and operation lines of the account routes of ``codes``."""
    filter_string = kingdee_filter(codes)
    headers = {}
    for row in client.iter_bill_query(
            ROUTE_FORM_ID, HEADER_FIELDS, filter_string=filter_string,
            page_size=max(len(codes) + 1, 50)):
        number = (row.get("FNumber") or "").strip()
        if number:
            headers[number] = row
    entries = {}
    for row in client.iter_bill_query(
            ROUTE_FORM_ID, ENTRY_FIELDS, filter_string=filter_string,
            page_size=1000):
        number = (row.get("FNumber") or "").strip()
        if number:
            entries.setdefault(number, []).append(row)
    return headers, entries


def read_account_headers(client, codes):
    """Header rows of the account routes of ``codes``."""
    filter_string = kingdee_filter(codes)
    headers = {}
    for row in client.iter_bill_query(
            ROUTE_FORM_ID, HEADER_FIELDS, filter_string=filter_string,
            page_size=max(len(codes) + 1, 50)):
        number = (row.get("FNumber") or "").strip()
        if number:
            headers[number] = row
    return headers


def run(env):
    print("route nodes from Kingdee: %s" % ("APPLY" if APPLY else "DRY RUN"))
    company_ids = [cid for cid in
                   (os.environ.get("ROUTE_NODES_COMPANY", "") or "").split(",")
                   if cid.strip()]
    if company_ids:
        companies = env["res.company"].browse([int(cid) for cid in company_ids])
    else:
        companies = env["res.company"].search([("active", "=", True)])

    totals = {"routes": 0, "filled": 0, "nodes": 0, "missing": 0,
              "skipped": 0, "failed": 0, "operations": 0,
              "activated": 0, "activate_failed": 0}
    mismatches = []

    for company in companies:
        Route = env["mes.route"].with_company(company)
        client = Route.env[CLIENT_MODEL]
        try:
            if not client.is_enabled():
                print("- %s: no Kingdee account, skipped" % company.name)
                continue
        except Exception as error:  # noqa: BLE001 - one company must not stop the others
            print("- %s: account unavailable: %s" % (company.name, error))
            continue

        routes = Route.search([
            ("company_id", "=", company.id),
            ("is_mo_override", "=", False),
            ("node_ids", "=", False),
            ("state", "!=", "obsolete"),
            ("code", "!=", False),
        ], order="code, id")
        with_nodes = Route.search([
            ("company_id", "=", company.id),
            ("is_mo_override", "=", False),
            ("node_ids", "!=", False),
            ("state", "!=", "obsolete"),
            ("code", "!=", False),
        ], order="code, id")
        print("-- %s: %s route(s) without node, %s with nodes"
              % (company.name, len(routes), len(with_nodes)))

        handled = 0
        for chunk in chunks(routes, CHUNK):
            codes = [route.code.strip() for route in chunk if route.code]
            if not codes:
                continue
            headers, entries = read_account_routes(client, codes)
            for route in chunk:
                code = (route.code or "").strip()
                header = headers.get(code)
                totals["routes"] += 1
                if not header:
                    totals["missing"] += 1
                    continue
                if (header.get("FForbidStatus") or "") == FORBIDDEN_STATUS and not INCLUDE_DISABLED:
                    totals["skipped"] += 1
                    continue
                lines = Route._kingdee_route_lines(entries.get(code, []))
                if not lines:
                    totals["skipped"] += 1
                    continue
                account_name = (header.get("FName") or "").strip() or code
                summary = {"operations": 0}
                operations = Route._kingdee_route_operations(
                    lines, summary, dry_run=not APPLY)
                if not operations:
                    # A preview reports a route whose operations would have to be
                    # created first; the write run creates them.
                    totals["skipped"] += 1
                    continue
                if not APPLY:
                    totals["filled"] += 1
                    totals["nodes"] += len(lines)
                    totals["operations"] += summary["operations"]
                    continue
                sync_values = {
                    "kingdee_name": account_name,
                    "kingdee_sync_state": Route._kingdee_sync_state(header),
                    "kingdee_last_sync_at": fields.Datetime.now(),
                    "kingdee_sync_message": _("Imported from Kingdee."),
                }
                try:
                    with env.cr.savepoint():
                        # The repair writes the operations only: the name the route
                        # already carries here is kept.
                        Route._kingdee_route_rebuild(
                            route, lines, operations, sync_values,
                            route.name or account_name)
                        # What was written is what the account holds, so the route
                        # must not enter the push queue: nothing is sent back.
                        route.with_context(sn_kingdee_syncing=True).write({
                            "kingdee_dirty": False})
                except Exception as error:  # noqa: BLE001 - one route must not stop the rest
                    totals["failed"] += 1
                    print("   %s: %s" % (code, error))
                    continue
                totals["filled"] += 1
                totals["nodes"] += len(lines)
                totals["operations"] += summary["operations"]
                handled += 1
            if APPLY:
                env.cr.commit()
            print("   %s: %s/%s route(s) handled" % (company.name, handled, len(routes)))

        # The routes with nodes: restore the audited ones and report the node
        # count that disagrees with the account. A route the repair has just
        # filled is part of this search.
        node_routes = Route.search([
            ("company_id", "=", company.id),
            ("is_mo_override", "=", False),
            ("node_ids", "!=", False),
            ("state", "!=", "obsolete"),
            ("code", "!=", False),
        ], order="code, id")
        activated = 0
        for chunk in chunks(node_routes, CHUNK):
            codes = [route.code.strip() for route in chunk if route.code]
            if not codes:
                continue
            headers, entries = read_account_routes(client, codes)
            for route in chunk:
                code = (route.code or "").strip()
                header = headers.get(code)
                if not header:
                    continue
                lines = Route._kingdee_route_lines(entries.get(code, []))
                if lines and len(route.node_ids) != len(lines):
                    mismatches.append((company.name, code,
                                       len(route.node_ids), len(lines)))
                if not (APPLY and ACTIVATE) or route.state == "active":
                    continue
                if (header.get("FForbidStatus") or "") == FORBIDDEN_STATUS:
                    continue
                if (header.get("FDocumentStatus") or "") != AUDITED_STATUS:
                    continue
                try:
                    with env.cr.savepoint():
                        route.action_activate()
                        route.with_context(sn_kingdee_syncing=True).write({
                            "kingdee_dirty": False})
                except Exception as error:  # noqa: BLE001 - one route must not stop the rest
                    totals["activate_failed"] += 1
                    print("   activate %s: %s" % (code, error))
                    continue
                totals["activated"] += 1
                activated += 1
            if APPLY and ACTIVATE:
                env.cr.commit()
        if ACTIVATE:
            print("   %s: %s route(s) activated" % (company.name, activated))

    print()
    print("routes read: %(routes)s, filled: %(filled)s, nodes: %(nodes)s, "
          "missing in account: %(missing)s, skipped: %(skipped)s, "
          "failed: %(failed)s, operations created: %(operations)s, "
          "activated: %(activated)s, activation failed: %(activate_failed)s"
          % totals)
    if mismatches:
        print("routes whose node count differs from the account (untouched): %s"
              % len(mismatches))
        for company_name, code, odoo_count, account_count in mismatches[:20]:
            print("  %s %s: %s node(s) here, %s line(s) in the account"
                  % (company_name, code, odoo_count, account_count))
        if len(mismatches) > 20:
            print("  ... and %s more" % (len(mismatches) - 20))
    if not APPLY:
        print("dry run: nothing written (ROUTE_NODES_APPLY=1 writes)")


run(env)  # noqa: F821 - provided by the Odoo shell
