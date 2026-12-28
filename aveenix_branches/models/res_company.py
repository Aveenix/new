from odoo import api, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        if companies.filtered('parent_id'):
            # Customers reach a new branch of their company (res.users _get_company_ids).
            self.env.registry.clear_cache()
        return companies
