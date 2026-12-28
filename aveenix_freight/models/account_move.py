from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_date

from .job_details import job_details_xlsx

# The monthly container invoice charges these on the job charges they apply
# to (the charge's flag), each at its rate in force on the invoice date
# (freight.surcharge.rate).
_SURCHARGE_PRODUCTS = (
    ('faf', 'aveenix_freight.product_freight_faf', 'freight_faf'),
    ('congestion', 'aveenix_freight.product_freight_congestion', 'freight_congestion'),
)


class AccountMove(models.Model):
    _inherit = 'account.move'

    freight_shipment_id = fields.Many2one(
        'freight.shipment', string='Freight Shipment', copy=False, index='btree_not_null',
    )
    # Paid can be reported twice (in payment, then paid once the bank
    # statement is matched): thank the customer once.
    freight_paid_notified = fields.Boolean(copy=False)
    # A monthly container invoice: the jobs its lines bill. As sudo, and
    # the form only asks whether there are any: accountants who do not work
    # in Freight open invoices too.
    freight_job_ids = fields.Many2many(
        'freight.shipment', string='Container Jobs', compute='_compute_freight_job_ids', compute_sudo=True,
    )
    freight_has_jobs = fields.Boolean(compute='_compute_freight_job_ids', compute_sudo=True)
    # The Job Details (Excel) of a confirmed monthly container invoice,
    # emailed with it and in its documents on the portal.
    freight_job_details_id = fields.Many2one('ir.attachment', string='Job Details (Excel)', copy=False)

    @api.depends('invoice_line_ids.freight_job_id', 'invoice_line_ids.freight_bill_job_id')
    def _compute_freight_job_ids(self):
        for move in self:
            move.freight_job_ids = move.invoice_line_ids._freight_line_job()
            move.freight_has_jobs = bool(move.freight_job_ids)

    def _freight_job_lines(self):
        """The lines billing container jobs: their charges on a monthly
        invoice, or on a vendor's monthly bill."""
        return self.invoice_line_ids.filtered(lambda line: line.freight_job_id or line.freight_bill_job_id)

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
        # A vendor's monthly container bill paid: its remittance advice.
        for bill in self.sudo().filtered(lambda m: m.move_type == 'in_invoice' and m.freight_has_jobs
                                         and not m.freight_paid_notified):
            bill.freight_paid_notified = True
            if bill.partner_id.email:
                bill.message_post_with_source(
                    'aveenix_freight.mail_template_freight_remittance',
                    message_type='comment', subtype_xmlid='mail.mt_note',
                    email_layout_xmlid='mail.mail_notification_light')
        return res

    # ── Monthly container invoice ────────────────────────────────────────

    def _post(self, soft=True):
        """A monthly container invoice, once confirmed: its Job Details
        (Excel) attached, to go with it, and its "Check Monthly Invoice"
        to-do done."""
        posted = super()._post(soft=soft)
        monthly = posted.filtered('freight_has_jobs')
        if monthly:
            monthly._freight_attach_job_details()
            monthly.activity_feedback(['aveenix_freight.mail_activity_type_freight_invoice_check'])
        return posted

    def _freight_attach_job_details(self):
        """The Job Details (Excel) as of now, in place of an earlier one (the
        invoice was reset to draft and changed). As sudo: whoever confirms
        the invoice need not work in Freight to have its jobs listed."""
        Attachment = self.env['ir.attachment'].sudo()
        for move in self.sudo():
            old = move.freight_job_details_id
            move.freight_job_details_id = Attachment.create({
                'name': _('Job Details %s.xlsx', move.name.replace('/', '-')),
                'raw': move._freight_job_details_xlsx(),
                'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                'res_model': move._name,
                'res_id': move.id,
            })
            old.unlink()

    def action_freight_confirm_send(self):
        """Confirm & Send: the monthly container invoices checked, confirmed
        and emailed (with their Job Details) in the background, as Odoo's
        own sending of several invoices does."""
        invoices = self.filtered(lambda move: move.state == 'draft' and move.freight_has_jobs)
        if not invoices:
            raise UserError(_('Select draft monthly container invoices to confirm and send.'))
        invoices.action_post()
        no_email = invoices.filtered(lambda move: not move.partner_id.email)
        to_send = invoices - no_email
        if to_send:
            cron = self.env.ref('account.ir_cron_account_move_send')
            if cron.sudo().active:
                to_send.sending_data = {
                    'author_user_id': self.env.user.id,
                    'author_partner_id': self.env.user.partner_id.id,
                }
                cron._trigger()
            else:
                self.env['account.move.send']._generate_and_send_invoices_post_commit(to_send)
        messages = []
        if to_send:
            messages.append(_('%s confirmed, being emailed now.', ', '.join(to_send.mapped('name'))))
        if no_email:
            messages.append(_('%s confirmed but not sent: no email address. Add one, then send from the invoice.',
                              ', '.join(no_email.mapped('name'))))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'message': ' '.join(messages),
                'type': 'warning' if no_email else 'success',
                'sticky': bool(no_email),
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    def _freight_summary_lines(self):
        """The summary a monthly container invoice prints: each charge once
        at each price, with the quantity and amount of all the jobs' lines
        for it, in the invoice's order (FAF and congestion last, each its
        own row, as their names differ). Notes stay as they are."""
        self.ensure_one()
        rows = {}
        for line in self.invoice_line_ids.sorted('sequence'):
            if line.display_type == 'line_note':
                rows[line] = {'display_type': 'line_note', 'name': line.name}
                continue
            if line.display_type != 'product':
                continue
            key = (line.product_id, line.name, line.price_unit, line.discount, line.tax_ids)
            row = rows.setdefault(key, {
                'display_type': 'product',
                'name': line.name,
                'quantity': 0.0,
                'price_unit': line.price_unit,
                'discount': line.discount,
                'taxes': ', '.join(tax.tax_label for tax in line.tax_ids if tax.tax_label),
                'price_subtotal': 0.0,
                'price_total': 0.0,
            })
            row['quantity'] += line.quantity
            row['price_subtotal'] += line.price_subtotal
            row['price_total'] += line.price_total
        return list(rows.values())

    def _freight_detail_rows(self):
        """The job details under the summary: each line a job bills, as
        ((date, job, container), line)."""
        self.ensure_one()
        lines = self._freight_job_lines().filtered(lambda line: line.display_type == 'product').sorted('sequence')
        return [(line._freight_job_columns(), line) for line in lines]

    def _freight_update_surcharges(self):
        """FAF and congestion on a monthly container invoice: each at its
        rate in force on the invoice date, on the job charges it applies to
        (the charges marked FAF, or Congestion), not on admin fees such as
        booking fees. Replaces the ones the invoice had; none for a
        surcharge without a rate. They come last, after the jobs' lines."""
        Rate = self.env['freight.surcharge.rate']
        for move in self:
            if move.state != 'draft':
                raise UserError(_('%s is not a draft: FAF and congestion can no longer change.', move.name))
            if not move.invoice_date:
                raise UserError(_('Set the invoice date first: FAF and congestion are charged at the '
                                  'rates in force on it.'))
            move.invoice_line_ids.filtered('freight_surcharge').unlink()
            job_lines = move._freight_job_lines()
            lines = []
            for surcharge, xmlid, flag in _SURCHARGE_PRODUCTS:
                base = sum(job_lines.filtered(lambda line: line.product_id[flag]).mapped('price_subtotal'))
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
            [(line._freight_line_job(), line.name, line.quantity, line.price_unit, line.price_subtotal)
             for line in lines],
            [(_('Untaxed'), self.amount_untaxed), (_('Tax'), self.amount_tax), (_('Total'), self.amount_total)],
        )


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    # The container job a monthly invoice line bills (one of its charges).
    # Not copied: a duplicate or a credit note does not bill the job again.
    freight_job_id = fields.Many2one(
        'freight.shipment', string='Container Job', copy=False, index='btree_not_null',
    )
    # The container job a vendor's monthly bill line pays it for (one of its
    # charges, at the vendor's price). Not copied, as freight_job_id.
    freight_bill_job_id = fields.Many2one(
        'freight.shipment', string='Container Job (Vendor Bill)', copy=False, index='btree_not_null',
    )
    # FAF and congestion: replaced when they are updated.
    freight_surcharge = fields.Boolean(string='FAF / Congestion Line')

    def _freight_job_columns(self):
        """Date, job and container of the job a line bills, for the invoice
        PDF (as sudo: whoever prints the invoice need not work in Freight)."""
        self.ensure_one()
        job = self.sudo()._freight_line_job()
        if not job:
            return ('', '', '')
        delivered = job.actual_delivery_datetime
        day = fields.Datetime.context_timestamp(self, delivered).date() if delivered else False
        return (format_date(self.env, day) if day else '', job.name, job.container_number or '')

    def _freight_line_job(self):
        """The container job these lines bill the customer, or pay the
        vendor, for."""
        return self.freight_job_id | self.freight_bill_job_id
