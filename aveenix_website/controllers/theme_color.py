from odoo import http
from odoo.http import request

from odoo.addons.aveenix_document_layout.models.res_partner import valid_color


class AveenixThemeColor(http.Controller):

    @http.route('/aveenix/theme_color', type='jsonrpc', auth='user', website=True)
    def aveenix_theme_color(self, color=None):
        """The colour theme a signed-in customer picks in the topbar, kept on
        their account: their PDFs and emails use it, and it follows them to
        another browser. An empty colour is the site's default."""
        if color and not valid_color(color):
            return False
        request.env.user.partner_id.sudo().aveenix_theme_color = color or False
        return True
