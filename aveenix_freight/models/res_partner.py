from datetime import datetime, time, timedelta

import pytz

from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    # As a customer: the vendor doing its container jobs, whose rates (plus
    # the markup on them) price the jobs.
    freight_vendor_id = fields.Many2one(
        'res.partner', string='Vendor', domain=[('freight_vendor', '=', True)], index='btree_not_null',
        help="Does this customer's container jobs: they are priced on the vendor's rates plus its markup. "
             "Empty: a free customer, whose jobs any vendor can take; until one does, they are priced on the "
             "master rate card plus its markup.",
    )
    # As a customer: its online bookings wait for the team (accept or
    # reject), whatever the company's Auto-accept Online Bookings says.
    freight_check_bookings = fields.Boolean(
        string='Check Bookings',
        help='The container jobs this customer books from My Account wait for us to accept or reject them, '
             'even with Auto-accept Online Bookings on.',
    )
    # As a vendor: a transport company doing container jobs for us, at the
    # rates of its rate card (Freight > Configuration > Vendor Rates).
    freight_vendor = fields.Boolean(
        string='Freight Vendor', index=True,
        help='A transport company doing container jobs for us, at the rates of its rate card. With portal '
             'access, its people enter those rates in My Account and send them for approval.',
    )
    # As a customer site containers are delivered to or collected from: the
    # defaults of every container job there (the driver sees them on the job).
    freight_hs_instructions = fields.Text(string='H&S Instructions')
    freight_gate_code = fields.Char(string='Gate Code #')
    # Its zone surcharge follows from its zone.
    freight_zone_id = fields.Many2one(
        'freight.zone', string='Freight Zone', compute='_compute_freight_zone_id', store=True, readonly=False,
        index='btree_not_null',
        help='From the postcode (Freight > Configuration > Zones); choose another to override it.',
    )
    # As a driver: dispatched to container jobs, which they see in My Account
    # once given portal access. A vendor's driver is a contact of the vendor
    # (invited by it from My Account), dispatched by it to its jobs.
    freight_driver = fields.Boolean(
        string='Freight Driver', index=True,
        help='Drives container jobs: the dispatch board has a column for them, and with portal '
             'access they see their jobs and driver instructions in My Account. A contact of a '
             'vendor drives for that vendor.',
    )

    @api.depends('zip')
    def _compute_freight_zone_id(self):
        zips = {partner.zip.strip() for partner in self if partner.zip}
        postcodes = self.env['freight.zone.postcode'].sudo().search([('name', 'in', list(zips))]) if zips else []
        zones = {postcode.name: postcode.zone_id for postcode in postcodes}
        for partner in self:
            partner.freight_zone_id = zones.get((partner.zip or '').strip(), False)

    def _freight_driver_vendor(self):
        """The vendor a driver drives for (whose contact they are); none for
        our own drivers (or no driver)."""
        if not self:
            return self
        self.ensure_one()
        vendor = self.commercial_partner_id
        return vendor if self.freight_driver and vendor != self and vendor.freight_vendor else self.browse()

    def _freight_rates(self, company):
        """(master card, price list) of this customer's prices for container
        jobs of the company: its vendor's rates (else ours) plus the markup."""
        self.ensure_one()
        Card = self.env['freight.rate.card'].sudo()
        master = Card._master(company)
        vendor = self.commercial_partner_id.freight_vendor_id
        vendor_card = Card._for_vendor(vendor, company) if vendor else Card
        return master, master._retail_price_list(vendor_card) if master else []

    def _freight_job_summary(self, date_from, date_to):
        """This customer's container jobs delivered from date_from to date_to
        (in the user's time zone), oldest first: its job summary."""
        self.ensure_one()
        tz = self.env.tz
        start, end = (
            tz.localize(datetime.combine(day, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
            for day in (date_from, date_to + timedelta(days=1))
        )
        return self.env['freight.shipment'].sudo().search([
            ('partner_id', 'child_of', self.commercial_partner_id.id), ('cycle_id', '!=', False),
            ('state', '=', 'delivered'),
            ('actual_delivery_datetime', '>=', start), ('actual_delivery_datetime', '<', end),
        ], order='actual_delivery_datetime, id')
