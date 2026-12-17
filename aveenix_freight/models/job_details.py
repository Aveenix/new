"""The Job Details sheet (v14's Job Details Report): a row per charge, with
the container job it is for, as the customer checks a bill against their
bookings. Made from a monthly invoice, or from container jobs selected in a
list before they are invoiced."""
import io

import xlsxwriter

from odoo import fields
from odoo.tools import format_date, format_datetime


def job_details_xlsx(env, heading, rows, totals):
    """heading: the lines above the table (the first in bold); rows:
    (job, charge, quantity, unit price, amount); totals: (label, amount)."""
    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {'in_memory': True})
    sheet = workbook.add_worksheet(env._('Job Details'))
    bold = workbook.add_format({'bold': True})
    header = workbook.add_format({'bold': True, 'bg_color': '#D3D3D3', 'border': 1})
    money = workbook.add_format({'num_format': '#,##0.00'})
    money_total = workbook.add_format({'num_format': '#,##0.00', 'bold': True, 'top': 1})

    for row, line in enumerate(heading):
        sheet.write(row, 0, line, bold if row == 0 else None)
    row = len(heading) + 1
    headers = [
        env._('Date'), env._('Job Number'), env._('Container #'), env._('Job Type'), env._('Container Type'),
        env._('Customer Ref.'), env._('Release #'), env._('Driver'), env._('Truck'), env._('Trailer'),
        env._('From'), env._('Picked Up At'), env._('To'), env._('Delivered At'), env._('Weight (kg)'),
        env._('Charge'), env._('Qty'), env._('Unit Price'), env._('Amount'),
    ]
    for col, title in enumerate(headers):
        sheet.write(row, col, title, header)
    sheet.set_column(0, len(headers) - 1, 16)
    sheet.set_column(15, 15, 40)

    def label(job, field):
        return dict(job._fields[field]._description_selection(env)).get(job[field], '') if job else ''

    for job, charge, quantity, price_unit, amount in rows:
        row += 1
        # The day the job was done, else the day it is planned.
        day = job.actual_delivery_datetime or job.pickup_datetime
        values = [
            format_date(env, fields.Datetime.context_timestamp(job, day).date()) if day else '',
            job.name or '', job.container_number or '', label(job, 'container_leg'),
            label(job, 'container_type'), job.customer_ref or '',
            job.release_number or '', job.driver_id.name or '', job.truck_id.display_name or '',
            job.trailer_id.display_name or '', job.origin_port_id.display_name or job.origin_address or '',
            format_datetime(env, job.actual_pickup_datetime) if job.actual_pickup_datetime else '',
            job.destination_port_id.display_name or job.destination_address or '',
            format_datetime(env, job.actual_delivery_datetime) if job.actual_delivery_datetime else '',
            job.weight_kg or '', charge or '', quantity,
        ]
        for col, value in enumerate(values):
            sheet.write(row, col, value)
        sheet.write_number(row, 17, price_unit, money)
        sheet.write_number(row, 18, amount, money)
    for label_text, amount in totals:
        row += 1
        sheet.write(row, 17, label_text, bold)
        sheet.write_number(row, 18, amount, money_total)
    workbook.close()
    return output.getvalue()
