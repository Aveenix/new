from odoo import _, fields, models
from odoo.exceptions import UserError


class FreightExtraCharge(models.TransientModel):
    """Shipment > Add Extra Charge: a charge found after booking (customs,
    storage, waiting time...), billed and emailed on an invoice of its own
    with the shipment's GST, for the customer to pay like the first one."""

    _name = 'freight.extra.charge'
    _description = 'Freight Extra Charge'

    shipment_id = fields.Many2one('freight.shipment', required=True, readonly=True, ondelete='cascade')
    currency_id = fields.Many2one(related='shipment_id.currency_id')
    is_international = fields.Boolean(related='shipment_id.is_international')
    description = fields.Char(required=True, help='Shown on the invoice, e.g. "Storage, 3 days".')
    amount = fields.Monetary(required=True, help='Before GST.')

    def action_invoice(self):
        self.ensure_one()
        shipment = self.shipment_id
        if self.amount <= 0:
            raise UserError(_('Enter the amount of the extra charge.'))
        if shipment.state in ('draft', 'cancelled'):
            raise UserError(_('Extra charges are for booked shipments.'))
        # As sudo, as on booking: the freight team bills what they find on
        # the way, whether or not they work in Invoicing.
        invoice, sent = shipment.sudo()._invoice_charge(
            _('%(charge)s (shipment %(ref)s)', charge=self.description, ref=shipment.name), self.amount)
        return shipment._invoice_notification(invoice, sent, next_action={'type': 'ir.actions.act_window_close'})
