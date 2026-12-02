from werkzeug.exceptions import Forbidden

from odoo import _, http
from odoo.exceptions import UserError
from odoo.http import request

from ..models.connect_nzbn_bulk import MAX_UPLOAD_BYTES


class AveenixConnectNzbnBulk(http.Controller):
    """Upload page for the Companies Office bulk data zip. The zip is far
    bigger than a backend upload may be (128 MB), so it is posted here as a
    plain multipart form, which streams to disk instead of going through
    JSON-RPC."""

    @http.route('/connect/nzbn/bulk/upload', type='http', auth='user', website=True,
                methods=['GET', 'POST'], sitemap=False, max_content_length=MAX_UPLOAD_BYTES)
    def connect_nzbn_bulk_upload(self, data_file=None, **kwargs):
        if not request.env.user.has_group('aveenix_connect.group_connect_manager'):
            raise Forbidden()
        error = None
        if request.httprequest.method == 'POST':
            if not data_file or not data_file.filename:
                error = _('Choose the zip file first.')
            else:
                try:
                    bulk = request.env['connect.nzbn.bulk']._create_from_upload(data_file.filename, data_file.stream)
                except UserError as e:
                    error = str(e)
                else:
                    return request.redirect('/odoo/action-aveenix_connect.action_connect_nzbn_bulk/%s' % bulk.id)
        return request.render('aveenix_connect.connect_nzbn_bulk_upload', {
            'error': error,
            'max_size_mb': MAX_UPLOAD_BYTES // (1024 * 1024),
        })
