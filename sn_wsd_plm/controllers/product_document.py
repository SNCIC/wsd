# Part of Odoo. See LICENSE file for full copyright and licensing details.
from odoo.http import request, route

from odoo.addons.product.controllers.product_document import ProductDocumentController


class ProductDocumentControllerECO(ProductDocumentController):
    def is_model_valid(self, res_model):
        return super().is_model_valid(res_model) or res_model == 'mrp.eco'

    # 20.0 removed the get_additional_create_params() hook: documents uploaded
    # from the ECO BoM tab get attached_on_mrp='bom' through the field default.
    @route()
    def upload_document(self, ufile, res_model, res_id, **kwargs):
        if kwargs.get('eco_bom'):
            request.update_context(eco_bom=True)
        return super().upload_document(ufile, res_model, res_id, **kwargs)
