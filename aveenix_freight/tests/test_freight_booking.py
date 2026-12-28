import base64
import io
from datetime import date, datetime

import lxml.html
import openpyxl

from odoo import http
from odoo.exceptions import UserError, ValidationError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged


def portal_card_shown(html, url):
    """Whether My Account shows the card that links to url (a hidden card has d-none)."""
    card = lxml.html.fromstring(html).xpath(
        "//div[contains(@class, 'o_portal_index_card')][.//a[@href='%s']]" % url)
    return bool(card) and 'd-none' not in card[0].get('class').split()


class FreightBookingCommon:
    """A customer company with a site and a freight agent, a depot and a port."""

    @classmethod
    def _setup_booking(cls):
        country = cls.env.company.account_fiscal_country_id
        Port = cls.env['freight.port']
        cls.depot = Port.create({'name': 'Metro Depot', 'code': 'BDEPOT', 'port_type': 'depot',
                                 'country_id': country.id})
        cls.port = Port.create({'name': 'City Port', 'code': 'BPORT', 'port_type': 'sea', 'country_id': country.id})
        cls.agent = new_test_user(cls.env, 'freight.agent', groups='aveenix_freight.group_freight_user')
        Partner = cls.env['res.partner']
        cls.kiwi = Partner.create({'name': 'Kiwi Exports', 'is_company': True, 'user_id': cls.agent.id})
        cls.site = Partner.create({
            'name': 'Penrose Yard', 'parent_id': cls.kiwi.id, 'type': 'delivery', 'street': '12 Station Rd',
        })
        cls.other = Partner.create({'name': 'Tasman Timber', 'is_company': True})


@tagged('post_install', '-at_install')
class TestFreightPortalBooking(FreightBookingCommon, HttpCase):
    """Customers book container jobs from My Account: a new container, then
    its second move when it is ready; the team confirms them."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_booking()
        contact = cls.env['res.partner'].create({'name': 'Aroha', 'parent_id': cls.kiwi.id})
        new_test_user(cls.env, 'kiwi.portal', groups='base.group_portal', partner_id=contact.id,
                      tz='Pacific/Auckland')
        contact = cls.env['res.partner'].create({'name': 'Tama', 'parent_id': cls.other.id})
        new_test_user(cls.env, 'tasman.portal', groups='base.group_portal', partner_id=contact.id)

    def _post(self, url, **data):
        response = self.url_open(url, data={'csrf_token': http.Request.csrf_token(self), **data})
        self.env.invalidate_all()
        return response

    def _book(self, **values):
        return self._post('/my/freight/containers/book', **{
            'service': 'export_both', 'container_number': 'cmau 991536-9', 'container_type': '40hc',
            'site_id': self.site.id, 'depot_id': self.depot.id, 'port_id': self.port.id,
            'customer_ref': 'PO-9', 'pickup_datetime': '2026-12-16T08:00', 'release_number': 'REL-1',
            'weight_kg': '3800', **values,
        })

    def test_book_a_container(self):
        self.authenticate('kiwi.portal', 'kiwi.portal')
        # Before any container: My Account still leads to the booking.
        self.assertTrue(portal_card_shown(self.url_open('/my').text, '/my/freight/containers'))
        self.assertIn('Book a container job', self.url_open('/my/freight/containers/book').text)
        response = self._book()
        cycle = self.env['freight.container.cycle'].search([('name', '=', 'CMAU9915369')])
        self.assertTrue(response.url.endswith('/my/freight/containers/%s?message=requested' % cycle.id))
        self.assertRecordValues(cycle, [{
            'cycle_type': 'export', 'legs': 'both', 'partner_id': self.kiwi.id, 'site_id': self.site.id,
            'customer_ref': 'PO-9', 'user_id': self.agent.id, 'state': 'open',
        }])
        job = cycle.first_job_id
        self.assertEqual(job.state, 'draft')
        self.assertTrue(job.portal_requested_at)
        self.assertEqual(job.release_number, 'REL-1')
        self.assertEqual(job.weight_kg, 3800)
        # 08:00 in Auckland (NZDT).
        self.assertEqual(job.pickup_datetime, datetime(2026, 12, 15, 19, 0))
        self.assertEqual(job.activity_ids.user_id, self.agent)
        self.assertIn('Thank you', response.text)

        # The same container again, or a number that is not one: refused.
        self.assertIn('already on an open cycle', self._book().text)
        self.assertIn('is not a container number', self._book(container_number='CMA123').text)
        self.assertEqual(self.env['freight.container.cycle'].search_count([('partner_id', '=', self.kiwi.id)]), 1)

        # Another customer does not see it.
        self.authenticate('tasman.portal', 'tasman.portal')
        self.assertEqual(self.url_open('/my/freight/containers/%s' % cycle.id).status_code, 404)
        self.assertNotIn('CMAU9915369', self.url_open('/my/freight/containers').text)

    def test_book_the_second_move(self):
        self.authenticate('kiwi.portal', 'kiwi.portal')
        self._book()
        cycle = self.env['freight.container.cycle'].search([('name', '=', 'CMAU9915369')])
        page = '/my/freight/containers/%s' % cycle.id
        self.assertNotIn('book_second', self.url_open(page).text)
        empty = cycle.first_job_id
        empty.action_book()
        empty.action_depart()
        empty.action_deliver()
        html = self.url_open(page).text
        self.assertIn('book_second', html)
        self.assertIn('Book the full export', html)
        self.assertIn('Empty Delivery', html)

        self._post(page + '/book_second', pickup_datetime='2026-12-20T13:30', seal_number='SEAL-7')
        full = cycle.second_job_id
        self.assertEqual(cycle.site_state, 'fcl_ready')
        self.assertTrue(full.portal_requested_at)
        self.assertEqual(full.seal_number, 'SEAL-7')
        self.assertEqual(full.state, 'draft')
        # Booked once: the form is gone, a second post changes nothing.
        self.assertNotIn('book_second', self.url_open(page).text)
        response = self._post(page + '/book_second', seal_number='SEAL-8')
        self.assertIn('message=closed', response.url)
        self.assertEqual(full.seal_number, 'SEAL-7')


@tagged('post_install', '-at_install')
class TestFreightBranchBooking(FreightBookingCommon, HttpCase):
    """The website is Aveenix Global's, its freight Aveenix Freight's (a
    branch): what customers book online is the branch's."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_booking()
        website = cls.env['website'].get_current_website()
        cls.branch = cls.env['res.company'].create({
            'name': 'Aveenix Freight', 'parent_id': website.company_id.id,
            'country_id': website.company_id.account_fiscal_country_id.id,
        })
        website.aveenix_freight_company_id = cls.branch
        contact = cls.env['res.partner'].create({'name': 'Aroha', 'parent_id': cls.kiwi.id})
        new_test_user(cls.env, 'kiwi.branch', groups='base.group_portal', partner_id=contact.id)

    def test_booked_with_the_branch(self):
        self.authenticate('kiwi.branch', 'kiwi.branch')
        self.url_open('/my/freight/containers/book', data={
            'csrf_token': http.Request.csrf_token(self), 'service': 'export_both',
            'container_number': 'CMAU9915369', 'container_type': '40hc', 'site_id': self.site.id,
            'depot_id': self.depot.id, 'port_id': self.port.id,
        })
        self.env.invalidate_all()
        cycle = self.env['freight.container.cycle'].search([('name', '=', 'CMAU9915369')])
        self.assertEqual(cycle.company_id, self.branch)
        self.assertEqual(cycle.port_id, self.port)
        self.assertEqual(cycle.first_job_id.company_id, self.branch)
        self.assertTrue(cycle.first_job_id.name.startswith('AVS/'), 'numbered in the branch too')

        self.env['ir.config_parameter'].set_param('aveenix_website.recaptcha_v2_enabled', 'False')
        self.url_open('/freight/quote', data={
            'csrf_token': http.Request.csrf_token(self), 'mode': 'air', 'contact_name': 'Aroha',
            'email': 'aroha@example.com', 'origin_address': 'Auckland', 'destination_address': 'Sydney',
            'commodity': 'Branch test cargo',
        })
        quote = self.env['freight.quote'].search([('commodity', '=', 'Branch test cargo')])
        self.assertEqual(quote.company_id, self.branch)
        self.assertTrue(quote.name.startswith('AVQ/'))

    def test_freight_company_of_the_group(self):
        website = self.env['website'].get_current_website()
        stranger = self.env['res.company'].create({'name': 'Another Group'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            website.aveenix_freight_company_id = stranger


@tagged('post_install', '-at_install')
class TestFreightJobImport(FreightBookingCommon, TransactionCase):
    """Container jobs imported from Excel: all rows, or none."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_booking()
        cls.env.user.tz = 'Pacific/Auckland'

    def _import(self, rows, **values):
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(['Customer', 'Cycle', 'Legs', 'Job Type', 'container number', 'Container Type',
                      'Customer Site', 'Port', 'Depot', 'Customer Reference', 'Pickup Date / Time',
                      'De-Hire Date', 'Release #', 'Weight (kg)', 'Unknown column'])
        for row in rows:
            sheet.append(row)
        output = io.BytesIO()
        workbook.save(output)
        wizard = self.env['freight.job.import'].create({
            'file': base64.b64encode(output.getvalue()), 'filename': 'jobs.xlsx', **values,
        })
        return wizard.action_import()

    def test_import(self):
        action = self._import([
            ['Kiwi Exports', 'Export', 'Both', '', 'cmau9915369', "40' High Cube", 'penrose yard', 'BPORT',
             'Metro Depot', 'PO-1', '16/12/2026 08:00', None, 'REL-1', 3800, 'x'],
            [],
            ['kiwi exports', 'import', 'Single', 'Empty Return', 'MSCU2222222', '20GP', None, None, 'BDEPOT',
             None, None, date(2026, 12, 20), None, None, None],
        ], confirm_bookings=True)
        jobs = self.env['freight.shipment'].search(action['domain'])
        self.assertEqual(len(jobs), 2)
        export = jobs.filtered(lambda job: job.container_number == 'CMAU9915369')
        self.assertRecordValues(export, [{
            'container_leg': 'empty_delivery', 'state': 'booked', 'site_id': self.site.id,
            'release_number': 'REL-1', 'weight_kg': 3800, 'pickup_datetime': datetime(2026, 12, 15, 19, 0),
            'origin_port_id': self.depot.id, 'customer_ref': 'PO-1',
        }])
        self.assertEqual(export.cycle_id.container_type, '40hc')
        self.assertEqual(export.cycle_id.port_id, self.port)
        empty = jobs - export
        self.assertRecordValues(empty, [{
            'container_leg': 'empty_return', 'state': 'booked', 'last_free_day': date(2026, 12, 20),
        }])
        self.assertEqual(empty.cycle_id.legs, 'single')
        # No site given: the customer's delivery address.
        self.assertEqual(empty.cycle_id.site_id, self.site)

    def test_nothing_imported_on_errors(self):
        # The error rolls the whole import back, as the request's would.
        with self.assertRaises(UserError) as error, self.env.cr.savepoint():
            self._import([
                ['Kiwi Exports', 'Export', None, None, 'CMAU9915369', None, None, None, None],
                ['Nobody Ltd', 'Export', None, None, 'CMAU1111111', None, None, None, None],
                ['Kiwi Exports', 'Export', None, None, 'CMA123', None, None, None, None],
                ['Kiwi Exports', 'Sideways', None, None, 'CMAU2222222', None, None, None, None],
                ['Kiwi Exports', 'Export', None, None, 'CMAU9915369', None, None, None, None],
                ['Kiwi Export', 'Export', None, None, 'CMAU3333333', None, None, None, None],
            ])
        message = error.exception.args[0]
        for row in ('Row 3', 'Row 4', 'Row 5', 'Row 6', 'Row 7'):
            self.assertIn(row, message)
        # A near name is not taken, but shown.
        self.assertIn('Customer "Kiwi Export" is not found. Did you mean "Kiwi Exports"?', message)
        self.assertIn('Row 3: Customer "Nobody Ltd" is not found.\nRow 4', message)
        self.assertNotIn('Row 2', message)
        self.assertIn('already on an open cycle', message)
        self.env.invalidate_all()
        self.assertFalse(self.env['freight.container.cycle'].search([('partner_id', '=', self.kiwi.id)]))

    def test_template_has_the_columns(self):
        content = self.env['freight.job.import']._template_xlsx()
        header = next(openpyxl.load_workbook(io.BytesIO(content)).active.iter_rows(values_only=True))
        self.assertEqual(header[:5], ('Customer', 'Cycle', 'Legs', 'Job Type', 'Container Number'))
        with self.assertRaises(UserError):
            self.env['freight.job.import'].create({'file': base64.b64encode(b'not an excel file')}).action_import()
