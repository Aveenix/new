from odoo import api, fields, models

# What a job can be charged. FAF and congestion are not: the monthly invoice
# adds them on its truck movements.
JOB_CHARGE_TYPES = ('cartage', 'surcharge', 'single_leg', 'booking_fee', 'extra')


class FreightShipmentCharge(models.Model):
    """One charge of a container job: the cartage, a surcharge, the single
    leg charge, a depot's or port's booking fee, or an extra. The job prices
    the ones that follow from it (is_auto, see freight.shipment
    _update_charges); the agent adds extras, priced from the customer's rate
    card where it has them."""

    _name = 'freight.shipment.charge'
    _description = 'Container Job Charge'
    _order = 'shipment_id, sequence, id'

    shipment_id = fields.Many2one(
        'freight.shipment', string='Job', required=True, ondelete='cascade', index=True,
    )
    sequence = fields.Integer(default=10)
    product_id = fields.Many2one(
        'product.product', string='Charge', required=True,
        domain=[('freight_charge_type', 'in', JOB_CHARGE_TYPES)],
    )
    charge_type = fields.Selection(related='product_id.freight_charge_type')
    port_fee_id = fields.Many2one('freight.port.fee', string='Booking Fee')
    name = fields.Char(
        string='Description', required=True,
        compute='_compute_charge', store=True, readonly=False, precompute=True,
    )
    quantity = fields.Float(
        string='Quantity', digits=(16, 3),
        compute='_compute_charge', store=True, readonly=False, precompute=True,
    )
    price_unit = fields.Monetary(
        string='Unit Price', compute='_compute_charge', store=True, readonly=False, precompute=True,
    )
    currency_id = fields.Many2one(related='shipment_id.currency_id')
    price_subtotal = fields.Monetary(string='Amount', compute='_compute_price_subtotal', store=True)
    price_tax = fields.Monetary(string='GST', compute='_compute_price_tax', compute_sudo=True)
    truck_movement = fields.Boolean(
        related='product_id.freight_truck_movement', string='FAF & Congestion',
    )
    is_auto = fields.Boolean(
        string='Priced by the Job', readonly=True,
        help='Follows from the job: updated when the job or its rate changes.',
    )
    auto_key = fields.Char(readonly=True)
    price_is_manual = fields.Boolean(
        string='Price Set by Hand', readonly=True,
        help='Its price was changed by hand, so updating the charges keeps it. '
             'Delete the charge and update the charges to price it again.',
    )

    @api.depends('product_id', 'port_fee_id')
    def _compute_charge(self):
        """An agent's charge: a booking fee at its amount, anything else at
        the rate card's price for this job, else the product's."""
        for charge in self:
            if charge.port_fee_id:
                charge.update({
                    'name': charge.port_fee_id.name, 'quantity': 1.0, 'price_unit': charge.port_fee_id.amount,
                })
            elif charge.product_id:
                quantity, price = charge.shipment_id._charge_price(charge.product_id)
                charge.update({'name': charge.product_id.name, 'quantity': quantity, 'price_unit': price})

    @api.depends('quantity', 'price_unit', 'currency_id')
    def _compute_price_subtotal(self):
        for charge in self:
            charge.price_subtotal = charge.currency_id.round(charge.quantity * charge.price_unit)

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
        if 'price_unit' in vals and not self.env.context.get('freight_pricing'):
            vals = dict(vals, price_is_manual=True)
        return super().write(vals)
