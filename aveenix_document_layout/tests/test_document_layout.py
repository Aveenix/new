from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import ValidationError
from odoo.tests import tagged


@tagged('post_install', '-at_install')
class TestDocumentLayout(AccountTestInvoicingCommon):
    """The Aveenix layout of invoices and emails: the company's logo,
    address, bank and details, the customer's colour theme, else the
    company's colour."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        bank = cls.env['res.bank'].create({'name': 'BNZ Bank', 'bic': 'BKNZNZ22'})
        cls.company.write({
            'name': 'Aveenix Freight Ltd',
            'street': 'Level 1/320 Ti Rakau Drive',
            'city': 'East Tamaki',
            'company_registry': '9433399',
            'vat': '148-900-39',
            'email': 'freight@aveenix.test',
            'website': 'https://aveenix.test/freight',
            'primary_color': '#1A8A74',
            'aveenix_terms_url': 'https://aveenix.test/terms',
        })
        cls.env['res.partner.bank'].create({
            'partner_id': cls.company.partner_id.id, 'acc_number': '02-0224-0554707-000', 'bank_id': bank.id,
            'acc_holder_name': 'Aveenix Freight Ltd', 'allow_out_payment': True,
        })
        cls.customer = cls.env['res.partner'].create({'name': 'Acme Corporation', 'is_company': True})
        cls.contact = cls.env['res.partner'].create({
            'name': 'Jo Bloggs', 'parent_id': cls.customer.id, 'email': 'jo@acme.test',
        })

    def _invoice(self, partner=None, move_type='out_invoice'):
        invoice = self.init_invoice(move_type, partner=partner or self.contact, amounts=[100.0])
        invoice.ref = 'PO-77'
        invoice.action_post()
        return invoice

    def _html(self, invoice):
        return self.env['ir.actions.report']._render_qweb_html('account.account_invoices', invoice.ids)[0].decode()

    def test_invoice_layout(self):
        self.assertEqual(self.company.external_report_layout_id,
                         self.env.ref('aveenix_document_layout.external_layout_aveenix'))
        invoice = self._invoice()
        html = self._html(invoice)
        self.assertIn('o_report_layout_aveenix', html)
        self.assertIn('Aveenix Freight Ltd', html)
        self.assertIn('Bill To', html)
        self.assertIn('Attn: Jo Bloggs, jo@acme.test', html)
        self.assertIn('Customer PO / Reference:', html)
        self.assertIn('PO-77', html)
        self.assertIn('SWIFT/BIC: <strong>BKNZNZ22</strong>', html)
        self.assertIn('Terms of Trade', html)
        self.assertIn('Thank you for trusting Aveenix Freight Ltd.', html)
        self.assertRegex(html, r'Total\s+\(%s\)' % invoice.currency_id.name)
        # The footer: Account #, Company #, the tax number, then email and web.
        footer = html[html.index('o_aveenix_details'):]
        positions = [footer.index(text) for text in ('02-0224-0554707-000', '9433399', '148-900-39',
                                                     'freight@aveenix.test', 'https://aveenix.test/freight')]
        self.assertEqual(positions, sorted(positions))
        # The company's colour, no customer's colour being set.
        self.assertIn('color: #1A8A74', html)

        self.company.aveenix_thank_you = 'Thank you for trusting Aveenix Freight.'
        self.assertIn('Thank you for trusting Aveenix Freight.', self._html(invoice))

    def test_customer_colour(self):
        invoice = self._invoice()
        self.customer.aveenix_theme_color = '#E91E63'
        self.assertIn('color: #E91E63', self._html(invoice))
        # The contact's own colour comes first.
        self.contact.aveenix_theme_color = '#3F51B5'
        html = self._html(invoice)
        self.assertIn('color: #3F51B5', html)
        self.assertNotIn('color: #E91E63', html)
        # A vendor's bill: the company's colour.
        bill = self.init_invoice('in_invoice', partner=self.contact, amounts=[50.0], post=True)
        self.assertEqual(self.company._aveenix_document_color(bill), '#1A8A74')
        with self.assertRaises(ValidationError):
            self.contact.aveenix_theme_color = 'red; background: url(x)'

    def test_email_layout(self):
        invoice = self._invoice()
        self.contact.aveenix_theme_color = '#E91E63'
        for layout in ('mail.mail_notification_light', 'mail.mail_notification_layout'):
            message = invoice.with_context(mail_notify_force_send=False).message_post(
                body='Your invoice', partner_ids=self.contact.ids, message_type='comment',
                subtype_xmlid='mail.mt_comment', email_layout_xmlid=layout,
            )
            mail = self.env['mail.mail'].search([('mail_message_id', '=', message.id)])
            self.assertTrue(mail, layout)
            body = mail.body_html
            self.assertIn('#E91E63', body, layout)
            self.assertIn('Aveenix Freight Ltd', body, layout)
            self.assertIn('Company Number: 9433399', body, layout)
            self.assertIn('Level 1/320 Ti Rakau Drive', body, layout)

    def test_layout_wizard_preview(self):
        """Settings > Configure Document Layout: the preview renders the
        Aveenix layout with the wizard in place of the company, in the colour
        being picked."""
        self.company.external_report_layout_id = self.env.ref('aveenix_document_layout.external_layout_aveenix')
        wizard = self.env['base.document.layout'].create({
            'company_id': self.company.id,
            'report_layout_id': self.env.ref('aveenix_document_layout.report_layout_aveenix').id,
        })
        wizard.primary_color = '#E91E63'
        preview = str(wizard.preview)
        self.assertIn('o_report_layout_aveenix', preview)
        self.assertIn('#E91E63', preview)
        self.assertIn('Thank you for trusting Aveenix Freight Ltd.', preview)
        self.assertIn('Company Number: 9433399', preview)
