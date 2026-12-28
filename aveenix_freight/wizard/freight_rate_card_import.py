import base64
import io
import re

import openpyxl

from odoo import Command, _, fields, models
from odoo.exceptions import UserError

from ..models.freight_rate_card import RATED_CHARGE_TYPES

# The columns of the Rate Card sheet, by the start of their header (compacted):
# Name | Freight Charge | 20FT Price | 40FT Price | FAF | Congestion.
_RATE_COLUMNS = (
    ('name', 'name', True),
    ('label', 'freightcharge', False),
    ('price_20', '20ft', True),
    ('price_40', '40ft', True),
    ('faf', 'faf', False),
    ('congestion', 'congestion', False),
)
# The default charge whose taxes a new charge of each type takes.
_TAX_MODELS = {
    'cartage': 'aveenix_freight.product_freight_cartage',
    'surcharge': 'aveenix_freight.product_freight_overweight',
    'booking_fee': 'aveenix_freight.product_freight_booking_fee',
    'extra': 'aveenix_freight.product_freight_futile_trip',
}
_YES = ('y', 'yes', 'true', '1')
_NO = ('', 'n', 'no', 'false', '0')
_MAX_ERRORS = 30


def _compact(text):
    """"20FT Price " → "20ftprice": how headers and choices are matched."""
    return re.sub(r'[^a-z0-9]', '', str(text or '').lower())


def _text(value):
    return ' '.join(str(value).split()) if value not in (None, '') else ''


def charge_values(env, name, label):
    """What a row of the price list is, from its words: the charge type,
    empty or full, 2 or 1 way, a weight band (">25 <28T"), dangerous goods,
    the basis (P/km, Per Day...). → (product values, why it needs a look or
    None). What the words cannot say (the depot or port of a route or of a
    VBS fee, the zone of a zone surcharge) is left to set by hand, and such
    a surcharge or fee is not added to jobs by itself until it is."""
    text = ('%s %s' % (name, label)).lower()
    words = set(re.findall(r'[a-z0-9]+', text))
    vals = {'freight_basis': 'container'}
    if 'p/km' in text or 'per km' in text:
        vals['freight_basis'] = 'km'
    elif 'p/d' in text or 'per day' in text:
        vals['freight_basis'] = 'day'
    elif 'p/h' in text or 'per hour' in text:
        vals['freight_basis'] = 'hour'
    elif 'per tonne' in text or 'p/t' in text:
        vals['freight_basis'] = 'tonne'

    if 'vbs' in words or 'booking fee' in text:
        charge_type = 'booking_fee'
    elif re.match(r'dg\b', name.lower()):
        charge_type = 'surcharge'
        vals['freight_dangerous_goods'] = True
    elif 'surcharge' in text:
        charge_type = 'surcharge'
    elif 'container move' in name.lower() and not {'onsite', 'linehaul'} & words:
        charge_type = 'cartage'
    else:
        charge_type = 'extra'
    vals['freight_charge_type'] = charge_type

    if charge_type in ('cartage', 'surcharge'):
        if 'fcl' in words:
            vals['freight_load'] = 'full'
        elif 'mty' in words:
            vals['freight_load'] = 'empty'
        if re.search(r'\b2\s*way\b', label.lower()):
            vals['freight_move_type'] = 'two_way'
        elif re.search(r'\b1\s*way\b', label.lower()):
            vals['freight_move_type'] = 'one_way'
        band = re.search(r'>\s*(\d+(?:\.\d+)?)\s*t?\s*<\s*(\d+(?:\.\d+)?)\s*t', text)
        if band:
            vals['freight_min_weight_kg'] = float(band.group(1)) * 1000
            vals['freight_max_weight_kg'] = float(band.group(2)) * 1000

    review = None
    known = bool(vals.get('freight_move_type') or vals.get('freight_min_weight_kg')
                 or vals.get('freight_dangerous_goods'))
    if charge_type == 'cartage' and not known:
        review = env._('a route or special move: set the depot / port (or zone) it is for')
    elif charge_type in ('surcharge', 'booking_fee'):
        vals['freight_auto'] = known
        if not known:
            review = env._('added by hand: set the depot / port or zone it applies to, then Add Automatically')
    return vals, review


class FreightRateCardImport(models.TransientModel):
    """Rate Card > Import from Excel: the customer's price list as they keep
    it. The Rate Card sheet gives a row per charge (Name, Freight Charge,
    20FT and 40FT price, FAF and Congestion Y / N), the Zone sheet the zones
    with their surcharge and the postcodes in each. Charges are found by name
    or made from their words; the whole file is imported, or nothing."""

    _name = 'freight.rate.card.import'
    _description = 'Import Rate Card'

    card_id = fields.Many2one(
        'freight.rate.card', string='Rate Card', required=True, ondelete='cascade',
        default=lambda self: self.env['freight.rate.card'].search(
            [('is_default', '=', True), ('company_id', '=', self.env.company.id)], limit=1),
    )
    file = fields.Binary(string='Excel File (.xlsx)', required=True)
    filename = fields.Char()
    state = fields.Selection([('upload', 'Upload'), ('done', 'Done')], default='upload')
    summary = fields.Text(readonly=True)

    def action_import(self):
        self.ensure_one()
        try:
            workbook = openpyxl.load_workbook(io.BytesIO(base64.b64decode(self.file)), read_only=True, data_only=True)
        except Exception:  # noqa: BLE001 - any unreadable file is the same error to the user
            raise UserError(_('This is not an Excel file (.xlsx).'))
        sheets = {_compact(sheet.title): sheet for sheet in workbook.worksheets}
        rate_sheet = sheets.get('ratecard') or workbook.worksheets[0]
        errors = []
        imported = set()  # the charges priced from the file
        summary = [self._import_rates(rate_sheet, errors, imported)]
        zone_sheet = sheets.get('zone') or sheets.get('zones')
        if zone_sheet:
            summary.append(self._import_zones(zone_sheet, errors, imported))
        if errors:
            raise UserError(_('Nothing was imported. Correct these rows and import the file again:\n%s',
                              '\n'.join(errors[:_MAX_ERRORS])))
        others = self.card_id.line_ids.filtered(lambda line: line.product_id.id not in imported)
        if others:
            summary.append(_('Also on %(card)s, not in the file (delete them if the file replaces them):\n%(rows)s',
                             card=self.card_id.name,
                             rows='\n'.join('- %s' % line.product_id.name for line in others)))
        self.write({'state': 'done', 'summary': '\n\n'.join(filter(None, summary))})
        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
            'name': _('Import Rate Card'),
        }

    # ── Rate Card sheet ─────────────────────────────────────────────────

    def _import_rates(self, sheet, errors, imported):
        rows = sheet.iter_rows(values_only=True)
        columns = None
        for number, row in enumerate(rows, start=1):
            columns = self._rate_columns(row)
            if columns:
                break
        if not columns:
            raise UserError(_('The Rate Card sheet needs a header row with the columns Name, Freight Charge, '
                              '20FT Price, 40FT Price, FAF and Congestion.'))
        created, review, priced = [], [], 0
        for number, row in enumerate(rows, start=number + 1):
            values = {key: row[index] if index < len(row) else None for key, index in columns.items()}
            name = _text(values['name'])
            if not name:
                continue
            label = _text(values.get('label'))
            try:
                prices = [self._price(values[key], header) for key, header in (
                    ('price_20', _('20FT Price')), ('price_40', _('40FT Price')))]
                flags = [self._flag(values.get(key), header) for key, header in (
                    ('faf', _('FAF')), ('congestion', _('Congestion')))]
            except UserError as error:
                errors.append(_('Rate Card row %(row)s: %(error)s', row=number, error=error.args[0]))
                continue
            full_name = name if _compact(label) in ('', 'extracharge') else '%s %s' % (name, label)
            product = self._find_charge(full_name)
            if not product:
                vals, why = charge_values(self.env, name, label)
                product = self.env['product.product'].create({
                    'name': full_name,
                    'type': 'service',
                    'sale_ok': False,
                    'purchase_ok': False,
                    'list_price': 0.0,
                    'taxes_id': [Command.set(self.env.ref(_TAX_MODELS[vals['freight_charge_type']]).taxes_id.ids)],
                    **vals,
                })
                created.append(full_name)
                if why:
                    review.append('%s: %s' % (full_name, why))
            product.write({'freight_faf': flags[0], 'freight_congestion': flags[1]})
            self._set_prices(product, *prices, sequence=number)
            imported.add(product.id)
            priced += 1
        lines = [_('Rate Card: %(count)s charges priced on %(card)s, %(new)s of them new.',
                   count=priced, card=self.card_id.name, new=len(created))]
        if review:
            lines.append(_('Set by hand (Freight > Configuration > Charges):'))
            lines.extend('- %s' % line for line in review)
        return '\n'.join(lines)

    def _rate_columns(self, header):
        """{key: column index} if this is the header row, else None."""
        found = {}
        for index, title in enumerate(header):
            compact = _compact(title)
            for key, start, _required in _RATE_COLUMNS:
                if compact.startswith(start) and key not in found:
                    found[key] = index
                    break
        if all(key in found for key, _start, required in _RATE_COLUMNS if required):
            return found
        return None

    def _find_charge(self, name):
        candidates = self.env['product.product'].search([
            ('freight_charge_type', 'in', RATED_CHARGE_TYPES), ('name', 'ilike', name),
        ])
        return candidates.filtered(lambda product: product.name.lower() == name.lower())[:1]

    def _set_prices(self, product, price_20, price_40, sequence=10):
        line = self.card_id._line_for(product)
        vals = {'price_20': price_20, 'price_40': price_40, 'sequence': sequence}
        if line:
            line.write(vals)
        else:
            self.card_id.line_ids = [Command.create({'product_id': product.id, **vals})]

    def _price(self, value, column):
        if value in (None, ''):
            return 0.0
        try:
            price = float(str(value).replace('$', '').replace(',', '').strip())
        except ValueError:
            raise UserError(_('%(column)s "%(value)s" is not a number.', column=column, value=value))
        if price < 0:
            raise UserError(_('%(column)s cannot be negative.', column=column))
        return price

    def _flag(self, value, column):
        compact = _compact(value)
        if compact in _YES:
            return True
        if compact in _NO:
            return False
        raise UserError(_('%(column)s "%(value)s" is not Y or N.', column=column, value=value))

    # ── Zone sheet ──────────────────────────────────────────────────────

    def _import_zones(self, sheet, errors, imported):
        """The zones first (Zone 2 | 100 | About 30–40 km...; "Quote": not
        serviced), each zone's surcharge a charge of its own; then, under a
        Postcode | Area | Urban / Rural | Zone | Surcharge | Notes header,
        the postcodes."""
        Zone = self.env['freight.zone'].with_context(active_test=False)
        zones = {}
        header = None
        postcodes = {}
        for number, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            first = row[0] if row else None
            if first in (None, ''):
                continue
            if header is None:
                if _compact(first) == 'postcode':
                    header = {_compact(title): index for index, title in enumerate(row) if title}
                    continue
                name = _text(first)
                amount = row[1] if len(row) > 1 else None
                not_serviced = isinstance(amount, str) and _compact(amount) == 'quote'
                try:
                    amount = 0.0 if not_serviced else self._price(amount, _('Surcharge'))
                except UserError as error:
                    errors.append(_('Zone row %(row)s: %(error)s', row=number, error=error.args[0]))
                    continue
                zone = Zone.search([('name', '=ilike', name)], limit=1) or Zone.create({'name': name})
                zone.write({
                    'description': _text(row[2]) if len(row) > 2 else '',
                    'not_serviced': not_serviced,
                    'sequence': number,
                    'active': True,
                })
                zones[_compact(name)] = zone
                if not not_serviced:
                    product = self._zone_surcharge(zone, amount)
                    if product:
                        imported.add(product.id)
                continue
            values = {key: row[index] if index < len(row) else None for key, index in header.items()}
            code = values.get('postcode')
            code = str(int(code)).zfill(4) if isinstance(code, (int, float)) else _text(code)
            zone_name = _text(values.get('zone'))
            zone = zones.get(_compact(zone_name)) or Zone.search([('name', '=ilike', zone_name)], limit=1)
            if not zone:
                errors.append(_('Zone row %(row)s: zone "%(zone)s" of postcode %(code)s is not in the list of '
                                'zones above.', row=number, zone=zone_name, code=code))
                continue
            area_type = _compact(values.get('urbanrural'))
            postcodes[code] = {
                'zone_id': zone.id,
                'area': _text(values.get('area')),
                'area_type': area_type if area_type in ('urban', 'rural') else False,
                'note': _text(values.get('notes')),
            }
        Postcode = self.env['freight.zone.postcode']
        existing = {postcode.name: postcode for postcode in Postcode.search([('name', 'in', list(postcodes))])}
        for code, vals in postcodes.items():
            if code in existing:
                existing[code].write(vals)
        Postcode.create([{'name': code, **vals} for code, vals in postcodes.items() if code not in existing])
        return _('Zones: %(zones)s, with %(postcodes)s postcodes. Customer sites take their zone from their '
                 'postcode.', zones=len(zones), postcodes=len(postcodes))

    def _zone_surcharge(self, zone, amount):
        """The zone's surcharge: a charge applying to its sites by itself,
        FAF on it as on the price list's zone surcharges."""
        name = _('Zone Surcharge %s', zone.name)
        product = self._find_charge(name)
        if not product:
            if not amount:
                return product
            product = self.env['product.product'].create({
                'name': name,
                'type': 'service',
                'sale_ok': False,
                'purchase_ok': False,
                'list_price': 0.0,
                'taxes_id': [Command.set(self.env.ref(_TAX_MODELS['surcharge']).taxes_id.ids)],
                'freight_charge_type': 'surcharge',
                'freight_zone_ids': [Command.set(zone.ids)],
                'freight_faf': True,
                'freight_auto': True,
            })
        self._set_prices(product, amount, amount, sequence=1000 + zone.sequence)
        return product
