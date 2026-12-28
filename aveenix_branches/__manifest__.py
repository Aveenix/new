{
    'name': 'Aveenix Branches',
    'version': '19.0.1.0.0',
    'category': 'Hidden',
    'summary': 'Aveenix Global and its branches (Express, Freight, News...): customers and '
               'accounting work across them',
    'description': """
Aveenix Branches
================
Aveenix Global is the root company; Aveenix Express, Freight, News... are its
branches. The website is Aveenix Express's (the shop sells from the website's
company, as Odoo's shop requires), Aveenix Freight books the freight
(Aveenix Freight's Freight Company setting).

* Customers (portal users) and the website's visitors reach the records of
  every company of the group: their shop orders of Aveenix Express and their
  freight invoices of Aveenix Freight show in My Account and can be paid
  there, the portal rules still showing each customer only their own
* A branch's invoices and bills take the branch's own journal (its own
  numbering, e.g. FINV/2026/00001) rather than Aveenix Global's, once the branch
  has one (Accounting > Configuration > Journals, company = the branch)
    """,
    'author': 'Anantam Innovision Private Limited',
    'website': 'https://anantaminnovision.com/',
    'license': 'LGPL-3',
    'depends': ['website', 'account'],
    'installable': True,
}
