from odoo import api, fields, models


class FreightZone(models.Model):
    """A delivery zone (Zone 1: metro, Zone 2: 30-40 km from the port...),
    found from the postcode of a customer site. Zone surcharges are charges
    applying to their zones; a zone not serviced needs a quote."""

    _name = 'freight.zone'
    _description = 'Freight Zone'
    _order = 'sequence, name, id'

    name = fields.Char(required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    description = fields.Char(help='e.g. "About 30–40 km from the port".')
    not_serviced = fields.Boolean(
        string='Not Serviced',
        help='No container jobs at the price list (islands...): a job to a site here needs a quote.',
    )
    postcode_ids = fields.One2many('freight.zone.postcode', 'zone_id', string='Postcodes')
    postcode_count = fields.Integer(compute='_compute_postcode_count')

    @api.depends('postcode_ids')
    def _compute_postcode_count(self):
        counts = dict(self.env['freight.zone.postcode']._read_group(
            [('zone_id', 'in', self.ids)], ['zone_id'], ['__count']))
        for zone in self:
            zone.postcode_count = counts.get(zone, 0)


class FreightZonePostcode(models.Model):
    _name = 'freight.zone.postcode'
    _description = 'Freight Zone Postcode'
    _order = 'name, id'

    name = fields.Char(string='Postcode', required=True, index=True)
    zone_id = fields.Many2one('freight.zone', string='Zone', required=True, ondelete='cascade', index=True)
    area = fields.Char()
    area_type = fields.Selection([('urban', 'Urban'), ('rural', 'Rural')], string='Urban / Rural')
    note = fields.Char()

    _name_uniq = models.Constraint('UNIQUE(name)', 'This postcode is already in a zone.')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name'):
                vals['name'] = vals['name'].strip()
        postcodes = super().create(vals_list)
        postcodes._zone_partners()
        return postcodes

    def write(self, vals):
        if vals.get('name'):
            vals['name'] = vals['name'].strip()
        if 'name' not in vals and 'zone_id' not in vals:
            return super().write(vals)
        old_zones = {postcode.id: postcode.zone_id for postcode in self}
        res = super().write(vals)
        self._zone_partners(old_zones)
        return res

    def _zone_partners(self, old_zones=None):
        """Sites with these postcodes take their zone, unless one was chosen
        by hand (another than the postcode's former zone)."""
        Partner = self.env['res.partner'].sudo()
        for postcode in self:
            previous = old_zones.get(postcode.id) if old_zones else self.env['freight.zone']
            partners = Partner.search([
                ('zip', '=', postcode.name),
                ('freight_zone_id', 'in', [False, *previous.ids]),
            ])
            partners.freight_zone_id = postcode.zone_id
