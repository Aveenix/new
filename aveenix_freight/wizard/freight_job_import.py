import base64
import io
import re
from datetime import date, datetime

import openpyxl
import pytz
import xlsxwriter
from psycopg2 import IntegrityError

from odoo import _, fields, models
from odoo.exceptions import UserError, ValidationError

from ..models.freight_container import CONTAINER_LEGS, CYCLE_LEGS
from ..models.freight_quote import CONTAINER_TYPES

# The columns of the import file: (header, key, required). Headers are
# matched without regard to case; other columns are ignored.
COLUMNS = [
    ('Customer', 'customer', True),
    ('Cycle', 'cycle_type', True),
    ('Legs', 'legs', False),
    ('Job Type', 'leg', False),
    ('Container Number', 'container_number', True),
    ('Container Type', 'container_type', False),
    ('Customer Site', 'site', False),
    ('Port', 'port', False),
    ('Depot', 'depot', False),
    ('Customer Reference', 'customer_ref', False),
    ('Pickup Date / Time', 'pickup_datetime', False),
    ('Last Free Day', 'last_free_day', False),
    ('De-Hire Date', 'dehire_date', False),
    ('Release #', 'release_number', False),
    ('Booking #', 'booking_number', False),
    ('Weight (kg)', 'weight_kg', False),
    ('Delivery Instructions', 'delivery_instructions', False),
]
EXAMPLE_ROW = [
    'Kiwi Exports Ltd', 'Export', 'Both', 'Empty Delivery', 'CMAU9915369', '40HC', 'Penrose Yard',
    'NZAKL', 'NZDEP1', 'PO-77', '16/12/2026 08:00', '', '', 'REL-55', '', 3800, 'Doors rear, gate 2',
]
_DATE_FORMATS = ('%d/%m/%Y', '%Y-%m-%d', '%d-%m-%Y', '%d.%m.%Y')
_MAX_ERRORS = 30


def _compact(text):
    """"40' High Cube" → "40highcube": how a value is matched to a choice."""
    return re.sub(r'[^a-z0-9]', '', str(text or '').lower())


def _choices(selection):
    """Each key and label of a selection, compacted, → its key."""
    return {_compact(text): key for key, label in selection for text in (key, label)}


class FreightJobImport(models.TransientModel):
    """Containers > Import from Excel: container jobs booked in bulk, as
    v14's job import did. Each row opens a container cycle with the job for
    one of its legs (the first, unless a single leg is named), as a draft
    or booked. The whole file is imported, or nothing: the errors are listed
    by row."""

    _name = 'freight.job.import'
    _description = 'Import Container Jobs'

    file = fields.Binary(string='Excel File (.xlsx)', required=True)
    filename = fields.Char()
    confirm_bookings = fields.Boolean(
        string='Confirm the Bookings', help='Book the jobs at once; else they are drafts to confirm.',
    )

    def action_download_template(self):
        return {
            'type': 'ir.actions.act_url',
            'url': '/aveenix_freight/job_import_template',
            'target': 'download',
        }

    def _template_xlsx(self):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        sheet = workbook.add_worksheet(_('Container Jobs'))
        bold = workbook.add_format({'bold': True, 'bg_color': '#D3D3D3', 'border': 1})
        for col, (header, _key, _required) in enumerate(COLUMNS):
            sheet.write(0, col, header, bold)
            sheet.write(1, col, EXAMPLE_ROW[col])
        sheet.set_column(0, len(COLUMNS) - 1, 18)
        workbook.close()
        return output.getvalue()

    def action_import(self):
        self.ensure_one()
        try:
            workbook = openpyxl.load_workbook(io.BytesIO(base64.b64decode(self.file)), read_only=True, data_only=True)
        except Exception:  # noqa: BLE001 - any unreadable file is the same error to the user
            raise UserError(_('This is not an Excel file (.xlsx): download the template and fill it in.'))
        rows = workbook.worksheets[0].iter_rows(values_only=True)
        columns = self._columns(next(rows, ()))
        Cycle = self.env['freight.container.cycle']
        jobs = self.env['freight.shipment']
        errors = []
        for number, row in enumerate(rows, start=2):
            values = {key: row[index] if index < len(row) else None for key, index in columns.items()}
            if all(value in (None, '') for value in values.values()):
                continue
            try:
                with self.env.cr.savepoint():
                    job = Cycle._book(*self._parse_row(values))
                    if self.confirm_bookings:
                        job.action_book()
                    self.env.flush_all()
            except IntegrityError:
                errors.append(_('Row %(row)s: container %(number)s is already on an open cycle.',
                                row=number, number=values.get('container_number')))
            except (UserError, ValidationError) as error:
                errors.append(_('Row %(row)s: %(error)s', row=number, error=error.args[0]))
            else:
                jobs |= job
            if len(errors) >= _MAX_ERRORS:
                break
        if errors:
            raise UserError(_('Nothing was imported. Correct these rows and import the file again:\n%s',
                              '\n'.join(errors)))
        if not jobs:
            raise UserError(_('The file has no container jobs.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Imported Container Jobs'),
            'res_model': 'freight.shipment',
            'view_mode': 'list,form',
            'domain': [('id', 'in', jobs.ids)],
            'context': {'create': False},
        }

    def _columns(self, header):
        """{key: column index} from the header row."""
        positions = {_compact(title): index for index, title in enumerate(header)}
        columns = {key: positions[_compact(title)] for title, key, _required in COLUMNS
                   if _compact(title) in positions}
        missing = [title for title, key, required in COLUMNS if required and key not in columns]
        if missing:
            raise UserError(_('The first row must name the columns: %s is missing. Use the template.',
                              ', '.join(missing)))
        return columns

    # ── One row ──────────────────────────────────────────────────────────

    def _parse_row(self, values):
        """A row → (cycle values, the job's leg, job values)."""
        text = {key: str(value).strip() if value not in (None, '') else '' for key, value in values.items()}
        customer = self._find_customer(text['customer'])
        cycle_type = self._choose(text['cycle_type'], [('export', _('Export')), ('import', _('Import'))], _('Cycle'))
        legs = self._choose(text.get('legs') or 'both', [('both', _('Both')), ('single', _('Single'))], _('Legs'))
        leg = self._choose(text.get('leg') or CYCLE_LEGS[cycle_type][0], CONTAINER_LEGS, _('Job Type'))
        container_type = self._choose(
            text['container_type'], CONTAINER_TYPES, _('Container Type')) if text.get('container_type') else False
        site = customer.address_get(['delivery'])['delivery']
        if text.get('site'):
            site = self._find(
                'res.partner', [('id', 'child_of', customer.id), ('name', '=ilike', text['site'])],
                _('Customer Site'), text['site']).id
        cycle_vals = {
            'name': text['container_number'],
            'cycle_type': cycle_type,
            'legs': legs,
            'partner_id': customer.id,
            'customer_ref': text.get('customer_ref', '')[:255],
            'container_type': container_type,
            'site_id': site,
            'port_id': self._find_port('sea', text['port'], _('Port')).id if text.get('port') else False,
            'depot_id': self._find_port('depot', text['depot'], _('Depot')).id if text.get('depot') else False,
            'dehire_date': self._date(values.get('dehire_date'), _('De-Hire Date')),
        }
        job_vals = {
            'pickup_datetime': self._datetime(values.get('pickup_datetime'), _('Pickup Date / Time')),
            'last_free_day': self._date(values.get('last_free_day'), _('Last Free Day')),
            'weight_kg': self._number(values.get('weight_kg'), _('Weight (kg)')),
        }
        for key in ('release_number', 'booking_number'):
            if text.get(key):
                job_vals[key] = text[key][:255]
        if text.get('delivery_instructions'):
            job_vals['delivery_instructions'] = text['delivery_instructions']
        # Empty cells leave the job's own defaults.
        job_vals = {key: value for key, value in job_vals.items() if value}
        return cycle_vals, leg, job_vals

    def _choose(self, value, selection, column):
        key = _choices(selection).get(_compact(value))
        if not key:
            raise UserError(_('%(column)s "%(value)s" is not one of: %(choices)s.', column=column, value=value,
                              choices=', '.join(label for _key, label in selection)))
        return key

    def _find(self, model, domain, column, value):
        records = self.env[model].search(domain, limit=2)
        if not records:
            raise UserError(_('%(column)s "%(value)s" is not found.', column=column, value=value))
        if len(records) > 1:
            raise UserError(_('%(column)s "%(value)s" matches more than one record.', column=column, value=value))
        return records

    def _find_customer(self, name):
        if not name:
            raise UserError(_('The customer is missing.'))
        companies = [('parent_id', '=', False)]
        if not self.env['res.partner'].search_count([*companies, '|', ('name', '=ilike', name), ('ref', '=ilike', name)]):
            # Only an exact name is taken; a near one is shown, to correct the row with.
            near = self.env['res.partner'].search([*companies, ('name', 'ilike', name)], limit=3)
            if near:
                raise UserError(_('Customer "%(value)s" is not found. Did you mean %(names)s? Type the name as it is '
                                  'in Odoo, or the customer\'s Internal Reference.', value=name,
                                  names=_(' or ').join('"%s"' % partner.name for partner in near)))
        return self._find('res.partner', [
            *companies, '|', ('name', '=ilike', name), ('ref', '=ilike', name),
        ], _('Customer'), name)

    def _find_port(self, port_type, value, column):
        return self._find('freight.port', [
            ('port_type', '=', port_type), '|', ('code', '=ilike', value), ('name', '=ilike', value),
        ], column, value)

    def _date(self, value, column):
        if value in (None, ''):
            return False
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        for date_format in _DATE_FORMATS:
            try:
                return datetime.strptime(str(value).strip(), date_format).date()
            except ValueError:
                continue
        raise UserError(_('%(column)s "%(value)s" is not a date (e.g. 16/12/2026).', column=column, value=value))

    def _datetime(self, value, column):
        """A local date and time (the user's time zone) → UTC."""
        if value in (None, ''):
            return False
        if not isinstance(value, datetime):
            text = str(value).strip()
            for date_format in _DATE_FORMATS:
                for suffix in (' %H:%M', ' %H:%M:%S', ''):
                    try:
                        value = datetime.strptime(text, date_format + suffix)
                        break
                    except ValueError:
                        continue
                if isinstance(value, datetime):
                    break
            else:
                raise UserError(_('%(column)s "%(value)s" is not a date and time (e.g. 16/12/2026 08:00).',
                                  column=column, value=text))
        return self.env.tz.localize(value.replace(tzinfo=None)).astimezone(pytz.utc).replace(tzinfo=None)

    def _number(self, value, column):
        if value in (None, ''):
            return 0.0
        try:
            return max(float(value), 0.0)
        except (TypeError, ValueError):
            raise UserError(_('%(column)s "%(value)s" is not a number.', column=column, value=value))
