from odoo import _, fields, models


class AccountMove(models.Model):
    _inherit = 'account.move'

    freight_shipment_id = fields.Many2one(
        'freight.shipment', string='Freight Shipment', copy=False, index='btree_not_null',
    )
    # Paid can be reported twice (in payment, then paid once the bank
    # statement is matched): thank the customer once.
    freight_paid_notified = fields.Boolean(copy=False)

    def _invoice_paid_hook(self):
        """When a freight invoice is paid, email the customer a "payment
        received" message, as the shop confirms a paid order, and tell the
        freight agent on the shipment. As sudo: payments are registered by
        accountants and by the online payment flow, who need not have access
        to Freight."""
        res = super()._invoice_paid_hook()
        for invoice in self.sudo().filtered(lambda m: m.freight_shipment_id and not m.freight_paid_notified):
            invoice.freight_paid_notified = True
            shipment = invoice.freight_shipment_id
            shipment.message_post(
                body=_('Invoice %(invoice)s is paid (%(amount)s).',
                       invoice=invoice._get_html_link(),
                       amount=invoice.currency_id.format(invoice.amount_total)),
                partner_ids=shipment.user_id.partner_id.ids,
                subtype_xmlid='mail.mt_note',
            )
            if invoice.partner_id.email:
                # The same layout as the invoice email: "View Invoice", the
                # freight agent's signature.
                invoice.with_context(model_description=invoice.type_name).message_post_with_source(
                    'aveenix_freight.mail_template_freight_payment_received',
                    message_type='comment',
                    subtype_xmlid='mail.mt_comment',
                    email_layout_xmlid='mail.mail_notification_layout_with_responsible_signature',
                )
        return res
