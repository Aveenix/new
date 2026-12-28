from odoo import fields, models

from .res_partner import valid_color

_DEFAULT_COLOR = '#212529'


def document_color(record, primary_color):
    """The colour of a document: its customer's own colour theme, else the
    given primary colour (a vendor's document always takes the latter)."""
    partner = record.partner_id if record and 'partner_id' in record._fields and len(record) == 1 else None
    if record and record._name == 'account.move' and record.is_purchase_document(include_receipts=True):
        partner = None
    customer_color = partner.sudo()._aveenix_theme_color() if partner else False
    return customer_color or valid_color(primary_color) or _DEFAULT_COLOR


class ResCompany(models.Model):
    _inherit = 'res.company'

    external_report_layout_id = fields.Many2one(
        default=lambda self: self.env.ref('aveenix_document_layout.external_layout_aveenix', raise_if_not_found=False),
    )
    aveenix_terms_url = fields.Char(
        string='Terms of Trade', help='Link to the terms of trade, shown on invoices.',
    )
    aveenix_thank_you = fields.Char(
        string='Thank-You Line', translate=True,
        help='Above the footer of every document. Empty: "Thank you for trusting <company>."',
    )

    def _aveenix_document_color(self, record=None):
        """The colour of a document of this company: its customer's own
        colour theme, else the company's primary colour."""
        self.ensure_one()
        return document_color(record, self.primary_color)

    def _aveenix_bank_account(self):
        """The account customers pay into: the company's first bank account."""
        self.ensure_one()
        return self.sudo().partner_id.bank_ids[:1]

    def _aveenix_footer_details(self):
        """[(label, value)] of the footer line, in the order Aveenix wants:
        Account #, Company #, GST #, then email and web."""
        self.ensure_one()
        company = self.sudo()
        _ = self.env._
        vat_label = company.account_fiscal_country_id.vat_label or company.country_id.vat_label or _('Tax ID')
        if vat_label in ('GST', 'VAT'):
            vat_label = _('%s Number', vat_label)
        details = [
            (_('Account Number'), company._aveenix_bank_account().acc_number),
            (_('Company Number'), company.company_registry),
            (vat_label, company.vat),
            (_('Email'), company.email),
            (_('Web'), company.website),
        ]
        return [(label, value) for label, value in details if value]
