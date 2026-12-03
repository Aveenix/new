from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import new_test_user, tagged


@tagged('post_install', '-at_install')
class TestFreightInvoice(AccountTestInvoicingCommon):
    """GST on freight (15% at home, 0% across a border), shown on the quote
    and charged by the invoice made on booking; the shipment shows whether it
    is paid and tells its agent when it is."""

    @classmethod
    def get_default_groups(cls):
        # The test's own user: Invoicing, and Freight (managing ports too).
        return super().get_default_groups() | cls.env.ref('aveenix_freight.group_freight_manager')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, mail_notify_force_send=False))  # read the emails
        company = cls.env.company
        cls.gst = cls.env['account.tax'].create({'name': 'GST 15%', 'amount': 15, 'type_tax_use': 'sale'})
        cls.export = cls.env['account.fiscal.position'].create({'name': 'Overseas'})
        cls.zero = cls.env['account.tax'].create({
            'name': 'Zero/Export 0%', 'amount': 0, 'type_tax_use': 'sale',
            'fiscal_position_ids': [Command.set(cls.export.ids)],
            'original_tax_ids': [Command.set(cls.gst.ids)],
        })
        company.freight_export_fiscal_position_id = cls.export
        product = cls.env.ref('aveenix_freight.product_freight_charges')
        product.taxes_id = [Command.link(cls.gst.id)]
        cls.env['ir.config_parameter'].sudo().set_param('account_payment.enable_portal_payment', 'True')

        country = company.account_fiscal_country_id
        abroad = cls.env['res.country'].search([('id', '!=', country.id)], limit=1)
        cls.home_port = cls.env['freight.port'].create({'name': 'Home', 'code': 'HOME1', 'country_id': country.id})
        cls.foreign_port = cls.env['freight.port'].create({'name': 'Away', 'code': 'AWAY1', 'country_id': abroad.id})

        # Freight only, no Invoicing access.
        cls.agent = new_test_user(cls.env, login='freight_agent', name='Fran Agent',
                                  groups='aveenix_freight.group_freight_user')
        cls.customer = cls.env['res.partner'].create({
            'name': 'Kiwi Imports', 'email': 'accounts@kiwi.example.com',
        })
        cls.shipment = cls._shipment(1000.0)
        cls.shipment.action_book()

    @classmethod
    def _shipment(cls, amount, destination=None):
        return cls.env['freight.shipment'].create({
            'partner_id': cls.customer.id,
            'user_id': cls.agent.id,
            'amount': amount,
            'origin_port_id': cls.home_port.id,
            'destination_port_id': (destination or cls.home_port).id,
        })

    def _mails(self, invoice, subject=''):
        return self.env['mail.mail'].search([
            ('model', '=', 'account.move'), ('res_id', '=', invoice.id), ('subject', 'ilike', subject),
        ])

    def _receipts(self, invoice):
        return self._mails(invoice, 'Payment received')

    def _pay(self, invoice, amount):
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids,
        ).create({'amount': amount})._create_payments()

    def _notes(self, shipment, text):
        return shipment.message_ids.filtered(lambda m: text in (m.body or ''))

    # ── GST ──────────────────────────────────────────────────────────────

    def test_quote_shows_gst(self):
        quote = self.env['freight.quote'].create({
            'contact_name': 'Kim', 'email': 'kim@example.com', 'origin_address': 'Auckland',
            'destination_address': 'Wellington', 'origin_port_id': self.home_port.id,
            'destination_port_id': self.home_port.id, 'quoted_amount': 200.0,
        })
        self.assertFalse(quote.is_international)
        self.assertEqual((quote.amount_tax, quote.amount_total), (30.0, 230.0))
        quote.destination_port_id = self.foreign_port
        self.assertTrue(quote.is_international)
        self.assertEqual((quote.amount_tax, quote.amount_total), (0.0, 200.0))

    def test_accepting_a_quote_books_and_invoices_it(self):
        quote = self.env['freight.quote'].create({
            'contact_name': 'Kim', 'email': 'kim@example.com', 'origin_address': 'Auckland',
            'destination_address': 'Wellington', 'quoted_amount': 200.0, 'user_id': self.agent.id,
        })
        quote.action_mark_quoted()
        shipment = quote.action_portal_accept()
        self.assertEqual(shipment.state, 'booked')
        invoice = shipment.invoice_ids
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.amount_total, quote.amount_total)  # what the customer accepted
        self.assertEqual(self._mails(invoice).recipient_ids, quote.partner_id)

    def test_agent_sends_and_books_a_website_quote(self):
        # A website request has no customer yet; the agent may not create
        # contacts, yet sending the price registers the customer.
        quote = self.env['freight.quote'].create({
            'contact_name': 'Kim', 'email': 'kim@example.com', 'origin_address': 'Auckland',
            'destination_address': 'Wellington', 'quoted_amount': 200.0,
        }).with_user(self.agent)
        quote.action_mark_quoted()
        quote.action_quote_send()
        self.assertEqual(quote.partner_id.email, 'kim@example.com')
        quote.action_create_shipment()
        self.assertEqual(quote.shipment_ids.partner_id, quote.partner_id)

    def test_international_is_zero_rated(self):
        shipment = self._shipment(500.0, destination=self.foreign_port)
        shipment.action_book()
        invoice = shipment.invoice_ids
        self.assertEqual(invoice.fiscal_position_id, self.export)
        self.assertEqual(invoice.invoice_line_ids.tax_ids, self.zero)
        self.assertEqual(invoice.amount_total, 500.0)

    def test_international_needs_its_fiscal_position(self):
        self.env.company.freight_export_fiscal_position_id = False
        shipment = self._shipment(500.0, destination=self.foreign_port)
        shipment.action_book()  # the booking stands; the agent is told
        self.assertEqual(shipment.state, 'booked')
        self.assertFalse(shipment.invoice_ids)
        note = self._notes(shipment, 'No invoice was created on booking')
        self.assertIn(self.agent.partner_id, note.partner_ids)

    # ── Invoice on booking ───────────────────────────────────────────────

    def test_booking_confirms_and_emails_the_invoice(self):
        invoice = self.shipment.invoice_ids
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.amount_total, 1150.0)
        self.assertEqual(self.shipment.payment_state, 'not_paid')
        mail = self._mails(invoice)
        self.assertEqual(mail.recipient_ids, self.customer)
        self.assertIn(invoice.access_token, mail.body_html)  # "View Invoice", where they pay
        self.assertEqual(invoice.invoice_user_id, self.agent)
        self.assertEqual(mail.author_id, self.agent.partner_id)  # from the agent, not the system

    def test_agent_without_invoicing_books_and_invoices(self):
        shipment = self._shipment(100.0).with_user(self.agent)
        shipment.action_book()
        self.assertEqual(shipment.sudo().invoice_ids.state, 'posted')
        self.assertEqual(shipment.payment_state, 'not_paid')

    def test_customer_without_email(self):
        self.customer.email = False
        shipment = self._shipment(100.0)
        shipment.action_book()
        self.assertEqual(shipment.invoice_ids.state, 'posted')
        self.assertFalse(self._mails(shipment.invoice_ids))
        self.assertTrue(self._notes(shipment, 'not emailed'))

    def test_create_invoice_when_charges_come_later(self):
        shipment = self._shipment(0.0)
        shipment.action_book()
        self.assertFalse(shipment.invoice_ids)
        self.assertEqual(shipment.payment_state, 'none')  # "To Invoice"
        shipment.amount = 100.0
        action = shipment.action_create_invoice()
        self.assertEqual(action['params']['type'], 'success')
        self.assertEqual(shipment.invoice_ids.amount_total, 115.0)

    # ── Payment status ───────────────────────────────────────────────────

    def test_payment_status_and_paid_note(self):
        invoice = self.shipment.invoice_ids
        self._pay(invoice, invoice.amount_total / 2)
        self.assertEqual(self.shipment.payment_state, 'partial')
        self.assertFalse(self._notes(self.shipment, 'is paid'))
        self.assertFalse(self._receipts(invoice))
        self._pay(invoice, invoice.amount_residual)
        self.assertEqual(self.shipment.payment_state, 'paid')
        note = self._notes(self.shipment, 'is paid')
        self.assertEqual(len(note), 1)
        self.assertIn(self.agent.partner_id, note.partner_ids)  # the agent is told
        self.assertIn(invoice.name, note.body)
        receipts = self._receipts(invoice)  # and the customer thanked (the agent, following, gets a copy)
        self.assertIn(self.customer, receipts.recipient_ids)
        self.assertIn(self.shipment.tracking_number, receipts[:1].body_html)
        invoice._invoice_paid_hook()  # reported paid again (bank statement matched): once is enough
        self.assertEqual(self._receipts(invoice), receipts)

    # ── Extra charges ────────────────────────────────────────────────────

    def test_extra_charge_has_its_own_invoice(self):
        first = self.shipment.invoice_ids
        self._pay(first, first.amount_total)
        self.assertEqual(self.shipment.payment_state, 'paid')
        # The agent bills it, without Invoicing access.
        action = self.env['freight.extra.charge'].with_user(self.agent).with_context(
            default_shipment_id=self.shipment.id,
        ).create({'description': 'Storage, 3 days', 'amount': 100.0}).action_invoice()
        self.assertEqual(action['params']['type'], 'success')
        extra = self.shipment.invoice_ids - first
        self.assertEqual(extra.state, 'posted')
        self.assertEqual(extra.amount_total, 115.0)  # with the shipment's GST
        self.assertIn('Storage, 3 days', extra.invoice_line_ids.name)
        self.assertEqual(self._mails(extra, extra.name).recipient_ids, self.customer)
        self.assertEqual(self.shipment.payment_state, 'partial')
        self._pay(extra, extra.amount_total)
        self.assertEqual(self.shipment.payment_state, 'paid')
        self.assertTrue(self._receipts(extra))

    def test_reversed_invoice_is_to_invoice_again(self):
        self.shipment.invoice_ids._reverse_moves(cancel=True)
        self.assertEqual(self.shipment.payment_state, 'none')

    def test_freight_team_sees_payment_status(self):
        self.env.invalidate_all()
        values = self.shipment.with_user(self.agent).read(['payment_state', 'invoice_count', 'amount_total'])[0]
        self.assertEqual(values['payment_state'], 'not_paid')
        self.assertEqual(values['invoice_count'], 1)
        self.assertEqual(values['amount_total'], 1150.0)
