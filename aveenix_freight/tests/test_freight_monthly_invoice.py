import base64
import io
from datetime import date, datetime

import openpyxl

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import tagged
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
        ref('aveenix_freight.product_freight_booking_fee').taxes_id = [Command.set(no_gst.ids)]

        country = cls.env.company.account_fiscal_country_id
        Port = cls.env['freight.port']
        cls.depot = Port.create({
            'name': 'Metro Depot', 'code': 'MDEPOT', 'port_type': 'depot', 'country_id': country.id})
        cls.port = Port.create({'name': 'City Port', 'code': 'MPORT', 'port_type': 'sea', 'country_id': country.id})
        # An admin fee: no FAF or congestion on it.
        cls.env['freight.port.fee'].create({'port_id': cls.depot.id, 'name': 'VBS Fee', 'amount': 28.5})
        cls.env['freight.rate.card'].create({
            'name': 'Standard', 'is_default': True,
            'line_ids': [
                Command.create({'product_id': cls.cartage.id, 'container_load': 'empty', 'price': 100}),
                Command.create({'product_id': cls.futile_trip.id, 'price': 125}),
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
        # The PDF shows each line's date (in Auckland), job and container.
        self.assertEqual(lines[0]._freight_job_columns(),
                         (format_date(self.env, date(2026, 12, 1)), kiwi_1.name, 'CMAU1000001'))
        html = str(self.env['ir.actions.report']._render_qweb_html('account.report_invoice', invoice.ids)[0])
        self.assertIn('Container #', html)
        self.assertIn('CMAU1000002', html)
        # Truck movements: 100 + 100 + 125 (the futile trip), not the 2 VBS fees.
        self.assertEqual(self._surcharges(invoice), {self.faf: 97.5, self.congestion: 32.5})
        self.assertAlmostEqual(invoice.amount_untaxed, 100 + 28.5 + 100 + 28.5 + 125 + 97.5 + 32.5)
        # 15% GST, rounded line by line.
        self.assertAlmostEqual(invoice.amount_tax, (100 + 100 + 125 + 97.5 + 32.5) * 0.15, delta=0.02)

        # Invoiced jobs are not offered again; posted, the job shows it.
        self.assertFalse(self._wizard().job_ids)
        invoice.action_post()
        self.assertEqual(kiwi_1.payment_state, 'not_paid')
        self.assertEqual(kiwi_1.invoice_count, 1)
        # A cancelled invoice gives its jobs back.
        tasman.job_invoice_line_ids.move_id.button_cancel()
        self.assertEqual(self._wizard().job_ids, tasman)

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
        cartage = next(row for row in rows[5:] if row[header.index('Charge')].startswith('Container Cartage'))
        self.assertEqual(cartage[header.index('Container #')], 'CMAU1000001')
        self.assertEqual(cartage[header.index('Job Number')], job.name)
        self.assertEqual(cartage[header.index('Driver')], 'Sam Taylor')
        self.assertEqual(cartage[header.index('Release #')], 'REL-001')
        self.assertEqual(cartage[header.index('Amount')], 100)
        self.assertEqual(rows[-1][-1], invoice.amount_total)
