def migrate(cr, version):
    """Enable the replenishment policy on the companies that already exist."""
    if not version:
        return
    cr.execute(
        """
        UPDATE res_company
           SET sn_replenishment_purchase_request = TRUE
         WHERE sn_replenishment_purchase_request IS NOT TRUE
        """
    )
