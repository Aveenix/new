from odoo import fields, models


class FleetVehicle(models.Model):
    _inherit = 'fleet.vehicle'

    # A container job is moved by a truck pulling a trailer (freight.shipment
    # truck_id / trailer_id); the vehicle's driver in Fleet is who usually
    # drives it, so dispatching that driver picks it by default.
    freight_role = fields.Selection(
        [('truck', 'Truck'), ('trailer', 'Trailer')], string='Freight Use', tracking=True,
        help='Truck or trailer on container jobs. Its driver here is who it goes out with '
             'when that driver is dispatched.',
    )
    # A vendor's truck or trailer, added by the vendor in My Account and
    # picked by it on its jobs. Empty: ours.
    freight_vendor_id = fields.Many2one(
        'res.partner', string='Vendor', domain=[('freight_vendor', '=', True)], index='btree_not_null',
        tracking=True, help="The vendor whose truck or trailer this is. Empty: one of ours.",
    )
