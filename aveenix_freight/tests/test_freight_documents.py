from datetime import date, datetime

import lxml.html
from freezegun import freeze_time

from odoo import Command, http
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import ValidationError
from odoo.tests import HttpCase, new_test_user, tagged

from .test_freight_vendor_jobs import FreightVendorJobsCommon

# A 1x1 PNG, as the portal signature form sends a signature.
SIGNATURE = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==')


class FreightDocumentsCommon(FreightVendorJobsCommon):
    """The vendors' setup, everyone with an email address."""

    @classmethod
    def _setup_documents(cls, company):
        cls._setup_vendor_jobs(company)
        for partner, email in ((cls.vendor, 'jobs@haulage.example.com'), (cls.other_vendor, 'jobs@kings.example.com'),
                               (cls.free_customer, 'accounts@kiwi.example.com'),
                               (cls.vendor_customer, 'accounts@tasman.example.com'),
                               (cls.other_vendor_driver, 'driver@kings.example.com')):
            partner.email = email
        cls.move.freight_faf = True


@tagged('post_install', '-at_install')
class TestFreightDocuments(FreightDocumentsCommon, AccountTestInvoicingCommon):
    """The vendors' monthly self-billing bills and remittances, the proof of
    delivery, the job emails and the customers' rates and job summary."""

    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref('aveenix_freight.group_freight_manager')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_documents(cls.env.company)
        cls.env['freight.surcharge.rate'].create({'surcharge': 'faf', 'date_from': date(2026, 1, 1), 'rate': 10})

    def _emails(self, record, partner, subject=''):
        """The emails of a record to a partner (as notifications make them)."""
        return self.env['mail.mail'].search([
            ('model', '=', record._name), ('res_id', '=', record.id), ('recipient_ids', 'in', partner.ids),
            ('subject', 'ilike', subject),
        ])

    def _delivered(self, customer, number):
        job = self._job(customer, number)
        if not job.vendor_id:
            job._vendor_take(self.vendor)
        job._vendor_dispatch(self.driver)
        job._vendor_step('picked_up')
        job._vendor_step('delivered')
        return job

    def test_vendor_bill_and_remittance(self):
        job = self._delivered(self.vendor_customer, 'CMAU9000001')
        Wizard = self.env['freight.monthly.invoice']
        period = {'date_from': date(2000, 1, 1), 'date_to': date(2100, 1, 1), 'invoice_date': date(2026, 12, 31)}
        Wizard.create({**period, 'kind': 'vendor'}).action_create_invoices()
        bill = job.bill_line_ids.move_id
        self.assertEqual((bill.move_type, bill.partner_id, bill.state), ('in_invoice', self.vendor, 'draft'))
        self.assertTrue(bill.journal_id.is_self_billing)
        self.assertEqual(bill.freight_job_ids, job)
        # The vendor's price, and FAF at the same 10%.
        cartage = bill.invoice_line_ids.filtered('freight_bill_job_id')
        self.assertEqual(cartage.price_unit, 80)
        self.assertEqual(bill.invoice_line_ids.filtered('freight_surcharge').price_unit, 8)
        # Billed: not offered again; the customer is still to invoice.
        self.assertFalse(Wizard.create({**period, 'kind': 'vendor'}).job_ids)
        self.assertEqual(Wizard.create(period).job_ids, job)
        self.assertFalse(job._vendor_can_change_charges())
        html = str(self.env['ir.actions.report']._render_qweb_html('account.report_invoice', bill.ids)[0])
        self.assertIn('Job Details', html)
        self.assertIn('CMAU9000001', html)

        bill.action_freight_confirm_send()
        self.assertEqual(bill.state, 'posted')
        self.assertTrue(bill.sending_data)
        self.env['account.move.send']._generate_and_send_invoices(bill, from_cron=True)
        sent = bill.message_ids.filtered('attachment_ids')[:1]
        self.assertIn(self.vendor, sent.partner_ids)
        self.assertTrue(any(name.endswith('.pdf') for name in sent.attachment_ids.mapped('name')))

        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=bill.ids).create({})._create_payments()
        self.assertIn(bill.payment_state, ('paid', 'in_payment'))
        self.assertTrue(self._emails(bill, self.vendor, 'payment of'))

    def test_monthly_run_bills_vendors(self):
        job = self._delivered(self.vendor_customer, 'CMAU9000002')
        job.actual_delivery_datetime = datetime(2026, 12, 10, 2, 0)
        with freeze_time(datetime(2027, 1, 1, 11, 0)):
            self.env['freight.monthly.invoice'].with_user(self.env.ref('base.user_root'))._cron_invoice_last_month()
        self.assertEqual(job.bill_line_ids.move_id.partner_id, self.vendor)
        self.assertEqual(job.job_invoice_line_ids.move_id.partner_id, self.vendor_customer)

    def test_proof_of_delivery(self):
        job = self._job(self.vendor_customer, 'CMAU9000003')
        job._vendor_dispatch(self.driver)
        job._driver_step('picked_up')
        with self.assertRaises(ValidationError):
            job._driver_pod(' ', SIGNATURE)
        job._driver_pod('Hemi Walker', SIGNATURE)
        self.assertEqual((job.state, job.pod_name), ('delivered', 'Hemi Walker'))
        self.assertTrue(job.pod_signature and job.pod_signed_at)
        # Emailed to the customer with the proof of delivery.
        mail = self._emails(job, self.vendor_customer, 'delivered')
        self.assertIn('Received by Hemi Walker', mail.body_html)
        self.assertTrue(any(name.startswith('POD') for name in mail.attachment_ids.mapped('name')))
        html = str(self.env['ir.actions.report']._render_qweb_html(
            'aveenix_freight.action_report_freight_job_docket', job.ids)[0])
        self.assertIn('Proof of Delivery', html)
        self.assertIn('Hemi Walker', html)

        # Cash to collect: signed first, delivered with the cash.
        cash = self._job(self.vendor_customer, 'CMAU9000004')
        cash.cash_to_collect = 50
        cash._vendor_dispatch(self.driver)
        cash._driver_step('picked_up')
        cash._driver_pod('Hemi Walker', SIGNATURE)
        self.assertEqual(cash.state, 'in_transit')
        cash._driver_step('delivered', cash=50)
        self.assertEqual(cash.state, 'delivered')

    def test_job_emails(self):
        # The customer's vendor's job booked: the customer and the vendor.
        job = self._job(self.vendor_customer, 'CMAU9000005')
        self.assertTrue(self._emails(job, self.vendor_customer, 'booked'))
        new_job = self._emails(job, self.vendor, 'New job')
        self.assertIn('/my/freight/vendor/jobs/%s' % job.id, new_job.body_html)
        # Dispatched by the vendor: the driver, with the instructions.
        job._vendor_dispatch(self.driver, instructions='Gate 2')
        dispatched = self._emails(job, self.driver, 'Job for you')
        self.assertIn('Gate 2', dispatched.body_html)
        self.assertIn('/my/freight/jobs/%s' % job.id, dispatched.body_html)
        # Changed by the customer: the vendor and the driver, each with their page.
        job._customer_update({'release_number': 'REL-1'})
        self.assertIn('/my/freight/vendor/jobs/', self._emails(job, self.vendor, 'changed').body_html)
        self.assertIn('/my/freight/jobs/', self._emails(job, self.driver, 'changed').body_html)
        # The customer's followers are not copied on these.
        self.assertFalse(self._emails(job, self.env.user.partner_id))

        # A free customer's job: offered to every vendor; the one that takes it is not emailed again.
        free = self._job(self.free_customer, 'CMAU9000006')
        for vendor in (self.vendor, self.other_vendor):
            self.assertTrue(self._emails(free, vendor, 'Job offered'))
        free._vendor_take(self.vendor)
        self.assertFalse(self._emails(free, self.vendor, 'New job'))
        # Handed back: offered to the others, not to it.
        free._vendor_reject('No trucks')
        self.assertEqual(len(self._emails(free, self.other_vendor, 'Job offered')), 2)
        self.assertEqual(len(self._emails(free, self.vendor, 'Job offered')), 1)
        # A driver taking an offered job is not emailed.
        free._vendor_take(self.other_vendor)
        free._vendor_dispatch(self.env['res.partner'], offer=True)
        free._driver_take(self.other_vendor_driver)
        self.assertFalse(self._emails(free, self.other_vendor_driver, 'Job for you'))

    def test_customer_rates_and_summary(self):
        _master, free = self.free_customer._freight_rates(self.company)
        self.assertIn(('40FT Container Move', self.company.currency_id.symbol + '110.00'), free)
        _master, own = self.vendor_customer._freight_rates(self.company)
        # The vendor's 80 plus its 25%; the waiting time it has no price for at ours, plus 25%.
        self.assertIn(('40FT Container Move', self.company.currency_id.symbol + '100.00'), own)
        self.assertIn(('Waiting Time', self.company.currency_id.symbol + '62.50'), own)
        Report = self.env['ir.actions.report']
        html = str(Report._render_qweb_html('aveenix_freight.action_report_freight_customer_rates',
                                            self.vendor_customer.ids, data={'company_id': self.company.id})[0])
        self.assertIn('Container Rates', html)
        self.assertIn('62.50', html)

        job = self._delivered(self.vendor_customer, 'CMAU9000007')
        day = job.actual_delivery_datetime.date()
        self.assertEqual(self.vendor_customer._freight_job_summary(day.replace(day=1), day), job)
        html = str(Report._render_qweb_html('aveenix_freight.action_report_freight_job_summary',
                                            self.vendor_customer.ids,
                                            data={'date_from': day.replace(day=1).isoformat(),
                                                  'date_to': day.isoformat()})[0])
        self.assertIn('CMAU9000007', html)
        self.assertIn('1 jobs', html)
        # No customer reference: its cell is still there, the row not shifted.
        row = lxml.html.fromstring(html).xpath("//tr[td[contains(., 'CMAU9000007')]]")[0]
        self.assertEqual(len(row.xpath('td')), 7)


@tagged('post_install', '-at_install')
class TestFreightDocumentsPortal(FreightDocumentsCommon, HttpCase):
    """The driver signs the proof of delivery on the phone; the customer
    downloads it, its rates and its job summary; the vendor its rates."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_documents(cls.env.ref('website.default_website')._aveenix_freight_company())
        new_test_user(cls.env, 'pod.driver', groups='base.group_portal', partner_id=cls.driver.id,
                      name=cls.driver.name)
        contact = cls.env['res.partner'].create({'name': 'Mere', 'parent_id': cls.vendor_customer.id})
        new_test_user(cls.env, 'pod.customer', groups='base.group_portal', partner_id=contact.id)
        contact = cls.env['res.partner'].create({'name': 'Aroha', 'parent_id': cls.free_customer.id})
        new_test_user(cls.env, 'pod.other', groups='base.group_portal', partner_id=contact.id)
        office = cls.env['res.partner'].create({'name': 'Office', 'parent_id': cls.vendor.id})
        new_test_user(cls.env, 'pod.vendor', groups='base.group_portal', partner_id=office.id)

    def test_sign_and_download(self):
        job = self._job(self.vendor_customer, 'CMAU9100001')
        job._vendor_dispatch(self.driver)
        job._driver_step('picked_up')
        self.authenticate('pod.driver', 'pod.driver')
        page = self.url_open('/my/freight/jobs/%s' % job.id).text
        self.assertIn('portal.signature_form', page)
        self.assertIn('Delivered without a signature', page)
        result = self.make_jsonrpc_request('/my/freight/jobs/%s/pod' % job.id, {'name': '', 'signature': SIGNATURE})
        self.assertTrue(result['error'])
        result = self.make_jsonrpc_request('/my/freight/jobs/%s/pod' % job.id,
                                           {'name': 'Hemi Walker', 'signature': SIGNATURE})
        self.assertIn('message=delivered', result['redirect_url'])
        self.env.invalidate_all()
        self.assertEqual((job.state, job.pod_name), ('delivered', 'Hemi Walker'))

        self.authenticate('pod.customer', 'pod.customer')
        url = '/my/freight/containers/%s' % job.cycle_id.id
        self.assertIn('/jobs/%s/pod' % job.id, self.url_open(url).text)
        for path in ('%s/jobs/%s/pod' % (url, job.id), '/my/freight/containers/rates',
                     '/my/freight/containers/summary/%s/%s' % (job.actual_delivery_datetime.year,
                                                              job.actual_delivery_datetime.month)):
            response = self.url_open(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.headers['Content-Type'], 'application/pdf', path)
        self.assertEqual(self.url_open('/my/freight/containers/summary/2026/13').status_code, 404)
        # Another customer's: not found.
        self.authenticate('pod.other', 'pod.other')
        self.assertEqual(self.url_open('%s/jobs/%s/pod' % (url, job.id)).status_code, 404)
        self.assertEqual(self.url_open('/my/freight/rates/pdf').status_code, 404)

        self.authenticate('pod.vendor', 'pod.vendor')
        response = self.url_open('/my/freight/rates/pdf')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Your approved rates (PDF)', self.url_open('/my/freight/rates').text)

    def test_my_account_freight_section(self):
        """My Account: the Freight section with its cards, the customer's
        Freight Invoices (freight ones only) and the vendor's bills."""
        job = self._job(self.vendor_customer, 'CMAU9200001')
        job._vendor_dispatch(self.driver)
        job._driver_step('picked_up')
        job._driver_step('delivered')
        period = {'date_from': date(2000, 1, 1), 'date_to': date(2100, 1, 1), 'invoice_date': date(2026, 12, 31)}
        Wizard = self.env['freight.monthly.invoice']
        Wizard.create({**period, 'kind': 'customer'}).action_create_invoices()
        Wizard.create({**period, 'kind': 'vendor'}).action_create_invoices()
        (job.job_invoice_line_ids.move_id | job.bill_line_ids.move_id).action_post()
        freight_invoice = job.job_invoice_line_ids.move_id
        shop_invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.vendor_customer.id, 'company_id': self.company.id,
            'invoice_line_ids': [Command.create({'name': 'Shop item', 'quantity': 1, 'price_unit': 10})],
        })
        shop_invoice.action_post()

        def freight_links(page):
            return lxml.html.fromstring(page).xpath(
                "//div[@id='portal_aveenix_freight_category']//a[contains(@class, 'rounded')]/@href")

        self.authenticate('pod.customer', 'pod.customer')
        links = freight_links(self.url_open('/my').text)
        for url in ('/my/freight/quotes', '/my/freight/shipments', '/my/freight/containers',
                    '/my/invoices?filterby=freight'):
            self.assertIn(url, links)
        counters = self.make_jsonrpc_request('/my/counters', {'counters': ['freight_invoice_count']})
        self.assertEqual(counters['freight_invoice_count'], 1)
        page = self.url_open('/my/invoices?filterby=freight').text
        self.assertIn(freight_invoice.name, page)
        self.assertNotIn(shop_invoice.name, page)

        self.authenticate('pod.vendor', 'pod.vendor')
        links = freight_links(self.url_open('/my').text)
        for url in ('/my/freight/vendor/jobs', '/my/freight/vendor/fleet', '/my/freight/rates',
                    '/my/invoices?filterby=bills'):
            self.assertIn(url, links)
