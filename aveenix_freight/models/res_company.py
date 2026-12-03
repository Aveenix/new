from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    freight_export_fiscal_position_id = fields.Many2one(
        'account.fiscal.position', string='International Freight Fiscal Position', check_company=True,
        help='Zero-rates freight whose route crosses a border (0% GST). Empty: the New Zealand '
             'chart of accounts\' "OS Partner" position, which maps 15% GST to 0% export.',
    )

    def _freight_export_fiscal_position(self):
        self.ensure_one()
        return (
            self.freight_export_fiscal_position_id
            or self.env['account.chart.template'].with_company(self).ref(
                'fiscal_position_os_partner', raise_if_not_found=False)
            or self.env['account.fiscal.position']
        )
