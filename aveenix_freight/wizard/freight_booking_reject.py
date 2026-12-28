from odoo import fields, models


class FreightBookingReject(models.TransientModel):
    """Reject Booking: why a customer's online container booking is turned
    down. They see it on the container in My Account and are told."""

    _name = 'freight.booking.reject'
    _description = 'Reject an Online Booking'

    job_id = fields.Many2one('freight.shipment', required=True, readonly=True, ondelete='cascade')
    reason = fields.Text(required=True, help='Shown to the customer, e.g. "We do not service that site".')

    def action_reject(self):
        self.ensure_one()
        self.job_id._reject_booking(self.reason)
        return {'type': 'ir.actions.act_window_close'}
