from odoo import _, models
from odoo.exceptions import UserError


class StockQuant(models.Model):
    _inherit = 'stock.quant'

    def action_picklight_light_on(self):
        if not self:
            raise UserError(_('Select at least one inventory record.'))

        picklight_locations = self.env['sn.wsd.picklight.location'].search([
            ('company_id', 'in', self.company_id.ids),
            ('stock_location_id', 'in', self.location_id.ids),
            ('active', '=', True),
            ('shelf_id.active', '=', True),
        ])
        location_map = {
            (location.company_id.id, location.stock_location_id.id): location
            for location in picklight_locations
        }
        mapped_quants = self.filtered(
            lambda quant: (quant.company_id.id, quant.location_id.id) in location_map
        )
        if not mapped_quants:
            raise UserError(_(
                'No picklight location is mapped to the selected inventory records.'
            ))

        grouped_locations = {}
        for quant in mapped_quants:
            location = location_map[(quant.company_id.id, quant.location_id.id)]
            grouped_locations.setdefault(location.shelf_id.config_id, {})
            grouped_locations[location.shelf_id.config_id].setdefault(location, self.browse())
            grouped_locations[location.shelf_id.config_id][location] |= quant

        for config, location_quants in grouped_locations.items():
            details = []
            for location, quants in location_quants.items():
                product = quants.product_id[:1]
                lot = quants.lot_id[:1]
                quantity = int(sum(quants.mapped('quantity')))
                details.append({
                    'LocationId': location.code,
                    'LightColor': location.light_color or 64,
                    'Twinkle': int(location.twinkle),
                    'IsLocked': int(location.is_locked),
                    'IsMustCollect': int(location.is_must_collect),
                    'Quantity': quantity,
                    'SubText': product.default_code or '',
                    'BatchCode': lot.name or '',
                    'Name': product.display_name or '',
                    'R1': location.stock_location_id.display_name or '',
                    'R2': '',
                    'R3': product.display_name or '',
                    'SubTitle': '',
                    'Title': 'Inventory',
                    'Unit': product.uom_id.name[:1] if product.uom_id else '',
                    'RelateToTower': True,
                })
            command = self.env['sn.wsd.picklight.command'].create({
                'company_id': config.company_id.id,
                'config_id': config.id,
                'command_type': 'post_info',
                'endpoint': config.endpoint_url('/api/Light/PostInfo/'),
                'request_payload': {'TwinkleTime': 0, 'Details': details},
            })
            command.send()

        location_count = sum(len(entries) for entries in grouped_locations.values())
        skipped_count = len(self) - len(mapped_quants)
        message = _('Lights turned on for %(count)s location(s).', count=location_count)
        if skipped_count:
            message = '%s %s' % (message, _(
                '%(count)s selected inventory record(s) are not linked to a picklight '
                'location and were skipped.',
                count=skipped_count,
            ))
        return self._picklight_notification(message, warning=bool(skipped_count))

    def action_picklight_light_off(self):
        if not self:
            raise UserError(_('Select at least one inventory record.'))

        company_ids = self.company_id.ids or [self.env.company.id]
        configs = self.env['sn.wsd.picklight.config'].search([
            ('company_id', 'in', company_ids),
            ('active', '=', True),
        ])
        if not configs:
            raise UserError(_('No active picklight service configuration exists for this company.'))
        shelves = self.env['sn.wsd.picklight.shelf'].search([
            ('config_id', 'in', configs.ids),
            ('active', '=', True),
        ])
        if not shelves:
            raise UserError(_('No shelf is linked to this service configuration.'))
        for shelf in shelves:
            shelf.config_id.light_shelf([shelf.code], 0)
        return self._picklight_notification(_(
            'All lights turned off for %(count)s shelf(s).', count=len(shelves),
        ))

    def _picklight_notification(self, message, warning=False):
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Picklight'),
                'message': message,
                'type': 'warning' if warning else 'success',
                'sticky': False,
            },
        }
