import re

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

COLOR_FORMAT = re.compile(r'^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$')


def valid_color(color):
    """The colour if it is a hex colour (#1A8A74, #fff), else False: what a
    PDF or an email may be styled with."""
    return color if color and COLOR_FORMAT.match(color) else False


class ResPartner(models.Model):
    _inherit = 'res.partner'

    aveenix_theme_color = fields.Char(
        string='Colour Theme',
        help='The colour this customer chose on the website: their documents (PDFs, emails) use it. '
             'Empty: the company\'s colour.',
    )

    @api.constrains('aveenix_theme_color')
    def _check_aveenix_theme_color(self):
        for partner in self:
            if partner.aveenix_theme_color and not valid_color(partner.aveenix_theme_color):
                raise ValidationError(_('A colour is a hex code such as #1A8A74.'))

    def _aveenix_theme_color(self):
        """This contact's colour, else their company's."""
        self.ensure_one()
        return valid_color(self.aveenix_theme_color) or valid_color(self.commercial_partner_id.aveenix_theme_color)
