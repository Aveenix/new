{
    'name': 'Aveenix Document Layout',
    'version': '19.0.1.0.1',
    'category': 'Hidden',
    'summary': 'One PDF and email layout for every Aveenix company: its own logo, '
               'address, bank and colours',
    'description': """
Aveenix Document Layout
=======================
Every Aveenix company (Aveenix Express, Freight, News...) prints and emails in
the same format, with its own logo, address, bank details and colours.

* PDF layout "Aveenix" (Settings > Companies > Document Layout), set on every
  company: the logo and the company's name and address at the top, the
  document title in colour, a thank-you line ("Thank you for trusting ...")
  above a line of Account # | Company # | GST # | Email | Web
* Invoices and credit notes: Bill To with Attn and the customer's PO /
  reference, a GST column, and the payment details beside the totals
  (payment reference, account name and number, bank, SWIFT / BIC, Terms of
  Trade link), the total in colour
* Emails: the company's logo, address and colours around every notification
* Colours: the colour the customer chose on the website (its colour theme),
  else the company's primary colour
    """,
    'author': 'Anantam Innovision Private Limited',
    'website': 'https://anantaminnovision.com/',
    'license': 'LGPL-3',
    'depends': ['web', 'mail', 'account'],
    'data': [
        'views/report_templates.xml',
        'data/report_layout.xml',
        'views/report_invoice.xml',
        'views/mail_templates.xml',
        'views/res_company_views.xml',
        'views/res_partner_views.xml',
    ],
    'assets': {
        'web.report_assets_common': [
            'aveenix_document_layout/static/src/scss/report_layout.scss',
        ],
    },
    'post_init_hook': 'post_init_hook',
    'installable': True,
}
