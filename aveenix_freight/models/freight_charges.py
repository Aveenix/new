from odoo import api, fields, models


class FreightChargesMixin(models.AbstractModel):
    """GST on the freight charges of a quote or shipment: the "Freight
    Charges" product's tax (15% GST) within the company's country, and
    zero-rated (0%) when the route crosses a border, through the company's
    fiscal position for international freight. Quotes show it before the
    customer accepts, and the shipment's invoice charges exactly that."""

    _name = 'freight.charges.mixin'
    _description = 'Freight Charges and GST'
    # The untaxed charges: quoted_amount on quotes, amount on shipments.
    _freight_amount_field = None

    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company,
    )
    currency_id = fields.Many2one(
        'res.currency', string='Currency', required=True,
        default=lambda self: self.env.company.currency_id,
    )
    is_international = fields.Boolean(
        string='International (0% GST)', compute='_compute_is_international', store=True, readonly=False,
        help='Zero-rated: no GST is charged. Set when a port is outside the company\'s country; '
             'tick or untick to change it.',
    )
    amount_tax = fields.Monetary(string='GST', compute='_compute_freight_amounts', compute_sudo=True)
    amount_total = fields.Monetary(string='Total', compute='_compute_freight_amounts', compute_sudo=True)

    @api.depends('origin_port_id.country_id', 'destination_port_id.country_id',
                 'company_id.account_fiscal_country_id')
    def _compute_is_international(self):
        for record in self:
            countries = (record.origin_port_id | record.destination_port_id).country_id
            record.is_international = bool(countries - record.company_id.account_fiscal_country_id)

    @api.depends(lambda self: [f for f in (self._freight_amount_field, 'is_international', 'currency_id', 'company_id') if f])
    def _compute_freight_amounts(self):
        for record in self:
            untaxed = record[record._freight_amount_field]
            taxes = record._freight_taxes()
            total = taxes.compute_all(untaxed, record.currency_id)['total_included'] if taxes else untaxed
            record.amount_total = total
            record.amount_tax = total - untaxed

    def _freight_fiscal_position(self):
        """The international freight fiscal position, or none at home."""
        self.ensure_one()
        if not self.is_international:
            return self.env['account.fiscal.position']
        return self.company_id._freight_export_fiscal_position()

    def _freight_taxes(self, product=None):
        """The taxes on a charge (the "Freight Charges" product unless
        another is given), as the invoice line will carry them.
        International without a fiscal position to zero-rate it: none, and
        the shipment refuses to invoice until one is set."""
        self.ensure_one()
        fiscal_position = self._freight_fiscal_position()
        if self.is_international and not fiscal_position:
            return self.env['account.tax']
        product = product or self.env.ref('aveenix_freight.product_freight_charges')
        taxes = product.sudo().taxes_id._filter_taxes_by_company(self.company_id)
        return fiscal_position.map_tax(taxes)
