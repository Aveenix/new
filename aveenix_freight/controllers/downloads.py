from odoo import http
from odoo.exceptions import AccessError, MissingError
from odoo.http import content_disposition, request


class FreightDownloads(http.Controller):
    """The Excel files of the backend: an invoice's Job Details and the
    container job import template."""

    @http.route('/aveenix_freight/invoice/<int:invoice_id>/job_details', type='http', auth='user')
    def invoice_job_details(self, invoice_id, **kw):
        """Job Details (Excel) of a monthly container invoice, for whoever
        may read the invoice."""
        invoice = request.env['account.move'].browse(invoice_id).exists()
        try:
            invoice.check_access('read')
        except (AccessError, MissingError):
            raise request.not_found()
        if not invoice.freight_job_ids:
            raise request.not_found()
        filename = '%s - Job Details.xlsx' % (invoice.name or invoice.partner_id.display_name).replace('/', '-')
        # As sudo once the invoice is readable: an accountant need not work
        # in Freight to send the jobs with the invoice.
        return request.make_response(invoice.sudo()._freight_job_details_xlsx(), headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition(filename)),
        ])

    @http.route('/aveenix_freight/job_import_template', type='http', auth='user')
    def job_import_template(self, **kw):
        if not request.env.user.has_group('aveenix_freight.group_freight_user'):
            raise request.not_found()
        return request.make_response(request.env['freight.job.import']._template_xlsx(), headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition('Container Jobs Import.xlsx')),
        ])
