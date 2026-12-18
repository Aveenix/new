from datetime import datetime, time, timedelta

import pytz

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_date


class FreightMonthlyInvoice(models.TransientModel):
    """Freight > Invoicing > Invoice Container Jobs: the container jobs
    delivered in a period, billed together on one draft invoice per
    customer (v14's monthly invoice), each job's charges with its date and
    container, then FAF and congestion on the truck movements at the rates
    in force on the invoice date."""

    _name = 'freight.monthly.invoice'
    _description = 'Invoice Container Jobs'

    date_from = fields.Date(
        string='Delivered From', required=True,
        default=lambda self: fields.Date.context_today(self).replace(day=1),
    )
    date_to = fields.Date(string='Delivered To', required=True, default=fields.Date.context_today)
    partner_ids = fields.Many2many(
        'res.partner', string='Customers', help='Empty: every customer with jobs to invoice.',
    )
    invoice_date = fields.Date(string='Invoice Date', required=True, default=fields.Date.context_today)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    job_ids = fields.Many2many(
        'freight.shipment', string='Jobs to Invoice', compute='_compute_job_ids', store=True, readonly=False,
        help='Delivered in the period and not invoiced yet. Remove the ones to bill later.',
    )

    def _delivered_between(self):
        """The period, from the start of its first day to the end of its
        last, in the user's time zone, as UTC for the delivery times."""
        tz = self.env.tz
        start, end = (
            tz.localize(datetime.combine(day, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
            for day in (self.date_from, self.date_to + timedelta(days=1))
        )
        return start, end

    @api.depends('date_from', 'date_to', 'partner_ids', 'company_id')
    def _compute_job_ids(self):
        for wizard in self:
            if not (wizard.date_from and wizard.date_to):
                wizard.job_ids = False
                continue
            start, end = wizard._delivered_between()
            domain = [
                ('cycle_id', '!=', False),
                ('state', '=', 'delivered'),
                ('company_id', '=', wizard.company_id.id),
                ('actual_delivery_datetime', '>=', start),
                ('actual_delivery_datetime', '<', end),
            ]
            if wizard.partner_ids:
                domain.append(('partner_id', 'child_of', wizard.partner_ids.commercial_partner_id.ids))
            jobs = self.env['freight.shipment'].search(domain, order='actual_delivery_datetime, id')
            wizard.job_ids = jobs.filtered(lambda job: job.charge_line_ids and not job._open_invoices())

    def action_create_invoices(self):
        self.ensure_one()
        jobs = self.job_ids
        if not jobs:
            raise UserError(_('There are no container jobs to invoice in this period.'))
        # Invoiced meanwhile (another tab, another user).
        billed = jobs.filtered(lambda job: job._open_invoices() or job.state != 'delivered')
        if billed:
            raise UserError(_('Already invoiced, or no longer delivered: %s.', ', '.join(billed.mapped('name'))))
        invoices = self.env['account.move']
        for customer, customer_jobs in jobs.grouped(lambda job: job.partner_id.commercial_partner_id).items():
            invoices |= self._create_invoice(customer, customer_jobs)
        invoices._freight_update_surcharges()
        action = self.env['ir.actions.act_window']._for_xml_id('aveenix_freight.action_freight_invoices')
        if len(invoices) == 1:
            action.update({'view_mode': 'form', 'views': [(False, 'form')], 'res_id': invoices.id})
        else:
            action['domain'] = [('id', 'in', invoices.ids)]
        return action

    def _create_invoice(self, customer, jobs):
        """One draft invoice for a customer's jobs: their charges in the
        order the jobs were delivered, each line linked to its job (the
        invoice shows its date, job and container, as v14's did)."""
        period = _('%(start)s to %(end)s',
                   start=format_date(self.env, self.date_from), end=format_date(self.env, self.date_to))
        lines = []
        for job in jobs.sorted(lambda job: (job.actual_delivery_datetime, job.id)):
            for charge in job.charge_line_ids:
                lines.append(Command.create({
                    'sequence': len(lines) + 1,
                    'product_id': charge.product_id.id,
                    'name': charge.name,
                    'quantity': charge.quantity,
                    'price_unit': charge.price_unit,
                    # The GST the job showed, through its fiscal position.
                    'tax_ids': [Command.set(job._freight_taxes(charge.product_id).ids)],
                    'freight_job_id': job.id,
                }))
        return self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': customer.id,
            'company_id': self.company_id.id,
            'currency_id': jobs[:1].currency_id.id,
            'invoice_date': self.invoice_date,
            # Short: the jobs are on the lines (a month can have hundreds).
            'invoice_origin': period,
            'narration': _('Container jobs delivered from %s.', period),
            'invoice_line_ids': lines,
        })
