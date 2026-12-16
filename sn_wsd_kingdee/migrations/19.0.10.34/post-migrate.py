import json


def migrate(cr, version):
    """Let the sales order mapping skip the minimum price interaction too.

    The account answers a Save below its price list minimum with an interaction
    prompt instead of saving the order. The mapping row is noupdate data, so the
    XML default alone does not reach a database that already has it: add the
    flag to every sale order row.
    """
    if not version:
        return
    cr.execute("""
        SELECT id, save_options
          FROM sn_wsd_kingdee_bill_map
         WHERE kind = 'sale_order'
    """)
    for map_id, save_options in cr.fetchall():
        if isinstance(save_options, str):
            try:
                options = json.loads(save_options)
            except ValueError:
                options = {}
        elif isinstance(save_options, dict):
            options = save_options
        else:
            options = {}
        options = dict(options or {})
        flags = [
            flag.strip()
            for flag in str(options.get("InterationFlags") or "").split(";")
            if flag.strip()
        ]
        if "SAL_DOWNPRICECHECK" not in flags:
            flags.append("SAL_DOWNPRICECHECK")
        options["InterationFlags"] = ";".join(flags)
        options["IgnoreInterationFlag"] = "true"
        cr.execute("""
            UPDATE sn_wsd_kingdee_bill_map
               SET save_options = %s::jsonb
             WHERE id = %s
        """, [json.dumps(options), map_id])
