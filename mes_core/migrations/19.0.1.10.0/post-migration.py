# Part of Odoo. See LICENSE file for full copyright and licensing details.


def migrate(cr, version):
    """Backfill the drawing-number record table from the live bindings.

    Routes already bound to products when the append-only record table was
    introduced get one record per binding, snapshotted from the product as it
    stands today (the bind time itself is lost history: the relation table
    keeps no timestamps, so the route's last write time is the best estimate).
    """
    cr.execute("""
        INSERT INTO mes_route_product_record
            (route_id, product_id, product_code, product_name,
             material_specification, bound_on, company_id,
             create_uid, create_date, write_uid, write_date)
        SELECT rel.route_id,
               rel.product_id,
               COALESCE(pp.default_code, ''),
               COALESCE(CASE WHEN jsonb_typeof(pt.name) = 'object'
                             THEN pt.name->>'en_US'
                             ELSE pt.name #>> '{}' END, ''),
               COALESCE(pp.material_specification, ''),
               COALESCE(r.write_date, now() AT TIME ZONE 'utc'),
               r.company_id,
               1, now() AT TIME ZONE 'utc', 1, now() AT TIME ZONE 'utc'
        FROM mes_route_product_rel rel
        JOIN mes_route r ON r.id = rel.route_id
        JOIN product_product pp ON pp.id = rel.product_id
        JOIN product_template pt ON pt.id = pp.product_tmpl_id
        WHERE NOT EXISTS (
            SELECT 1 FROM mes_route_product_record rec
            WHERE rec.route_id = rel.route_id
              AND rec.product_id = rel.product_id)
    """)
