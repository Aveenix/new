from datetime import date, timedelta

from odoo import Command, fields, http
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.tests import HttpCase, new_test_user, tagged

from .test_freight_vendor_jobs import FreightVendorJobsCommon


class FreightCustomerPortalCommon(FreightVendorJobsCommon):
    """The vendors' setup, a zone not serviced, and online bookings."""

    @classmethod
    def _setup_customer_portal(cls, company):
        cls._setup_vendor_jobs(company)
        islands = cls.env['freight.zone'].create({'name': 'Islands', 'not_serviced': True})
        cls.env['freight.zone.postcode'].create({'name': '9999', 'zone_id': islands.id})
        cls.free_customer.user_id = cls.agent

    @classmethod
    def _online(cls, customer, number, legs='single', leg='empty_delivery', site=None, **job_vals):
        """A container booked online by the customer, as My Account books it."""
        return cls.env['freight.container.cycle'].sudo()._book({
            'name': number, 'cycle_type': 'export', 'legs': legs, 'partner_id': customer.id,
            'site_id': (site or customer).id, 'depot_id': cls.depot.id, 'port_id': cls.port.id,
            'container_type': '40hc', 'company_id': cls.company.id, 'user_id': customer.user_id.id,
        }, leg, job_vals, online=True)


@tagged('post_install', '-at_install')
class TestFreightOnlineBookings(FreightCustomerPortalCommon, AccountTestInvoicingCommon):
    """Online bookings accepted by themselves or by the team, rejected,
    changed and cancelled by the customer; the booking estimate; container
    cartage quotes priced from the rate card."""

    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref('aveenix_freight.group_freight_manager')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_customer_portal(cls.env.company)

    def _booking_todo(self, job):
        return job.activity_ids.filtered(
            lambda a: a.activity_type_id == self.env.ref('aveenix_freight.mail_activity_type_freight_booking'))

    def test_auto_accept_or_check(self):
        job = self._online(self.free_customer, 'CMAU8000001')
        self.assertEqual(job.state, 'booked')
        self.assertTrue(job.portal_requested_at)
        self.assertTrue(job.vendor_offered)
        self.assertFalse(self._booking_todo(job))

        # A customer we check: waits for the agent.
        self.free_customer.freight_check_bookings = True
        checked = self._online(self.free_customer, 'CMAU8000002')
        self.assertEqual(checked.state, 'draft')
        self.assertEqual(self._booking_todo(checked).user_id, self.agent)
        checked.action_book()
        self.assertFalse(self._booking_todo(checked))

        # The company accepts none by itself.
        self.free_customer.freight_check_bookings = False
        self.company.freight_auto_accept_bookings = False
        self.assertEqual(self._online(self.free_customer, 'CMAU8000003').state, 'draft')

        # No rate for its site's zone: the agent prices it first.
        self.company.freight_auto_accept_bookings = True
        island = self.env['res.partner'].create({
            'name': 'Island Yard', 'parent_id': self.free_customer.id, 'type': 'delivery', 'zip': '9999'})
        unpriced = self._online(self.free_customer, 'CMAU8000004', site=island)
        self.assertEqual(unpriced.state, 'draft')
        self.assertIn('price it first', self._booking_todo(unpriced).note)

    def test_reject_booking(self):
        self.free_customer.freight_check_bookings = True
        job = self._online(self.free_customer, 'CMAU8000001')
        with self.assertRaises(UserError):
            job._reject_booking('  ')
        job._reject_booking('We do not service that site')
        self.assertEqual(job.state, 'cancelled')
        self.assertEqual(job.cycle_id.state, 'cancelled')
        self.assertEqual(job.booking_rejection, 'We do not service that site')
        told = job.message_ids[0]
        self.assertIn(self.free_customer, told.partner_ids)
        self.assertFalse(self._booking_todo(job))
        with self.assertRaises(UserError):
            job._reject_booking('Again')

        # A second move: back to the customer to book when ready.
        self.free_customer.freight_check_bookings = False
        first = self._online(self.free_customer, 'CMAU8000002', legs='both')
        first.action_depart()
        first.action_deliver()
        self.free_customer.freight_check_bookings = True
        second = first.cycle_id._request_second_leg({'release_number': 'R-2'})
        self.assertEqual(second.state, 'draft')
        second._reject_booking('Full export: book it once the release is out')
        self.assertEqual(second.state, 'draft')
        self.assertFalse(second.portal_requested_at)
        self.assertEqual(first.cycle_id.state, 'open')
        self.assertEqual(first.cycle_id.site_state, 'packing')

    def test_customer_changes_and_cancels(self):
        job = self._online(self.free_customer, 'CMAU8000001')
        self.assertTrue(job._customer_can_change())
        changed = job._customer_update({'release_number': 'REL-9', 'weight_kg': 0.0, 'is_hazardous': False,
                                        'grid_location': 'B4'})
        self.assertEqual(set(changed), {'release_number', 'grid_location'})
        self.assertEqual(job.grid_location, 'B4')
        self.assertIn(self.agent.partner_id, job.message_ids[0].partner_ids)
        self.assertFalse(job._customer_update({'release_number': 'REL-9'}))
        job._customer_cancel()
        self.assertEqual(job.state, 'cancelled')
        self.assertEqual(job.cycle_id.state, 'cancelled')
        with self.assertRaises(UserError):
            job._customer_update({'release_number': 'REL-10'})

        # Picked up: no longer changed online.
        moving = self._online(self.free_customer, 'CMAU8000002')
        moving._vendor_take(self.vendor)
        moving._vendor_dispatch(self.driver)
        moving.action_depart()
        self.assertFalse(moving._customer_can_change())
        with self.assertRaises(UserError):
            moving._customer_cancel()

        # A second move cancelled: back to be booked when ready; its driver told.
        first = self._online(self.vendor_customer, 'CMAU8000003', legs='both')
        first.action_depart()
        first.action_deliver()
        second = first.cycle_id._request_second_leg({})
        self.assertEqual(second.state, 'booked')
        second._vendor_dispatch(self.driver)
        second._customer_cancel()
        self.assertEqual((second.state, second.driver_id, second.portal_requested_at), ('draft', self.env['res.partner'], False))
        self.assertEqual(second.cycle_id.state, 'open')
        self.assertTrue(second.message_ids.filtered(lambda m: 'Wiremu Driver had it to do' in m.body))

    def test_booking_estimate(self):
        Cycle = self.env['freight.container.cycle']

        def estimate(customer, site=None, legs='both'):
            return Cycle._booking_estimate({
                'partner_id': customer, 'company_id': self.company, 'cycle_type': 'export', 'legs': legs,
                'container_type': '40hc', 'site_id': site or customer, 'depot_id': self.depot,
                'port_id': self.port, 'weight_kg': 0.0, 'is_hazardous': False,
            }, 'empty_delivery')

        # Ours plus 10%, each move; the vendor's 80 plus its 25%.
        self.assertEqual(estimate(self.free_customer), [('empty_delivery', 110), ('full_export', 110)])
        self.assertEqual(estimate(self.vendor_customer, legs='single'), [('empty_delivery', 100)])
        island = self.env['res.partner'].new({'name': 'New site', 'zip': '9999'})
        self.assertEqual(estimate(self.free_customer, site=island), [('empty_delivery', None), ('full_export', None)])

    def _cartage_quote(self, **values):
        return self.env['freight.quote'].create({
            'contact_name': 'Tui Harbour', 'email': 'tui@harbourtraders.example.com', 'company_name': 'Harbour Traders',
            'mode': 'road', 'road_service_id': self.env.ref('aveenix_freight.road_service_fcl').id,
            'origin_address': 'Port', 'destination_address': '5 Wharf Rd', 'container_type': '40hc',
            'container_qty': 2, 'site_zip': '1061', 'company_id': self.company.id, **values,
        })

    def test_cartage_quote_priced_and_sent(self):
        quote = self._cartage_quote()
        quote._auto_price_cartage()
        # Two containers, two moves each at 110.
        self.assertEqual((quote.state, quote.quoted_amount), ('quoted', 440))
        self.assertEqual(quote.valid_until, fields.Date.context_today(quote) + timedelta(days=30))
        sent = self.env['mail.message'].search([
            ('model', '=', 'freight.quote'), ('res_id', '=', quote.id), ('message_type', '=', 'comment')])
        self.assertIn(quote.partner_id, sent.partner_ids)
        one_way = self._cartage_quote(cartage_legs='single', container_qty=1)
        one_way._auto_price_cartage()
        self.assertEqual(one_way.quoted_amount, 110)

        # Accepted: the customer gets My Account.
        quote.action_portal_accept()
        self.assertEqual(quote.state, 'won')
        self.assertTrue(quote.partner_id.user_ids._is_portal())

        # Cannot be priced: left to the team.
        for values in ({'site_zip': False}, {'site_zip': '9999'}):
            unpriced = self._cartage_quote(**values)
            unpriced._auto_price_cartage()
            self.assertEqual((unpriced.state, unpriced.quoted_amount), ('new', 0))
            self.assertIn('Not priced automatically', unpriced.message_ids[0].body)


@tagged('post_install', '-at_install')
class TestFreightCustomerPortal(FreightCustomerPortalCommon, HttpCase):
    """My Account > Containers: book with a new site and a live estimate,
    change or cancel until pickup, see why a booking was rejected and the
    months summed up."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_customer_portal(cls.env.ref('website.default_website')._aveenix_freight_company())
        contact = cls.env['res.partner'].create({'name': 'Aroha', 'parent_id': cls.free_customer.id})
        new_test_user(cls.env, 'kiwi.booker', groups='base.group_portal', partner_id=contact.id,
                      name='Aroha', tz='Pacific/Auckland')

    def _post(self, url, **data):
        response = self.url_open(url, data={'csrf_token': http.Request.csrf_token(self), **data})
        self.env.invalidate_all()
        return response

    def _booking(self, **values):
        return {
            'service': 'export_both', 'container_number': 'CMAU8100001', 'container_type': '40hc',
            'site_id': str(self.free_customer.id), 'depot_id': str(self.depot.id), 'port_id': str(self.port.id),
            **values,
        }

    def test_book_with_new_site_change_and_cancel(self):
        self.authenticate('kiwi.booker', 'kiwi.booker')
        form = self.url_open('/my/freight/containers/book').text
        for field in ('value="new"', 'name="new_site_street"', 'name="is_hazardous"', 'name="truck_direction"',
                      'name="grid_location"', 'o_freight_estimate'):
            self.assertIn(field, form)

        estimate = self.make_jsonrpc_request('/my/freight/containers/estimate', self._booking())
        self.assertEqual([move['label'] for move in estimate['moves']], ['Empty Delivery', 'Full Export'])
        self.assertIn('110.00', estimate['moves'][0]['amount'])
        self.assertFalse(self.make_jsonrpc_request(
            '/my/freight/containers/estimate', self._booking(container_type=''))['ready'])
        unpriced = self.make_jsonrpc_request('/my/freight/containers/estimate', self._booking(
            site_id='new', new_site_street='1 Shore Rd', new_site_city='Waiheke', new_site_zip='9999'))
        self.assertFalse(unpriced['moves'][0]['amount'])

        # The container type is needed; a new site's street and town too.
        self.assertIn('Choose the container type', self._post(
            '/my/freight/containers/book', **self._booking(container_type='')).text)
        self.assertIn("Enter the new site", self._post(
            '/my/freight/containers/book', **self._booking(site_id='new')).text)

        response = self._post('/my/freight/containers/book', **self._booking(
            site_id='new', new_site_name='Penrose Yard', new_site_street='12 Station Rd', new_site_city='Auckland',
            new_site_zip='1061', new_site_gate_code='4321', new_site_hs='Hi-vis on site', is_hazardous='1',
            truck_direction='reverse', grid_location='B4'))
        self.assertIn('message=booked', response.url)
        cycle = self.env['freight.container.cycle'].search([('name', '=', 'CMAU8100001')])
        site = cycle.site_id
        self.assertEqual((site.parent_id, site.type, site.freight_gate_code, site.freight_hs_instructions),
                         (self.free_customer, 'delivery', '4321', 'Hi-vis on site'))
        job = cycle.first_job_id
        # Accepted by itself, with what the customer gave.
        self.assertEqual(job.state, 'booked')
        self.assertEqual((job.is_hazardous, job.truck_direction, job.grid_location), (True, 'reverse', 'B4'))
        self.assertEqual(job.site_hs_instructions, 'Hi-vis on site')

        url = '/my/freight/containers/%s' % cycle.id
        page = self.url_open(url).text
        self.assertIn('/jobs/%s/edit' % job.id, page)
        self.assertIn('Yes, cancel this move', page)
        edit = self.url_open('%s/jobs/%s/edit' % (url, job.id)).text
        self.assertIn('value="B4"', edit)
        response = self._post('%s/jobs/%s/edit' % (url, job.id), release_number='REL-77', grid_location='',
                              pickup_datetime='2026-12-30T08:00', door_direction='rear', truck_direction='',
                              weight_kg='', last_free_day='', delivery_instructions='Call on arrival')
        self.assertIn('message=changed', response.url)
        self.assertEqual((job.release_number, job.grid_location, job.door_direction, job.truck_direction),
                         ('REL-77', False, 'rear', False))
        self.assertFalse(job.is_hazardous)
        # 08:00 in Auckland.
        self.assertEqual(fields.Datetime.to_string(job.pickup_datetime), '2026-12-29 19:00:00')

        response = self._post('%s/jobs/%s/cancel' % (url, job.id))
        self.assertIn('message=cancelled', response.url)
        self.assertEqual(cycle.state, 'cancelled')
        self.assertIn('message=locked', self.url_open('%s/jobs/%s/edit' % (url, job.id)).url)
        # Not theirs: not found.
        other = self._online(self.vendor_customer, 'CMAU8100002')
        self.assertEqual(self.url_open('/my/freight/containers/%s/jobs/%s/edit' % (other.cycle_id.id, other.id)).status_code, 404)

    def test_rejected_booking_and_summary(self):
        self.free_customer.freight_check_bookings = True
        job = self._online(self.free_customer, 'CMAU8100003')
        self.authenticate('kiwi.booker', 'kiwi.booker')
        url = '/my/freight/containers/%s' % job.cycle_id.id
        self.assertIn('Waiting for us to accept', self.url_open(url).text)
        job._reject_booking('We do not service that site')
        self.assertIn('We do not service that site', self.url_open(url).text)

        self.free_customer.freight_check_bookings = False
        done = self._online(self.free_customer, 'CMAU8100004')
        done.action_depart()
        done.action_deliver()
        page = self.url_open('/my/freight/containers').text
        self.assertIn('Your completed jobs by month', page)
        self.assertIn('110.00', page)
