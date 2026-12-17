from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_date

from .job_details import job_details_xlsx

# The monthly container invoice charges these on its truck movements, each
# at its rate in force on the invoice date (freight.surcharge.rate).
_SURCHARGE_PRODUCTS = (
    ('faf', 'aveenix_freight.product_freight_faf'),
    ('congestion', 'aveenix_freight.product_freight_congestion'),
)


class AccountMove(models.Model):
    _inherit = 'account.move'

    freight_shipment_id = fields.Many2one(
        'freight.shipment', string='Freight Shipment', copy=False, index='btree_not_null',
    )
    # Paid can be reported twice (in payment, then paid once the bank
    # statement is matched): thank the customer once.
    freight_paid_notified = fields.Boolean(copy=False)
    # A monthly container invoice: the jobs its lines bill.
    freight_job_ids = fields.Many2many(
        'freight.shipment', string='Container Jobs', compute='_compute_freight_job_ids',
    )

    @api.depends('invoice_line_ids.freight_job_id')
    def _compute_freight_job_ids(self):
        for move in self:
            move.freight_job_ids = move.invoice_line_ids.freight_job_id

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

    # ── Monthly container invoice ────────────────────────────────────────

    def _freight_update_surcharges(self):
        """FAF and congestion on a monthly container invoice: each at its
        rate in force on the invoice date, on the truck movements it bills
        (the job charges marked "FAF & Congestion Apply"), not on admin fees
        such as booking fees. Replaces the ones the invoice had; none for a
        surcharge without a rate. They come last, after the jobs' lines."""
        Rate = self.env['freight.surcharge.rate']
        for move in self:
            if move.state != 'draft':
                raise UserError(_('%s is not a draft: FAF and congestion can no longer change.', move.name))
            if not move.invoice_date:
                raise UserError(_('Set the invoice date first: FAF and congestion are charged at the '
                                  'rates in force on it.'))
            move.invoice_line_ids.filtered('freight_surcharge').unlink()
            base = sum(move.invoice_line_ids.filtered(
                lambda line: line.freight_job_id and line.product_id.freight_truck_movement).mapped('price_subtotal'))
            lines = []
            for surcharge, xmlid in _SURCHARGE_PRODUCTS:
                rate = Rate._in_force(surcharge, move.invoice_date, move.company_id)
                if not base or not rate.rate:
                    continue
                product = self.env.ref(xmlid)
                lines.append(Command.create({
                    'sequence': 100000 + len(lines),
                    'product_id': product.id,
                    'name': _('%(charge)s (%(rate)s%% from %(date)s on %(base)s)',
                              charge=product.name, rate=rate.rate, date=format_date(self.env, rate.date_from),
                              base=move.currency_id.format(base)),
                    'quantity': 1,
                    'price_unit': move.currency_id.round(base * rate.rate / 100),
                    'freight_surcharge': True,
                }))
            if lines:
                move.invoice_line_ids = lines

    def action_freight_update_surcharges(self):
        """Update FAF & Congestion, e.g. after the invoice date changed."""
        self._freight_update_surcharges()

    def action_freight_job_details(self):
        """Job Details (Excel): the invoice line by line with its jobs."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_url',
            'url': '/aveenix_freight/invoice/%s/job_details' % self.id,
            'target': 'download',
        }

    def action_freight_view_jobs(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Container Jobs'),
            'res_model': 'freight.shipment',
            'view_mode': 'list,form',
            'domain': [('id', 'in', self.freight_job_ids.ids)],
            'context': {'create': False},
        }

    def _freight_job_details_xlsx(self):
        """The Job Details report: a row per invoice line, with the job it bills."""
        self.ensure_one()
        lines = self.invoice_line_ids.filtered(lambda line: line.display_type == 'product')
        return job_details_xlsx(
            self.env,
            [_('Invoice %s', self.name or _('(draft)')), self.partner_id.display_name,
             format_date(self.env, self.invoice_date) if self.invoice_date else ''],
            [(line.freight_job_id, line.name, line.quantity, line.price_unit, line.price_subtotal) for line in lines],
            [(_('Untaxed'), self.amount_untaxed), (_('Tax'), self.amount_tax), (_('Total'), self.amount_total)],
        )


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    # The container job a monthly invoice line bills (one of its charges).
    # Not copied: a duplicate or a credit note does not bill the job again.
    freight_job_id = fields.Many2one(
        'freight.shipment', string='Container Job', copy=False, index='btree_not_null',
    )
    # FAF and congestion: replaced when they are updated.
    freight_surcharge = fields.Boolean(string='FAF / Congestion Line')

    def _freight_job_columns(self):
        """Date, job and container of the job a line bills, for the invoice
        PDF (as sudo: whoever prints the invoice need not work in Freight)."""
        self.ensure_one()
        job = self.sudo().freight_job_id
        if not job:
            return ('', '', '')
        delivered = job.actual_delivery_datetime
        day = fields.Datetime.context_timestamp(self, delivered).date() if delivered else False
        return (format_date(self.env, day) if day else '', job.name, job.container_number or '')
