from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    freight_export_fiscal_position_id = fields.Many2one(
        'account.fiscal.position', string='International Freight Fiscal Position', check_company=True,
        help='Zero-rates freight whose route crosses a border (0% GST). Empty: the New Zealand '
             'chart of accounts\' "OS Partner" position, which maps 15% GST to 0% export.',
    )

    # Online container bookings are booked at once (offered to the vendors),
    # except for the customers marked Check Bookings and the jobs no rate
    # prices: those wait for the team to accept or reject them.
    freight_auto_accept_bookings = fields.Boolean(
        string='Auto-accept Online Bookings', default=True,
        help="A container job a customer books from My Account is booked at once, unless the customer is "
             "marked Check Bookings or no rate prices the job (e.g. a site in a zone not serviced).",
    )

    def _freight_export_fiscal_position(self):
        self.ensure_one()
        return (
            self.freight_export_fiscal_position_id
            or self.env['account.chart.template'].with_company(self).ref(
                'fiscal_position_os_partner', raise_if_not_found=False)
            or self.env['account.fiscal.position']
        )

    def _freight_self_billing_journal(self):
        """The purchase journal of the vendors' monthly bills, which we make
        for them (self-billing, buyer-created tax invoices): the company's
        first self-billing purchase journal, made the first time."""
        self.ensure_one()
        Journal = self.env['account.journal'].sudo()
        journal = Journal.search([
            ('type', '=', 'purchase'), ('is_self_billing', '=', True), ('company_id', '=', self.id),
        ], limit=1)
        return journal or Journal.create({
            'name': self.env._('Vendor Self Billing'), 'code': 'VSB', 'type': 'purchase',
            'is_self_billing': True, 'company_id': self.id,
        })
