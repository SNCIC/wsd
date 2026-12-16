def migrate(cr, version):
    """Approve the vendor prices that were already synchronized.

    Prices that came from the account or were prepared in a price list before the
    approval step existed stay as they are; the official vendor prices without a
    price list wait for a Purchase Manager to approve them, which files them under
    their supplier's list and pushes it.
    """
    if not version:
        return
    cr.execute("""
        UPDATE product_supplierinfo
           SET sn_approved = TRUE
         WHERE sn_price_list_id IS NOT NULL
    """)
    cr.execute("""
        UPDATE product_supplierinfo
           SET sn_approved = FALSE
         WHERE sn_approved IS NULL
    """)
