from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestBranches(AccountTestInvoicingCommon, HttpCase):
    """Aveenix Global and its branches: customers reach the branches' records
    on the website, and a branch invoices on its own journal."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.root = cls.env.company
        Company = cls.env['res.company']
        cls.express = Company.create({'name': 'Aveenix Express', 'parent_id': cls.root.id})
        cls.freight = Company.create({'name': 'Aveenix Freight', 'parent_id': cls.root.id})
        cls.env.cr.precommit.run()  # the branches' accounting set-up
        cls.stranger = Company.create({'name': 'Another Group'})
        cls.env.user.company_ids |= cls.express | cls.freight
        cls.freight_sales = cls.env['account.journal'].create({
            'name': 'Freight Invoices', 'code': 'FINV', 'type': 'sale', 'company_id': cls.freight.id, 'sequence': 50,
        })
        # The root's sales journal comes first in Odoo's order.
        cls.company_data['default_journal_sale'].sequence = 1
        cls.customer = cls.env['res.partner'].create({'name': 'Kiwi Exports', 'email': 'kiwi@example.com'})
        # Signed up on the website, whose company is Aveenix Express.
        cls.portal_user = new_test_user(
            cls.env, login='branch_customer', password='branch_customer', groups='base.group_portal',
            partner_id=cls.customer.id, company_id=cls.express.id, company_ids=[Command.set(cls.express.ids)],
        )

    def _invoice(self, company):
        invoice = self.env['account.move'].with_company(company).create({
            'move_type': 'out_invoice',
            'partner_id': self.customer.id,
            'invoice_date': '2026-12-01',
            'invoice_line_ids': [Command.create({
                'name': 'Container cartage', 'quantity': 1, 'price_unit': 250,
                'account_id': self.company_data['default_account_revenue'].id, 'tax_ids': [],
            })],
        })
        return invoice

    def test_customers_reach_branches(self):
        companies = self.portal_user._get_company_ids()
        self.assertEqual(companies[0], self.express.id)
        self.assertIn(self.root.id, companies)
        self.assertIn(self.freight.id, companies)
        self.assertNotIn(self.stranger.id, companies)
        # Employees keep the companies they are given.
        employee = new_test_user(self.env, login='branch_employee', groups='base.group_user',
                                 company_id=self.root.id, company_ids=[Command.set(self.root.ids)])
        self.assertEqual(employee._get_company_ids(), (self.root.id,))
        # A new branch is reached at once.
        news = self.env['res.company'].create({'name': 'Aveenix News', 'parent_id': self.root.id})
        self.assertIn(news.id, self.portal_user._get_company_ids())

    def test_branch_own_journal(self):
        freight_invoice = self._invoice(self.freight)
        self.assertEqual(freight_invoice.journal_id, self.freight_sales)
        # Without one of its own, a branch uses its root's.
        self.assertEqual(self._invoice(self.express).journal_id, self.company_data['default_journal_sale'])
        self.assertEqual(self._invoice(self.root).journal_id, self.company_data['default_journal_sale'])

    def test_branch_invoice_on_the_portal(self):
        invoice = self._invoice(self.freight)
        invoice.action_post()
        # In the website's company alone, the multi-company rules hide it.
        Move = self.env['account.move'].with_user(self.portal_user)
        self.assertFalse(Move.with_context(allowed_company_ids=self.express.ids).search([('id', '=', invoice.id)]))
        website = self.env['website'].get_current_website()
        website.company_id = self.express
        self.authenticate('branch_customer', 'branch_customer')
        response = self.url_open('/my/invoices')
        self.assertEqual(response.status_code, 200)
        self.assertIn(invoice.name, response.text)
        response = self.url_open('/my/invoices/%s' % invoice.id)
        self.assertEqual(response.status_code, 200)
        self.assertIn(invoice.name, response.text)
