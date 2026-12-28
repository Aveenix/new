from odoo import fields, models

from .res_company import document_color


class BaseDocumentLayout(models.TransientModel):
    """Settings > Configure Document Layout renders its preview with this
    wizard in place of the company: it answers what the Aveenix layout asks
    of the company, in the colour being picked."""
    _inherit = 'base.document.layout'

    aveenix_thank_you = fields.Char(related='company_id.aveenix_thank_you')

    def _aveenix_document_color(self, record=None):
        self.ensure_one()
        return document_color(record, self.primary_color)

    def _aveenix_footer_details(self):
        return self.company_id._aveenix_footer_details()
