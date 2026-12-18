from odoo import fields, models

# How container jobs use a product as a charge.
FREIGHT_CHARGE_TYPES = [
    ('cartage', 'Container Cartage'),
    ('surcharge', 'Surcharge'),
    ('single_leg', 'Single Leg Charge'),
    ('booking_fee', 'Depot / Port Booking Fee'),
    ('extra', 'Extra Charge'),
    ('faf', 'FAF (Fuel Adjustment Factor)'),
    ('congestion', 'Congestion Charge'),
]


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    freight_charge_type = fields.Selection(
        FREIGHT_CHARGE_TYPES, string='Freight Charge',
        help='How container jobs charge it.\n'
             'Container Cartage: the move itself, priced on every job.\n'
             'Surcharge: added to a job when its rate card has a rate for it (e.g. overweight).\n'
             'Single Leg Charge: on jobs of single-leg cycles.\n'
             'Depot / Port Booking Fee: the fees in Freight > Configuration > Booking Fees.\n'
             'Extra Charge: added to a job by hand (futile trip, waiting time...).\n'
             'FAF / Congestion: the percentages on the monthly invoice.',
    )
    freight_truck_movement = fields.Boolean(
        string='FAF & Congestion Apply',
        help='A truck movement: FAF and congestion are charged on it. '
             'Not for admin fees such as depot and port booking fees.',
    )
