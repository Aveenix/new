from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError


class FreightCashReceipt(models.TransientModel):
    """Receive Cash (Freight > Dispatch > Cash Wallet): the cash a driver
    collected on deliveries, handed in to the office. One customer payment
    per customer and driver, settling the jobs' monthly invoices if they are
    confirmed already (else an outstanding payment for the coming one)."""

    _name = 'freight.cash.receipt'
    _description = 'Receive Cash from Drivers'

    job_ids = fields.Many2many('freight.shipment', string='Jobs', required=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    journal_id = fields.Many2one(
        'account.journal', string='Journal', required=True, check_company=True,
        domain="[('type', 'in', ('cash', 'bank')), ('company_id', '=', company_id)]",
        default=lambda self: self._default_journal(),
    )
    date = fields.Date(string='Date', required=True, default=fields.Date.context_today)
    amount = fields.Monetary(string='Cash', compute='_compute_amount')

    @api.model
    def _default_journal(self):
        Journal = self.env['account.journal']
        company = [('company_id', '=', self.env.company.id)]
        return Journal.search([*company, ('type', '=', 'cash')], limit=1) \
            or Journal.search([*company, ('type', '=', 'bank')], limit=1)

    @api.depends('job_ids.cash_collected')
    def _compute_amount(self):
        for wizard in self:
            wizard.amount = sum(wizard.job_ids.mapped('cash_collected'))

    def action_receive(self):
        self.ensure_one()
        not_held = self.job_ids.filtered(lambda job: job.cash_state != 'with_driver')
        if not_held:
            raise UserError(_('No cash is held by a driver for: %s.', ', '.join(not_held.mapped('name'))))
        payments = self.env['account.payment']
        groups = self.job_ids.grouped(lambda job: (job.partner_id.commercial_partner_id, job.driver_id))
        for (customer, driver), jobs in groups.items():
            payment = payments.create({
                'payment_type': 'inbound',
                'partner_type': 'customer',
                'partner_id': customer.id,
                'amount': sum(jobs.mapped('cash_collected')),
                'journal_id': self.journal_id.id,
                'date': self.date,
                'memo': _('Cash collected by %(driver)s: %(jobs)s', driver=driver.name or _('a driver'),
                          jobs=', '.join(jobs.mapped('name'))),
            })
            payment.action_post()
            jobs.cash_payment_id = payment
            self._settle_invoices(payment, jobs)
            payments |= payment
        action = self.env['ir.actions.act_window']._for_xml_id('account.action_account_payments')
        if len(payments) == 1:
            action.update({'view_mode': 'form', 'views': [(False, 'form')], 'res_id': payments.id})
        else:
            action['domain'] = [('id', 'in', payments.ids)]
        return action

    def _settle_invoices(self, payment, jobs):
        """Match the payment with the jobs' confirmed invoices still due, as
        Register Payment does: reconciled when the payment has its journal
        entry, else linked (In Payment) until the bank or cash statement."""
        invoices = jobs._open_invoices().filtered(
            lambda move: move.state == 'posted' and move.payment_state in ('not_paid', 'partial'))
        if not invoices:
            return
        domain = [
            ('parent_state', '=', 'posted'),
            ('account_type', 'in', self.env['account.payment']._get_valid_payment_account_types()),
            ('reconciled', '=', False),
        ]
        payment_lines = payment.move_id.line_ids.filtered_domain(domain)
        invoice_lines = invoices.line_ids.filtered_domain(domain)
        for account in payment_lines.account_id:
            (payment_lines + invoice_lines).filtered_domain([('account_id', '=', account.id)]).reconcile()
        invoices.matched_payment_ids = [Command.link(payment.id)]
