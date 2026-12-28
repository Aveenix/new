from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class Website(models.Model):
    _inherit = 'website'

    # The website is Aveenix Express's (the shop's); its freight is Aveenix
    # Freight's, another branch of Aveenix Global.
    aveenix_freight_company_id = fields.Many2one(
        'res.company', string='Freight Company',
        help="The company freight is booked with online: quote requests, container bookings, and the "
             "shipments, jobs and invoices that follow. A company of the website company's group (e.g. Aveenix "
             "Freight, a branch of Aveenix Global). Empty: the website's company.",
    )

    @api.constrains('aveenix_freight_company_id', 'company_id')
    def _check_aveenix_freight_company(self):
        for website in self.filtered('aveenix_freight_company_id'):
            if website.aveenix_freight_company_id.root_id != website.company_id.root_id:
                raise ValidationError(_('The freight company of %(website)s is not of its company\'s group.',
                                        website=website.name))

    def _aveenix_freight_company(self):
        """The company of freight booked on this website (Aveenix Freight), else the website's."""
        self.ensure_one()
        return self.aveenix_freight_company_id or self.company_id
