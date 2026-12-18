def migrate(cr, version):
    """Copy the validation user recorded by the IQC module to the print field.

    The dot-matrix purchase receipt prints the validator of the transfer and
    the validator of its storage step. Transfers validated before the print
    field existed already carry that user on the IQC field.
    """
    if not version:
        return
    cr.execute("""
        SELECT 1
          FROM information_schema.columns
         WHERE table_name = 'stock_picking'
           AND column_name = 'sn_iqc_validated_by_id'
         LIMIT 1
    """)
    if not cr.fetchone():
        return
    cr.execute("""
        UPDATE stock_picking
           SET sn_prn_validated_by_id = sn_iqc_validated_by_id
         WHERE sn_prn_validated_by_id IS NULL
           AND sn_iqc_validated_by_id IS NOT NULL
    """)
