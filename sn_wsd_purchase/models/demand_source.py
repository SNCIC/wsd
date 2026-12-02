from odoo.fields import Command


# Keys the replenishment report puts on the procurement values of a shortage.
SOURCE_KEYS = (
    'sn_source_sale_ids',
    'sn_source_mo_ids',
    'sn_source_required_date',
    'sn_source_contracts',
    'sn_source_customers',
    'sn_source_supply_numbers',
    'sn_source_asset_numbers',
)


def demand_source_create_values(values):
    """Snapshot values of a procurement, for the creation of a purchasing line.

    The procurement of a replenishment rule is a make to stock procurement: it
    carries no downstream move, so the purchasing document cannot rebuild the
    sale orders behind the shortage once the move is gone. The report snapshots
    the documents on the procurement values and they are copied here.
    """
    return {
        'sn_sale_order_ids': [Command.set(values.get('sn_source_sale_ids') or [])],
        'sn_mo_ids': [Command.set(values.get('sn_source_mo_ids') or [])],
        'sn_source_contracts': values.get('sn_source_contracts') or False,
        'sn_source_customers': values.get('sn_source_customers') or False,
        'sn_source_supply_numbers': values.get('sn_source_supply_numbers') or False,
        'sn_source_asset_numbers': values.get('sn_source_asset_numbers') or False,
        'sn_required_date': values.get('sn_source_required_date') or False,
    }


def demand_source_link_values(values):
    """Snapshot values for an existing purchasing line: sources are added."""
    return {
        'sn_sale_order_ids': [
            Command.link(sale_id) for sale_id in (values.get('sn_source_sale_ids') or [])],
        'sn_mo_ids': [
            Command.link(mo_id) for mo_id in (values.get('sn_source_mo_ids') or [])],
        'sn_required_date': values.get('sn_source_required_date') or False,
    }


def demand_source_merged_values(existing, values):
    """Merge the snapshot of a procurement into the values of a line.

    A purchase order line merges the procurements of the same product and the
    same rule, so the line can serve several sale orders: the text snapshots
    are rebuilt from both sides and the earliest required date wins.
    """
    merged = demand_source_link_values(values)
    for field_name, value in (
        ('sn_source_contracts', values.get('sn_source_contracts')),
        ('sn_source_customers', values.get('sn_source_customers')),
        ('sn_source_supply_numbers', values.get('sn_source_supply_numbers')),
        ('sn_source_asset_numbers', values.get('sn_source_asset_numbers')),
    ):
        items = []
        for text in ((existing or {}).get(field_name), value):
            for item in (text or '').split(', '):
                if item and item not in items:
                    items.append(item)
        merged[field_name] = ', '.join(items) or False
    dates = [date for date in (
        (existing or {}).get('sn_required_date'),
        values.get('sn_source_required_date'),
    ) if date]
    merged['sn_required_date'] = min(dates) if dates else False
    return merged
