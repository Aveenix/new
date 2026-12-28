import base64
import io
from datetime import date, datetime

import openpyxl
from freezegun import freeze_time

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import Form, tagged
from odoo.tools import format_date


@tagged('post_install', '-at_install')
class TestFreightMonthlyInvoice(AccountTestInvoicingCommon):
    """The monthly container invoice: the jobs delivered in a period, one
    invoice per customer, FAF and congestion on the truck movements at the
    rates of the invoice date, and the Job Details report."""

    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref('aveenix_freight.group_freight_manager')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ref = cls.env.ref
        cls.env.user.tz = 'Pacific/Auckland'
        gst = cls.env['account.tax'].create({'name': 'GST 15%', 'amount': 15, 'type_tax_use': 'sale'})
        no_gst = cls.env['account.tax'].create({'name': 'No GST', 'amount': 0, 'type_tax_use': 'sale'})
        cls.cartage = ref('aveenix_freight.product_freight_cartage')
        cls.futile_trip = ref('aveenix_freight.product_freight_futile_trip')
        cls.faf = ref('aveenix_freight.product_freight_faf')
        cls.congestion = ref('aveenix_freight.product_freight_congestion')
        for product in cls.cartage | cls.futile_trip | cls.faf | cls.congestion:
            product.taxes_id = [Command.set(gst.ids)]
        # Congestion on the moves only, FAF on the futile trip too.
        cls.futile_trip.freight_congestion = False

        country = cls.env.company.account_fiscal_country_id
        Port = cls.env['freight.port']
        cls.depot = Port.create({
            'name': 'Metro Depot', 'code': 'MDEPOT', 'port_type': 'depot', 'country_id': country.id})
        cls.port = Port.create({'name': 'City Port', 'code': 'MPORT', 'port_type': 'sea', 'country_id': country.id})
        # An admin fee: no FAF or congestion on it.
        vbs_fee = cls.env['product.product'].create({
            'name': 'VBS Fee', 'type': 'service', 'freight_charge_type': 'booking_fee',
            'freight_port_ids': [Command.set(cls.depot.ids)], 'taxes_id': [Command.set(no_gst.ids)],
        })
        cls.env['freight.rate.card'].create({
            'name': 'Standard', 'is_default': True,
            'line_ids': [
                Command.create({'product_id': cls.cartage.id, 'price_20': 100, 'price_40': 100}),
                Command.create({'product_id': cls.futile_trip.id, 'price_20': 125, 'price_40': 125}),
                Command.create({'product_id': vbs_fee.id, 'price_20': 28.5, 'price_40': 28.5}),
            ],
        })
        Rate = cls.env['freight.surcharge.rate']
        Rate.create([
            {'surcharge': 'faf', 'date_from': date(2026, 9, 1), 'rate': 25.5},
            {'surcharge': 'faf', 'date_from': date(2026, 12, 1), 'rate': 30},
            {'surcharge': 'congestion', 'date_from': date(2026, 11, 1), 'rate': 10},
        ])
        Partner = cls.env['res.partner']
        cls.kiwi, cls.tasman = Partner.create([
            {'name': 'Kiwi Exports', 'is_company': True},
            {'name': 'Tasman Timber', 'is_company': True},
        ])
        cls.driver = Partner.create({'name': 'Sam Taylor', 'freight_driver': True})

    def _job(self, customer, number, delivered=None, extra=None):
        """An empty delivery to the customer, delivered at that time (UTC)."""
        cycle = self.env['freight.container.cycle'].create({
            'name': number, 'cycle_type': 'export', 'partner_id': customer.id, 'site_id': customer.id,
            'depot_id': self.depot.id, 'port_id': self.port.id, 'container_type': '40hc',
            'customer_ref': 'PO-%s' % number[-3:],
        })
        cycle.action_create_first_job()
        job = cycle.first_job_id
        if extra:
            job.charge_line_ids = [Command.create({'product_id': extra.id})]
        job.write({'driver_id': self.driver.id, 'release_number': 'REL-%s' % number[-3:]})
        job.action_book()
        if delivered:
            job.action_depart()
            job.actual_delivery_datetime = delivered
            job.action_deliver()
        return job

    def _wizard(self, **values):
        return self.env['freight.monthly.invoice'].create({
            'date_from': date(2026, 12, 1), 'date_to': date(2026, 12, 31), 'invoice_date': date(2026, 12, 31),
            **values,
        })

    def _invoice(self, *jobs):
        self._wizard().action_create_invoices()
        return jobs[0].job_invoice_line_ids.move_id

    def _surcharges(self, invoice):
        """{product: price} of the invoice's FAF and congestion lines."""
        return {line.product_id: line.price_unit
                for line in invoice.invoice_line_ids.filtered(lambda line: line.display_type == 'product')
                if line.freight_surcharge}

    def test_one_invoice_per_customer(self):
        # 1 Dec 01:00 in Auckland: December's.
        kiwi_1 = self._job(self.kiwi, 'CMAU1000001', datetime(2026, 11, 30, 12, 0))
        kiwi_2 = self._job(self.kiwi, 'CMAU1000002', datetime(2026, 12, 10, 2, 0), extra=self.futile_trip)
        tasman = self._job(self.tasman, 'CMAU1000003', datetime(2026, 12, 5, 2, 0))
        # November's (30 Nov 11:00 in Auckland), and one not delivered yet.
        self._job(self.kiwi, 'CMAU1000004', datetime(2026, 11, 29, 22, 0))
        self._job(self.kiwi, 'CMAU1000005')
        self.assertEqual(self._wizard().job_ids, kiwi_1 | kiwi_2 | tasman)
        self.assertEqual(self._wizard(partner_ids=self.tasman.ids).job_ids, tasman)

        self._wizard().action_create_invoices()
        invoice = kiwi_1.job_invoice_line_ids.move_id
        self.assertEqual(kiwi_2.job_invoice_line_ids.move_id, invoice)
        self.assertNotEqual(tasman.job_invoice_line_ids.move_id, invoice)
        self.assertEqual(invoice.partner_id, self.kiwi)
        self.assertEqual(invoice.state, 'draft')
        self.assertEqual(invoice.freight_job_ids, kiwi_1 | kiwi_2)
        lines = invoice.invoice_line_ids
        self.assertFalse(lines.filtered(lambda line: line.display_type != 'product'))
        # The jobs' charges in delivery order, then FAF and congestion.
        self.assertEqual(lines.freight_job_id, kiwi_1 | kiwi_2)
        self.assertEqual(lines[0].freight_job_id, kiwi_1)
        self.assertEqual(lines[-2:].mapped('freight_surcharge'), [True, True])
        # The PDF's job details show each line's date (in Auckland), job and container.
        self.assertEqual(lines[0]._freight_job_columns(),
                         (format_date(self.env, date(2026, 12, 1)), kiwi_1.name, 'CMAU1000001'))
        html = str(self.env['ir.actions.report']._render_qweb_html('account.report_invoice', invoice.ids)[0])
        self.assertIn('Job Details', html)
        self.assertIn('Container #', html)
        self.assertIn('CMAU1000002', html)
        # FAF on 100 + 100 + 125 (the futile trip), congestion on the 2 moves; not on the 2 VBS fees.
        self.assertEqual(self._surcharges(invoice), {self.faf: 97.5, self.congestion: 20.0})
        self.assertAlmostEqual(invoice.amount_untaxed, 100 + 28.5 + 100 + 28.5 + 125 + 97.5 + 20)
        # 15% GST, rounded line by line.
        self.assertAlmostEqual(invoice.amount_tax, (100 + 100 + 125 + 97.5 + 20) * 0.15, delta=0.02)

        # Invoiced jobs are not offered again; posted, the job shows it.
        self.assertFalse(self._wizard().job_ids)
        invoice.action_post()
        self.assertEqual(kiwi_1.payment_state, 'not_paid')
        self.assertEqual(kiwi_1.invoice_count, 1)
        # A cancelled invoice gives its jobs back.
        tasman.job_invoice_line_ids.move_id.button_cancel()
        self.assertEqual(self._wizard().job_ids, tasman)

    def test_summary_invoice(self):
        """The PDF sums each charge up, the job details follow."""
        first = self._job(self.kiwi, 'CMAU1000001', datetime(2026, 12, 2, 2, 0))
        second = self._job(self.kiwi, 'CMAU1000002', datetime(2026, 12, 3, 2, 0), extra=self.futile_trip)
        invoice = self._invoice(first, second)
        invoice.invoice_line_ids = [Command.create({'display_type': 'line_note', 'name': 'Thank you', 'sequence': 999999})]
        rows = invoice._freight_summary_lines()
        products = [row for row in rows if row['display_type'] == 'product']
        cartage_name = first.charge_line_ids.filtered(lambda charge: charge.product_id == self.cartage).name
        cartage = next(row for row in products if row['name'] == cartage_name)
        self.assertEqual((cartage['quantity'], cartage['price_unit'], cartage['price_subtotal']), (2, 100, 200))
        self.assertEqual(cartage['taxes'], 'GST 15%')
        # Cartage, VBS fee (2 each), the futile trip, then FAF and congestion: one row each.
        self.assertEqual([row['quantity'] for row in products], [2, 2, 1, 1, 1])
        self.assertTrue(products[-2]['name'].startswith(self.faf.name))
        self.assertAlmostEqual(sum(row['price_subtotal'] for row in products), invoice.amount_untaxed)
        self.assertEqual(rows[-1], {'display_type': 'line_note', 'name': 'Thank you'})
        details = invoice._freight_detail_rows()
        self.assertEqual(len(details), len(first.charge_line_ids) + len(second.charge_line_ids))
        self.assertEqual(details[0][0][1:], (first.name, 'CMAU1000001'))
        self.assertEqual(details[-1][0][2], 'CMAU1000002')
        html = str(self.env['ir.actions.report']._render_qweb_html('account.report_invoice', invoice.ids)[0])
        # Once in the summary, once per job in the details.
        self.assertEqual(html.count(cartage_name), 3)
        self.assertIn('2 container jobs', html)

    def test_monthly_run(self):
        """On the 1st the system drafts the month before's invoices, with
        a to-do for whoever checks and sends each."""
        ref = self.env.ref
        self.env.company.tz = 'Pacific/Auckland'
        salesperson = self.env['res.users'].create({
            'name': 'Mere Sales', 'login': 'freight_salesperson',
            'group_ids': [Command.set((ref('aveenix_freight.group_freight_user')
                                       | ref('account.group_account_invoice')).ids)],
        })
        self.kiwi.user_id = salesperson
        # 31 Dec 23:00 in Auckland, and a November job never invoiced.
        december = self._job(self.kiwi, 'CMAU1000001', datetime(2026, 12, 31, 10, 0))
        november = self._job(self.kiwi, 'CMAU1000002', datetime(2026, 11, 20, 2, 0))
        # 1 Jan 01:00 in Auckland: January's.
        january = self._job(self.kiwi, 'CMAU1000003', datetime(2026, 12, 31, 12, 0))
        tasman = self._job(self.tasman, 'CMAU1000004', datetime(2026, 12, 15, 2, 0))
        monthly_run = self.env['freight.monthly.invoice'].with_user(ref('base.user_root'))._cron_invoice_last_month
        # 1 Jan 11:00 UTC: 2 Jan in Auckland, the cron's time.
        with freeze_time(datetime(2027, 1, 1, 11, 0)):
            monthly_run()
        invoice = december.job_invoice_line_ids.move_id
        self.assertEqual(invoice.freight_job_ids, november | december)
        self.assertFalse(january.job_invoice_line_ids)
        self.assertEqual(invoice.state, 'draft')
        self.assertEqual(invoice.invoice_date, date(2026, 12, 31))
        self.assertIn(format_date(self.env, date(2026, 11, 20)), str(invoice.narration))
        self.assertEqual(invoice.invoice_user_id, salesperson)
        self.assertEqual(self._surcharges(invoice), {self.faf: 60.0, self.congestion: 20.0})
        self.assertEqual(invoice.activity_ids.activity_type_id,
                         ref('aveenix_freight.mail_activity_type_freight_invoice_check'))
        self.assertEqual(invoice.activity_ids.user_id, salesperson)
        # No salesperson: the job's agent, not OdooBot.
        tasman_invoice = tasman.job_invoice_line_ids.move_id
        self.assertEqual(tasman_invoice.invoice_user_id, self.env.user)
        self.assertEqual(tasman_invoice.activity_ids.user_id, self.env.user)
        # Run again: nothing new.
        with freeze_time(datetime(2027, 1, 1, 12, 0)):
            monthly_run()
        self.assertEqual(self.env['account.move'].search_count([('line_ids.freight_job_id', '!=', False)]), 2)

    def test_confirm_and_send(self):
        self.kiwi.email = 'accounts@kiwi.example.com'
        kiwi_job = self._job(self.kiwi, 'CMAU1000001', datetime(2026, 12, 2, 2, 0))
        tasman_job = self._job(self.tasman, 'CMAU1000002', datetime(2026, 12, 3, 2, 0))
        self._wizard().action_create_invoices()
        kiwi_invoice = kiwi_job.job_invoice_line_ids.move_id
        tasman_invoice = tasman_job.job_invoice_line_ids.move_id
        kiwi_invoice.activity_schedule('aveenix_freight.mail_activity_type_freight_invoice_check',
                                       user_id=self.env.user.id)
        action = (kiwi_invoice | tasman_invoice).action_freight_confirm_send()
        self.assertEqual((kiwi_invoice | tasman_invoice).mapped('state'), ['posted', 'posted'])
        self.assertFalse(kiwi_invoice.activity_ids)
        # Tasman has no email address: confirmed, not sent, and said so.
        self.assertTrue(kiwi_invoice.sending_data)
        self.assertFalse(tasman_invoice.sending_data)
        self.assertEqual(action['params']['type'], 'warning')
        self.assertIn(tasman_invoice.name, action['params']['message'])

        details = kiwi_invoice.freight_job_details_id
        self.assertEqual(details.name, 'Job Details %s.xlsx' % kiwi_invoice.name.replace('/', '-'))
        sheet = openpyxl.load_workbook(io.BytesIO(details.raw)).active
        self.assertIn('CMAU1000001', [cell for row in sheet.iter_rows(values_only=True) for cell in row])
        self.assertIn(details, self.env['account.move.send']._get_invoice_extra_attachments(kiwi_invoice))
        # What the background sending does: the email has the PDF and the Excel.
        self.env['account.move.send']._generate_and_send_invoices(kiwi_invoice, from_cron=True)
        self.assertFalse(kiwi_invoice.sending_data)
        sent = kiwi_invoice.message_ids.filtered('attachment_ids')[:1]
        self.assertIn(details.name, sent.attachment_ids.mapped('name'))
        self.assertTrue(any(name.endswith('.pdf') for name in sent.attachment_ids.mapped('name')))
        # Reset and confirmed again: the Excel is made again, not doubled.
        kiwi_invoice.button_draft()
        kiwi_invoice.action_post()
        self.assertNotEqual(kiwi_invoice.freight_job_details_id, details)
        self.assertFalse(details.exists())

    def test_invoice_form_without_freight_access(self):
        """An accountant who does not work in Freight opens and saves invoices,
        monthly container invoices too."""
        job = self._job(self.kiwi, 'CMAU1000001', datetime(2026, 12, 2, 2, 0))
        invoice = self._invoice(job)
        accountant = self.env['res.users'].create({
            'name': 'Accountant', 'login': 'freight_accountant',
            'group_ids': [Command.set(self.env.ref('account.group_account_invoice').ids)],
        })
        with Form(invoice.with_user(accountant)) as form:
            form.narration = 'Checked'
        self.assertTrue(invoice.with_user(accountant).freight_has_jobs)
        with Form(self.env['account.move'].with_user(accountant).with_context(default_move_type='out_invoice')) as form:
            form.partner_id = self.tasman
            with form.invoice_line_ids.new() as line:
                line.name = 'Consulting'
                line.price_unit = 10

    def test_surcharges_follow_invoice_date(self):
        job = self._job(self.kiwi, 'CMAU1000001', datetime(2026, 12, 2, 2, 0))
        invoice = self._invoice(job)
        self.assertEqual(self._surcharges(invoice), {self.faf: 30.0, self.congestion: 10.0})
        invoice.invoice_date = date(2026, 11, 15)
        invoice.action_freight_update_surcharges()
        self.assertEqual(self._surcharges(invoice), {self.faf: 25.5, self.congestion: 10.0})
        # Before any congestion rate: none charged.
        invoice.invoice_date = date(2026, 10, 15)
        invoice.action_freight_update_surcharges()
        self.assertEqual(self._surcharges(invoice), {self.faf: 25.5})
        self.assertEqual(len(invoice.invoice_line_ids.filtered('freight_surcharge')), 1)

    def test_job_details_from_jobs(self):
        """Job Details (Excel) of the jobs selected in a list, before they
        are invoiced: delivered or still to do."""
        done = self._job(self.kiwi, 'CMAU1000001', datetime(2026, 12, 2, 2, 0))
        planned = self._job(self.kiwi, 'CMAU1000002')
        jobs = done | planned
        action = jobs.action_job_details_xlsx()
        self.assertEqual(action['target'], 'download')
        report = self.env['freight.job.details'].browse(int(action['url'].split('/')[4]))
        sheet = openpyxl.load_workbook(io.BytesIO(base64.b64decode(report.file))).active
        rows = list(sheet.iter_rows(values_only=True))
        self.assertEqual(rows[0][0], 'Container Jobs (2)')
        self.assertEqual(rows[1][0], 'Kiwi Exports')
        header = rows[5]
        charges = [row for row in rows[6:] if row[1]]
        self.assertEqual({row[header.index('Container #')] for row in charges}, {'CMAU1000001', 'CMAU1000002'})
        self.assertEqual(len(charges), len(jobs.charge_line_ids))
        self.assertAlmostEqual(rows[-1][-1], sum(jobs.mapped('amount_total')))

    def test_job_details_excel(self):
        job = self._job(self.kiwi, 'CMAU1000001', datetime(2026, 12, 2, 2, 0))
        invoice = self._invoice(job)
        sheet = openpyxl.load_workbook(io.BytesIO(invoice._freight_job_details_xlsx())).active
        rows = list(sheet.iter_rows(values_only=True))
        header = rows[4]
        cartage = next(row for row in rows[5:] if row[header.index('Charge')] == '40FT Container Cartage')
        self.assertEqual(cartage[header.index('Container #')], 'CMAU1000001')
        self.assertEqual(cartage[header.index('Job Number')], job.name)
        self.assertEqual(cartage[header.index('Driver')], 'Sam Taylor')
        self.assertEqual(cartage[header.index('Release #')], 'REL-001')
        self.assertEqual(cartage[header.index('Amount')], 100)
        self.assertEqual(rows[-1][-1], invoice.amount_total)
