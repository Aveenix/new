import logging
from datetime import datetime, time, timedelta

import pytz
from markupsafe import Markup

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_date

_logger = logging.getLogger(__name__)


class FreightMonthlyInvoice(models.TransientModel):
    """Freight > Invoicing > Invoice Container Jobs: the container jobs
    delivered in a period, billed together on one draft invoice per
    customer (v14's monthly invoice), each job's charges with its date and
    container, then FAF and congestion on the truck movements at the rates
    in force on the invoice date. The system drafts them by itself on the
    1st of each month for the month before (_cron_invoice_last_month)."""

    _name = 'freight.monthly.invoice'
    _description = 'Invoice Container Jobs'

    # Customers: their monthly invoices. Vendors: the monthly bills we make
    # for them (self-billing), their jobs at their prices.
    kind = fields.Selection(
        [('customer', 'Customer Invoices'), ('vendor', 'Vendor Bills')], required=True, default='customer',
    )

    date_from = fields.Date(
        string='Delivered From', required=True,
        default=lambda self: fields.Date.context_today(self).replace(day=1),
    )
    date_to = fields.Date(string='Delivered To', required=True, default=fields.Date.context_today)
    partner_ids = fields.Many2many(
        'res.partner', string='Customers / Vendors', help='Empty: every customer (or vendor) with jobs to bill.',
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

    @api.depends('kind', 'date_from', 'date_to', 'partner_ids', 'company_id')
    def _compute_job_ids(self):
        for wizard in self:
            if not (wizard.date_from and wizard.date_to):
                wizard.job_ids = False
                continue
            wizard.job_ids = wizard._uninvoiced(*wizard._delivered_between())

    def _uninvoiced(self, start, end):
        """The company's container jobs delivered from start (any time
        before end when None) to end, priced, and on no invoice (vendor
        bill, for vendors) that still bills them, in the order they were
        delivered."""
        self.ensure_one()
        lines = 'job_invoice_line_ids' if self.kind == 'customer' else 'bill_line_ids'
        domain = [
            ('cycle_id', '!=', False),
            ('state', '=', 'delivered'),
            ('company_id', '=', self.company_id.id),
            ('actual_delivery_datetime', '<', end),
            # Never billed, or billed on an invoice since cancelled or
            # reversed: keeps the search small however old the jobs.
            '|', (lines, '=', False),
            '|', ('%s.parent_state' % lines, '=', 'cancel'),
            ('%s.move_id.payment_state' % lines, '=', 'reversed'),
        ]
        if self.kind == 'vendor':
            domain.append(('vendor_id', '!=', False))
        if start:
            domain.append(('actual_delivery_datetime', '>=', start))
        if self.partner_ids:
            field = 'partner_id' if self.kind == 'customer' else 'vendor_id'
            domain.append((field, 'child_of', self.partner_ids.commercial_partner_id.ids))
        jobs = self.env['freight.shipment'].search(domain, order='actual_delivery_datetime, id')
        return jobs.filtered(lambda job: job.charge_line_ids and not job._open_invoices(self.kind))

    def action_create_invoices(self):
        invoices = self._create_invoices()
        action = self.env['ir.actions.act_window']._for_xml_id('aveenix_freight.action_freight_invoices')
        if len(invoices) == 1:
            action.update({'view_mode': 'form', 'views': [(False, 'form')], 'res_id': invoices.id})
        else:
            action['domain'] = [('id', 'in', invoices.ids)]
        return action

    def _create_invoices(self):
        """The draft invoices of the jobs, one per customer, with FAF and
        congestion."""
        self.ensure_one()
        jobs = self.job_ids
        if not jobs:
            raise UserError(_('There are no container jobs to invoice in this period.'))
        # Invoiced meanwhile (another tab, another user).
        billed = jobs.filtered(lambda job: job._open_invoices(self.kind) or job.state != 'delivered')
        if billed:
            raise UserError(_('Already invoiced, or no longer delivered: %s.', ', '.join(billed.mapped('name'))))
        invoices = self.env['account.move']
        if self.kind == 'vendor':
            groups = jobs.grouped('vendor_id')
        else:
            groups = jobs.grouped(lambda job: job.partner_id.commercial_partner_id)
        for partner, partner_jobs in groups.items():
            invoices |= self._create_invoice(partner, partner_jobs)
        invoices._freight_update_surcharges()
        return invoices

    def _responsible(self, customer, jobs):
        """Who sends the customer's invoice (its emails come from them) and
        checks it: the customer's salesperson, else the agent of their last
        job, else whoever makes the invoices (not OdooBot, for the monthly
        run), else a Freight administrator of the company."""
        bot = self.env.ref('base.user_root')
        last_job = jobs.sorted(lambda job: (job.actual_delivery_datetime, job.id))[-1:]
        for user in (customer.user_id, last_job.user_id, self.env.user):
            if user and user != bot and user.active and user._is_internal():
                return user
        return self.env.ref('aveenix_freight.group_freight_manager').all_user_ids.filtered(
            lambda user: user != bot and user.active and self.company_id in user.company_ids)[:1]

    def _create_invoice(self, partner, jobs):
        """One draft invoice for a customer's jobs (their charges at its
        prices, with the GST the jobs showed), or one draft bill for a
        vendor's (at its prices, on the company's self-billing journal: we
        make the vendor's tax invoice for it), in the order the jobs were
        delivered, each line linked to its job (the PDF sums the charges
        up, then lists each job's date, job and container)."""
        vendor = self.kind == 'vendor'
        period = _('%(start)s to %(end)s',
                   start=format_date(self.env, self.date_from), end=format_date(self.env, self.date_to))
        lines = []
        for job in jobs.sorted(lambda job: (job.actual_delivery_datetime, job.id)):
            for charge in job.charge_line_ids:
                line = {
                    'sequence': len(lines) + 1,
                    'product_id': charge.product_id.id,
                    'name': charge.name,
                    'quantity': charge.quantity,
                }
                if vendor:
                    # The product's purchase taxes, through the vendor's fiscal position.
                    line.update(price_unit=charge.cost_unit, freight_bill_job_id=job.id)
                else:
                    # The GST the job showed, through its fiscal position.
                    line.update(price_unit=charge.price_unit, freight_job_id=job.id,
                                tax_ids=[Command.set(job._freight_taxes(charge.product_id).ids)])
                lines.append(Command.create(line))
        values = {
            'move_type': 'in_invoice' if vendor else 'out_invoice',
            'partner_id': partner.id,
            'company_id': self.company_id.id,
            'currency_id': jobs[:1].currency_id.id,
            'invoice_user_id': self._responsible(partner, jobs).id,
            'invoice_date': self.invoice_date,
            # Short: the jobs are on the lines (a month can have hundreds).
            'invoice_origin': period,
            'narration': _('Container jobs delivered from %s.', period),
            'invoice_line_ids': lines,
        }
        if vendor:
            values['journal_id'] = self.company_id._freight_self_billing_journal().id
        return self.env['account.move'].create(values)

    # ── The monthly run ──────────────────────────────────────────────────

    @api.model
    def _cron_invoice_last_month(self):
        """On the 1st: every company's drafts for the month before, each
        with a to-do for the person who checks and sends it. A company that
        fails is logged and the others are still invoiced."""
        for company in self.env['res.company'].search([]):
            for kind in ('customer', 'vendor'):
                try:
                    with self.env.cr.savepoint():
                        self.with_company(company)._invoice_last_month(company, kind)
                except Exception:
                    _logger.exception('The monthly container %s of %s could not be made.',
                                      'invoices' if kind == 'customer' else 'vendor bills', company.name)

    @api.model
    def _invoice_last_month(self, company, kind='customer'):
        """The jobs delivered before this month (in the company's timezone)
        and not invoiced yet, also any left from earlier months, on draft
        invoices dated the last day of the month before. Run again, it
        finds nothing new."""
        month_start = company._get_company_today().replace(day=1)
        last_day = month_start - timedelta(days=1)
        wizard = self.with_context(tz=company._get_company_tz()).create({
            'date_from': last_day.replace(day=1),
            'date_to': last_day,
            'invoice_date': last_day,
            'company_id': company.id,
            'kind': kind,
        })
        jobs = wizard._uninvoiced(None, wizard._delivered_between()[1])
        if not jobs:
            return self.env['account.move']
        first_day = fields.Datetime.context_timestamp(wizard, jobs[0].actual_delivery_datetime).date()
        if first_day < wizard.date_from:
            wizard.date_from = first_day
        wizard.job_ids = jobs
        invoices = wizard._create_invoices()
        period = _('%(start)s to %(end)s',
                   start=format_date(self.env, wizard.date_from), end=format_date(self.env, wizard.date_to))
        for invoice in invoices.filtered('invoice_user_id'):
            invoice_jobs = invoice.freight_job_ids
            note = Markup('<p>%s</p>') % _('%(count)s container jobs delivered from %(period)s.',
                                           count=len(invoice_jobs), period=period)
            to_check = invoice_jobs.filtered('has_missing_rate')
            if to_check:
                note += Markup('<p>%s</p>') % _('Check the price of %s: no rate, or a zone not serviced.',
                                                ', '.join(to_check.mapped('name')))
            changed = invoice_jobs.filtered('vendor_changed_charges')
            if changed:
                note += Markup('<p>%s</p>') % _('The vendor changed the charges of %s: check them.',
                                                ', '.join(changed.mapped('name')))
            invoice.activity_schedule(
                'aveenix_freight.mail_activity_type_freight_invoice_check',
                user_id=invoice.invoice_user_id.id, note=note)
        return invoices
