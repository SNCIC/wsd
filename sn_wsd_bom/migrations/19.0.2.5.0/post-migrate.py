"""Fill the stored output material code of existing by-products."""


def migrate(cr, version):
    if not version:
        return
    cr.execute("""
        UPDATE mrp_bom_byproduct b
           SET product_code = p.default_code
          FROM product_product pp
          JOIN product_template p ON p.id = pp.product_tmpl_id
         WHERE b.product_id = pp.id
           AND b.product_code IS NULL
    """)
