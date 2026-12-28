from odoo import http
from odoo.exceptions import UserError
from odoo.tests import Form, HttpCase, TransactionCase, new_test_user, tagged


class FreightCartageQuoteCase:
    """A container cartage quote, as the website form leaves it with the
    road service FCL Trucks: no customer until the team acts."""

    @classmethod
    def _cartage_quote(cls, **vals):
        return cls.env['freight.quote'].create({
            'source': 'website',
            'mode': 'road',
            'road_service_id': cls.env.ref('aveenix_freight.road_service_fcl').id,
            'contact_name': 'Hana Ruru',
            'company_name': 'Harbour Traders',
            'email': 'hana@harbour.example.com',
            'origin_address': 'Metro Depot',
            'destination_address': 'Penrose, Auckland',
            'container_type': '40hc',
            'container_qty': 2,
            'quoted_amount': 123.5,
            **vals,
        })


@tagged('post_install', '-at_install')
class TestFreightQuoteCartage(FreightCartageQuoteCase, TransactionCase):
    """An accepted container cartage quote is booked container by container
    as container cartage, never as one shipment, and counts its containers."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        nz = cls.env.ref('base.nz')
        Port = cls.env['freight.port']
        cls.depot = Port.create({'name': 'Quote Depot', 'code': 'QDEPOT1', 'port_type': 'depot', 'country_id': nz.id})
        cls.port = Port.create({'name': 'Quote Port', 'code': 'QPORT1', 'port_type': 'sea', 'country_id': nz.id})
        cls.agent = new_test_user(cls.env, 'freight.quote.agent', groups='aveenix_freight.group_freight_user')

    def _cycle(self, customer, number, **vals):
        return {'name': number, 'partner_id': customer.id, 'depot_id': self.depot.id, 'port_id': self.port.id, **vals}

    def test_start_takes_the_quote(self):
        quote = self._cartage_quote(user_id=False)
        quote.with_user(self.agent).action_start()
        self.assertEqual(quote.user_id, self.agent)
        self.assertEqual(quote.state, 'in_progress')

    def test_new_container_from_the_quote(self):
        quote = self._cartage_quote(user_id=self.agent.id, state='quoted')
        self.assertTrue(quote.is_container_cartage)
        with self.assertRaises(UserError):
            quote.action_create_shipment()

        action = quote.action_new_container()
        with Form(self.env['freight.container.cycle'].with_context(action['context'])) as form:
            form.name = 'CMAU9915369'
            form.depot_id = self.depot
            form.port_id = self.port
        cycle = form.record
        customer = quote.partner_id.commercial_partner_id
        self.assertEqual(customer.name, 'Harbour Traders')
        self.assertEqual(cycle.partner_id, customer)
        self.assertEqual(cycle.site_id, customer)
        self.assertEqual(cycle.container_type, '40hc')
        self.assertEqual(cycle.user_id, self.agent)
        self.assertEqual(cycle.quote_id, quote)
        # The first container wins the quote; still no shipment of its own.
        self.assertEqual(quote.state, 'won')
        self.assertEqual(quote.cycle_count, 1)
        self.assertFalse(quote.shipment_ids)
        cycle.action_create_first_job()
        self.assertEqual(cycle.first_job_id.container_leg, 'empty_delivery')

    def test_shipment_quotes_unchanged(self):
        quote = self._cartage_quote(road_service_id=self.env.ref('aveenix_freight.road_service_lcl').id,
                                    state='quoted')
        self.assertFalse(quote.is_container_cartage)
        with self.assertRaises(UserError):
            quote.action_new_container()
        quote.action_create_shipment()
        self.assertEqual(quote.state, 'won')
        self.assertTrue(quote.shipment_ids)

    def test_containers_booked_later_count_on_the_quote(self):
        """However a container is booked later (My Account, Excel import),
        it counts on the customer's oldest accepted quote with containers
        left, up to the containers quoted."""
        old = self._cartage_quote(state='won')
        customer = old._find_or_create_partner().commercial_partner_id
        # Booked as a shipment before cartage quotes were booked by container.
        shipped = self._cartage_quote(state='won', partner_id=customer.id)
        self.env['freight.shipment'].create({
            'partner_id': customer.id, 'quote_id': shipped.id, 'mode': 'road',
            'origin_address': 'Metro Depot', 'destination_address': 'Penrose'})
        new = self._cartage_quote(state='won', container_qty=1, partner_id=customer.id)
        other = self.env['res.partner'].create({'name': 'Other Customer'})
        Cycle = self.env['freight.container.cycle']

        cycles = Cycle.create([
            self._cycle(customer, 'CMAU9915369'),
            self._cycle(customer, 'MSCU1234565'),
            self._cycle(customer, 'TGHU2345671'),
            self._cycle(other, 'TCLU3456782'),
        ])
        self.assertEqual(cycles.mapped('quote_id'), old | new)
        self.assertEqual(cycles[:2].quote_id, old)
        self.assertEqual(cycles[2].quote_id, new)
        self.assertFalse(cycles[3].quote_id)
        self.assertEqual((old.cycle_count, new.cycle_count), (2, 1))

        # Both quotes are used up; a cancelled container frees its place.
        extra = Cycle.create(self._cycle(customer, 'BMOU4567893'))
        self.assertFalse(extra.quote_id)
        cycles[0].action_cancel()
        self.assertEqual(old.cycle_count, 1)
        again = Cycle.create(self._cycle(customer, 'CAIU5678904'))
        self.assertEqual(again.quote_id, old)


@tagged('post_install', '-at_install')
class TestFreightQuoteCartagePortal(FreightCartageQuoteCase, HttpCase):
    """The customer accepts a container cartage quote from the emailed link:
    no shipment is booked or invoiced, they are told to book each container,
    and the agent is asked to set them up."""

    def test_guest_accepts_container_cartage(self):
        agent = new_test_user(self.env, 'freight.cartage.agent', groups='aveenix_freight.group_freight_user')
        quote = self._cartage_quote(user_id=agent.id, state='quoted')
        action = quote.action_quote_send()
        composer = self.env['mail.compose.message'].with_context(action['context']).create({})
        composer.with_context(mail_notify_force_send=False)._action_send_mail()
        mail = self.env['mail.mail'].search([
            ('model', '=', 'freight.quote'), ('res_id', '=', quote.id), ('recipient_ids', 'in', quote.partner_id.ids),
        ])
        self.assertIn('book each container', mail.body_html)

        self.authenticate(None, None)
        page = self.url_open(quote.get_portal_url())
        self.assertIn('Accepting confirms our price', page.text)
        self.assertNotIn('Accept and book', page.text)

        res = self.url_open('/my/freight/quotes/%s/accept' % quote.id, data={
            'csrf_token': http.Request.csrf_token(self),
            'access_token': quote.access_token,
        })
        self.assertEqual(res.status_code, 200)
        self.assertEqual(quote.state, 'won')
        self.assertFalse(quote.shipment_ids)
        self.assertIn('Thank you for accepting our quote', res.text)
        self.assertIn('We have emailed you a link to set up My Account', res.text)
        self.assertIn('Containers booked: 0 of 2', res.text)
        # The customer gets My Account at once; the agent is told, with no to-do.
        self.assertTrue(quote.partner_id.user_ids._is_portal())
        self.assertFalse(quote.activity_ids)
        told = quote.message_ids.filtered(lambda m: agent.partner_id in m.partner_ids)
        self.assertIn('they book their containers from My Account', told.body)
