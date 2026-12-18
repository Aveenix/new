from datetime import timedelta

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged


@tagged('post_install', '-at_install')
class TestFreightCash(AccountTestInvoicingCommon):
    """Cash on delivery (v14 Cash Wallet): the driver collects the cash asked
    for, holds it until handing it in, received as customer payments."""

    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref('aveenix_freight.group_freight_manager')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        gst = cls.env['account.tax'].create({'name': 'GST 15%', 'amount': 15, 'type_tax_use': 'sale'})
        cartage = cls.env.ref('aveenix_freight.product_freight_cartage')
        cartage.taxes_id = [Command.set(gst.ids)]
        country = cls.env.company.account_fiscal_country_id
        Port = cls.env['freight.port']
        cls.depot = Port.create({'name': 'Cash Depot', 'code': 'CDEPOT', 'port_type': 'depot', 'country_id': country.id})
        cls.port = Port.create({'name': 'Cash Port', 'code': 'CPORT', 'port_type': 'sea', 'country_id': country.id})
        cls.env['freight.rate.card'].create({
            'name': 'Standard', 'is_default': True,
            'line_ids': [Command.create({'product_id': cartage.id, 'container_load': 'empty', 'price': 100})],
        })
        cls.customer = cls.env['res.partner'].create({'name': 'Cash Customer', 'is_company': True})
        cls.driver = cls.env['res.partner'].create({'name': 'Sam Taylor', 'freight_driver': True})
        cls.cash_journal = cls.company_data['default_journal_cash']

    def _job(self, number, cash=0.0):
        cycle = self.env['freight.container.cycle'].create({
            'name': number, 'cycle_type': 'export', 'partner_id': self.customer.id, 'site_id': self.customer.id,
            'depot_id': self.depot.id, 'port_id': self.port.id, 'container_type': '40hc',
        })
        cycle.action_create_first_job()
        job = cycle.first_job_id
        job.write({'driver_id': self.driver.id, 'cash_to_collect': cash})
        job.action_book()
        job._driver_step('picked_up')
        return job

    def _receive(self, jobs):
        wizard = self.env['freight.cash.receipt'].with_context(default_job_ids=jobs.ids).create({})
        self.assertEqual(wizard.journal_id, self.cash_journal)
        return self.env['account.payment'].browse(wizard.action_receive()['res_id'])

    def test_driver_collects_the_cash(self):
        job = self._job('CASH1234561', cash=115)
        for cash in (None, -1.0):
            with self.assertRaises(ValidationError):
                job._driver_step('delivered', cash=cash)
        job._driver_step('delivered', cash=115.0)
        self.assertEqual(job.state, 'delivered')
        self.assertEqual(job.cash_collected, 115)
        self.assertEqual(job.cash_state, 'with_driver')
        self.assertFalse(job.activity_ids)

        # Short: noted for the agent to check.
        short = self._job('CASH1234562', cash=115)
        short._driver_step('delivered', cash=100.0)
        self.assertEqual(short.activity_ids.summary, 'Check the cash collected')
        # No cash asked: none taken.
        plain = self._job('CASH1234563')
        plain._driver_step('delivered')
        self.assertFalse(plain.cash_state)

    def test_receive_cash(self):
        """Handed in: one payment per customer and driver, settling the jobs'
        confirmed invoice; the rest stays an outstanding payment."""
        invoiced = self._job('CASH1234561', cash=115)
        invoiced._driver_step('delivered', cash=115.0)
        today = fields.Date.today()
        self.env['freight.monthly.invoice'].create({
            'date_from': today - timedelta(days=1), 'date_to': today + timedelta(days=1),
        }).action_create_invoices()
        invoice = invoiced._invoices()
        invoice.action_post()
        self.assertEqual(invoice.amount_total, 115)
        later = self._job('CASH1234562', cash=50)
        later._driver_step('delivered', cash=50.0)

        payment = self._receive(invoiced | later)
        self.assertRecordValues(payment, [{
            'partner_id': self.customer.id, 'amount': 165, 'journal_id': self.cash_journal.id,
            'payment_type': 'inbound',
        }])
        self.assertIn(invoiced.name, payment.memo)
        self.assertIn('Sam Taylor', payment.memo)
        self.assertEqual((invoiced | later).mapped('cash_state'), ['received', 'received'])
        self.assertIn(invoice.payment_state, ('paid', 'in_payment'))
        with self.assertRaises(UserError):
            self._receive(invoiced)

        # The payment cancelled, the cash is the driver's to hand in again.
        payment.action_draft()
        payment.action_cancel()
        self.assertEqual(invoiced.cash_state, 'with_driver')
