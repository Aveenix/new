from odoo import api, fields, models

from .freight_rate_card import RATED_CHARGE_TYPES


class FreightShipmentCharge(models.Model):
    """One charge of a container job: the cartage, a surcharge, a depot's
    or port's booking fee, or an extra. The job prices the ones that follow
    from it (is_auto, see freight.shipment _update_charges); the agent adds
    extras and the fees charged by hand. Each has the vendor's price (its
    cost) and the customer's, the vendor's plus the markup. FAF and
    congestion are not job charges: the monthly invoice adds them on the
    charges they apply to."""

    _name = 'freight.shipment.charge'
    _description = 'Container Job Charge'
    _order = 'shipment_id, sequence, id'

    shipment_id = fields.Many2one(
        'freight.shipment', string='Job', required=True, ondelete='cascade', index=True,
    )
    sequence = fields.Integer(default=10)
    product_id = fields.Many2one(
        'product.product', string='Charge', required=True,
        domain=[('freight_charge_type', 'in', RATED_CHARGE_TYPES)],
    )
    charge_type = fields.Selection(related='product_id.freight_charge_type')
    name = fields.Char(
        string='Description', required=True,
        compute='_compute_charge', store=True, readonly=False, precompute=True,
    )
    quantity = fields.Float(
        string='Quantity', digits=(16, 3),
        compute='_compute_charge', store=True, readonly=False, precompute=True,
    )
    cost_unit = fields.Monetary(
        string='Vendor Price', compute='_compute_charge', store=True, readonly=False, precompute=True,
        help="The vendor's price (the master rate card's when it has none): what the charge costs.",
    )
    price_unit = fields.Monetary(
        string='Unit Price', compute='_compute_charge', store=True, readonly=False, precompute=True,
        help="The customer's price: the vendor's plus the markup.",
    )
    currency_id = fields.Many2one(related='shipment_id.currency_id')
    price_subtotal = fields.Monetary(string='Amount', compute='_compute_price_subtotal', store=True)
    cost_subtotal = fields.Monetary(string='Vendor Cost', compute='_compute_price_subtotal', store=True)
    price_tax = fields.Monetary(string='GST', compute='_compute_price_tax', compute_sudo=True)
    faf = fields.Boolean(related='product_id.freight_faf')
    congestion = fields.Boolean(related='product_id.freight_congestion')
    is_auto = fields.Boolean(
        string='Priced by the Job', readonly=True,
        help='Follows from the job: updated when the job or its rate changes.',
    )
    auto_key = fields.Char(readonly=True)
    price_is_manual = fields.Boolean(
        string='Price Set by Hand', readonly=True,
        help='Its customer price was changed by hand, so updating the charges keeps it. '
             'Delete the charge and update the charges to price it again.',
    )
    added_by_vendor = fields.Boolean(
        string='Added by the Vendor', readonly=True,
        help='An extra the vendor added from My Account (futile trip, waiting time...), which it may remove.',
    )
    cost_is_manual = fields.Boolean(
        string='Vendor Price Set by Hand', readonly=True,
        help='Its vendor price was changed by hand, so updating the charges keeps it; the customer price '
             'follows it, plus the markup.',
    )

    @api.depends('product_id')
    def _compute_charge(self):
        """An agent's charge at the job's rates for its container size (see
        freight.shipment _charge_values)."""
        for charge in self.filtered('product_id'):
            charge.update(charge.shipment_id._charge_values(charge.product_id))

    @api.depends('quantity', 'price_unit', 'cost_unit', 'currency_id')
    def _compute_price_subtotal(self):
        for charge in self:
            charge.price_subtotal = charge.currency_id.round(charge.quantity * charge.price_unit)
            charge.cost_subtotal = charge.currency_id.round(charge.quantity * charge.cost_unit)

    @api.onchange('cost_unit')
    def _onchange_cost_unit(self):
        # The customer price follows the vendor's, as write() makes it.
        if not self.price_is_manual and self.shipment_id:
            self.price_unit = self.shipment_id._retail(self.cost_unit)

    @api.depends('price_subtotal', 'product_id', 'shipment_id.is_international', 'shipment_id.company_id')
    def _compute_price_tax(self):
        """GST as the invoice line will charge it: the product's taxes,
        through the job's fiscal position (see freight.charges.mixin)."""
        for charge in self:
            taxes = charge.shipment_id._freight_taxes(charge.product_id) if charge.product_id else False
            if taxes:
                total = taxes.compute_all(charge.price_subtotal, charge.currency_id)['total_included']
                charge.price_tax = total - charge.price_subtotal
            else:
                charge.price_tax = 0.0

    def write(self, vals):
        """A vendor price changed by hand is kept, the customer price
        following it (plus the markup); a customer price changed by hand,
        to another than that, is kept as it is."""
        if self.env.context.get('freight_pricing') or not {'cost_unit', 'price_unit'} & vals.keys():
            return super().write(vals)
        for charge in self:
            charge_vals = dict(vals)
            cost = vals.get('cost_unit', charge.cost_unit)
            retail = charge.shipment_id._retail(cost)
            if 'cost_unit' in vals:
                charge_vals['cost_is_manual'] = True
            if 'price_unit' in vals:
                charge_vals['price_is_manual'] = bool(charge.currency_id.compare_amounts(vals['price_unit'], retail))
            elif not charge.price_is_manual:
                charge_vals['price_unit'] = retail
            super(FreightShipmentCharge, charge).write(charge_vals)
        return True
