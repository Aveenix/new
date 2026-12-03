from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    freight_export_fiscal_position_id = fields.Many2one(
        related='company_id.freight_export_fiscal_position_id', readonly=False,
    )
