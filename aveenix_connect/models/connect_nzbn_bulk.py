import csv
import io
import logging
import re
import zipfile

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command

from .connect_nzbn_client import STATUS_REGISTERED

_logger = logging.getLogger(__name__)

# The files of the Companies Office bulk data zip that listings come from,
# with the columns read from each. Directors, shareholders and the other
# entity types (sole traders, trusts, societies) are never read.
_FILES = {
    'companies_public_address.csv': (
        'NZBN', 'TYPE', 'ADDRESS_1', 'ADDRESS_2', 'ADDRESS_3', 'ADDRESS_4', 'ADDRESS_POSTCODE', 'ADDRESS_COUNTRY'),
    'companies_business_industry_classification.csv': (
        'NZBN', 'INDUSTRY_CLASSIFICATION_CODE', 'INDUSTRY_CLASSIFICATION_DESCRIPTION'),
    'companies_core_data.csv': ('NZBN', 'ENTITY_NAME', 'ENTITY_STATUS'),
    'companies_trading_name.csv': ('NZBN', 'TRADING_NAME'),
    'companies_website.csv': ('NZBN', 'WEBSITE'),
}
_REGISTERED = 'Registered'
_NZ = ('', 'NEW ZEALAND')
# Some industry descriptions start with a BIC code ("L671160 Rental").
_CODE_PREFIX_RE = re.compile(r'^[A-Z]\d{6}\s+')
# What the register puts where a company gave no value.
_NO_VALUE = ('', 'no trading name', 'no website')
# Entries applied per batch, and queue lines written per insert.
_BATCH = 200
_QUEUE_BATCH = 2000
# The biggest file the upload page takes (the November 2026 zip is 231 MB).
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024


def _rows(archive, name):
    """The rows of one CSV of the zip, as dicts."""
    with archive.open(name) as raw:
        reader = csv.reader(io.TextIOWrapper(raw, encoding='utf-8-sig', newline=''))
        header = next(reader, [])
        missing = [column for column in _FILES[name] if column not in header]
        if missing:
            raise UserError(_('%(file)s has no %(columns)s column: the bulk data format has changed.',
                              file=name, columns=', '.join(missing)))
        for row in reader:
            yield dict(zip(header, row))


def check_bulk_file(archive):
    missing = [name for name in _FILES if name not in archive.namelist()]
    if missing:
        raise UserError(_('This is not a Companies Office bulk data zip: %s is missing.', ', '.join(missing)))


def read_bulk_file(fileobj, category_for_code, published_nzbns):
    """Register entries from a Companies Office bulk data zip, shaped like
    NZBN API entities so listings are made from them the same way:

    * every registered company with a public address in New Zealand and an
      industry code that `category_for_code` gives a category;
    * a "no longer registered" entry for each NZBN of `published_nzbns`
      whose company the file shows as removed, in liquidation, etc.

    A company's registered office address is never read: it is often its
    accountant's office."""
    with zipfile.ZipFile(fileobj) as archive:
        check_bulk_file(archive)

        entities = {}
        for row in _rows(archive, 'companies_public_address.csv'):
            if row['ADDRESS_COUNTRY'].strip().upper() not in _NZ:
                continue
            entity = entities.setdefault(row['NZBN'], {
                'nzbn': row['NZBN'], 'addresses': [], 'industryClassifications': []})
            entity['addresses'].append({
                'addressType': row['TYPE'],
                'address1': row['ADDRESS_1'], 'address2': row['ADDRESS_2'],
                'address3': row['ADDRESS_3'], 'address4': row['ADDRESS_4'],
                'postCode': row['ADDRESS_POSTCODE'], 'countryCode': 'NZ',
            })

        taken = set()
        for row in _rows(archive, 'companies_business_industry_classification.csv'):
            entity = entities.get(row['NZBN'])
            if entity:
                code = row['INDUSTRY_CLASSIFICATION_CODE']
                entity['industryClassifications'].append({
                    'classificationCode': code,
                    'classificationDescription': _CODE_PREFIX_RE.sub(
                        '', row['INDUSTRY_CLASSIFICATION_DESCRIPTION']),
                })
                if category_for_code(code):
                    taken.add(row['NZBN'])
        entities = {nzbn: entity for nzbn, entity in entities.items() if nzbn in taken}

        registered, gone = {}, []
        for row in _rows(archive, 'companies_core_data.csv'):
            nzbn = row['NZBN']
            if row['ENTITY_STATUS'] == _REGISTERED:
                if nzbn in entities:
                    registered[nzbn] = dict(entities[nzbn], entityName=row['ENTITY_NAME'],
                                            entityStatusCode=STATUS_REGISTERED)
            elif nzbn in published_nzbns:
                gone.append({'nzbn': nzbn, 'entityStatusCode': '', 'entityStatusDescription': row['ENTITY_STATUS']})

        for name, column, key, item_key in (
                ('companies_trading_name.csv', 'TRADING_NAME', 'tradingNames', 'name'),
                ('companies_website.csv', 'WEBSITE', 'websites', 'url')):
            for row in _rows(archive, name):
                entity = registered.get(row['NZBN'])
                value = row[column].strip()
                if entity and value.lower() not in _NO_VALUE:
                    entity.setdefault(key, []).append({item_key: value})

    return list(registered.values()), gone


class ConnectNzbnBulk(models.Model):
    """A Companies Office bulk data file: the zip the register shares on Box
    every month. The cron reads it once into a queue of register entries,
    then works through the queue, creating and refreshing listings."""

    _name = 'connect.nzbn.bulk'
    _description = 'NZBN Bulk Data File'
    _order = 'id desc'

    name = fields.Char(string='File', required=True, readonly=True)
    attachment_id = fields.Many2one('ir.attachment', string='Zip', readonly=True, ondelete='set null')
    state = fields.Selection(
        [('waiting', 'Waiting'), ('running', 'Updating Listings'), ('done', 'Done'), ('failed', 'Failed')],
        default='waiting', required=True, readonly=True)
    matched_count = fields.Integer(
        string='Businesses Matched', readonly=True,
        help='Registered companies in the file with a public New Zealand address and an industry '
             'code one of the categories takes.')
    remaining_count = fields.Integer(string='Still to Do', readonly=True)
    created_count = fields.Integer(string='Listings Created', readonly=True)
    updated_count = fields.Integer(string='Listings Refreshed', readonly=True)
    unpublished_count = fields.Integer(
        string='Listings Unpublished', readonly=True,
        help='Published listings whose company the file no longer shows as registered.')
    started_on = fields.Datetime(readonly=True)
    done_on = fields.Datetime(readonly=True)
    last_error = fields.Char(readonly=True)

    @api.model
    def _create_from_upload(self, filename, fileobj):
        """A bulk data file uploaded from /connect/nzbn/bulk/upload, queued
        for the cron."""
        try:
            with zipfile.ZipFile(fileobj) as archive:
                check_bulk_file(archive)
        except zipfile.BadZipFile:
            raise UserError(_('This file is not a zip. Upload the zip from the "Companies Office Bulk Data" '
                              'folder on Box as it is, without unpacking it.'))
        fileobj.seek(0)
        bulk = self.create({'name': filename})
        bulk.attachment_id = self.env['ir.attachment'].sudo().create({
            'name': filename,
            'raw': fileobj.read(),
            'mimetype': 'application/zip',
            'res_model': self._name,
            'res_id': bulk.id,
        })
        self._trigger_cron()
        return bulk

    def _trigger_cron(self):
        self.env.ref('aveenix_connect.ir_cron_connect_nzbn_bulk')._trigger()

    def action_upload(self):
        return {'type': 'ir.actions.act_url', 'url': '/connect/nzbn/bulk/upload', 'target': 'self'}

    def action_run_again(self):
        """Read the file again, e.g. after changing the categories' industry codes."""
        for bulk in self:
            if not bulk.attachment_id:
                raise UserError(_('The zip of "%s" has been deleted; upload it again.', bulk.name))
        self.env['connect.nzbn.bulk.line'].sudo().search([('bulk_id', 'in', self.ids)])._drop()
        self.write({
            'state': 'waiting', 'matched_count': 0, 'remaining_count': 0, 'created_count': 0,
            'updated_count': 0, 'unpublished_count': 0, 'started_on': False, 'done_on': False,
            'last_error': False,
        })
        self._trigger_cron()

    @api.model
    def _cron_process(self):
        """Work on the oldest file not done yet: read it into the queue, then
        apply the queue batch by batch for as long as the cron has time."""
        bulk = self.search([('state', 'in', ('waiting', 'running'))], order='id', limit=1)
        if bulk.state == 'waiting':
            bulk._read_into_queue()
        elif bulk.state == 'running':
            bulk._apply_queue()

    def _open_file(self):
        attachment = self.attachment_id.sudo()
        if not attachment:
            raise UserError(_('The zip of this import has been deleted; upload it again.'))
        if attachment.store_fname:
            return open(attachment._full_path(attachment.store_fname), 'rb')
        return io.BytesIO(attachment.raw)

    def _read_into_queue(self):
        self.ensure_one()
        published = set(self.env['connect.business'].sudo().search(
            [('nzbn', '!=', False), ('is_published', '=', True)]).mapped('nzbn'))
        try:
            with self._open_file() as fileobj:
                matched, gone = read_bulk_file(
                    fileobj, self.env['connect.category']._industry_matcher(), published)
        except (UserError, zipfile.BadZipFile, csv.Error, UnicodeDecodeError, OSError) as e:
            _logger.warning('NZBN bulk data file %s (#%s) could not be read: %s', self.name, self.id, e)
            self.write({'state': 'failed', 'last_error': str(e)})
            return
        entries = matched + gone
        Line = self.env['connect.nzbn.bulk.line'].sudo()
        for start in range(0, len(entries), _QUEUE_BATCH):
            Line.create([{'bulk_id': self.id, 'nzbn': entity['nzbn'], 'entity': entity}
                         for entity in entries[start:start + _QUEUE_BATCH]])
        self.write({
            'state': 'running' if entries else 'done',
            'matched_count': len(matched),
            'remaining_count': len(entries),
            'started_on': fields.Datetime.now(),
            'done_on': False if entries else fields.Datetime.now(),
            'last_error': False,
        })
        _logger.info('NZBN bulk data file %s (#%s): %s companies matched, %s listings to unpublish',
                     self.name, self.id, len(matched), len(gone))
        self.env['ir.cron']._commit_progress(1, remaining=len(entries))

    def _apply_queue(self):
        self.ensure_one()
        Line = self.env['connect.nzbn.bulk.line'].sudo()
        category_for_code = self.env['connect.category']._industry_matcher()
        while lines := Line.search([('bulk_id', '=', self.id)], order='id', limit=_BATCH):
            self._apply_entries([line.entity for line in lines], category_for_code)
            lines._drop()
            remaining = Line.search_count([('bulk_id', '=', self.id)])
            self.write({'remaining_count': remaining} if remaining else
                       {'remaining_count': 0, 'state': 'done', 'done_on': fields.Datetime.now()})
            if not self.env['ir.cron']._commit_progress(len(lines), remaining=remaining):
                return
        if self.state == 'running':  # nothing was queued
            self.write({'state': 'done', 'done_on': fields.Datetime.now()})

    def _apply_entries(self, entities, category_for_code):
        """Create a published listing for each new registered company and
        refresh the listings already there (owners' details win, see
        _apply_nzbn). An existing listing is never published again: the
        team may have taken it down on the business's request."""
        client = self.env['connect.nzbn.client']
        Business = self.env['connect.business'].sudo().with_context(active_test=False)
        entities = {entity['nzbn']: entity for entity in entities}

        def category_ids(entity):
            return {category_for_code(industry['classificationCode'])
                    for industry in entity.get('industryClassifications', [])} - {None}

        created = updated = unpublished = 0
        for business in Business.search([('nzbn', 'in', list(entities))]):
            entity = entities.pop(business.nzbn)
            was_published = business.is_published
            business._apply_nzbn(entity, synced=False)
            if not client.is_registered(entity):
                unpublished += was_published and not business.is_published
                continue
            updated += 1
            new_categories = category_ids(entity) - set(business.category_ids.ids)
            if new_categories and not business.owner_id:
                business.category_ids = [Command.link(category_id) for category_id in new_categories]

        new = [dict(client.listing_values(entity),
                    category_ids=[Command.set(list(category_ids(entity)))],
                    is_published=True)
               for entity in entities.values() if client.is_registered(entity)]
        if new:
            Business.with_context(mail_create_nolog=True, tracking_disable=True).create(new)
            created = len(new)
        self.write({
            'created_count': self.created_count + created,
            'updated_count': self.updated_count + updated,
            'unpublished_count': self.unpublished_count + unpublished,
        })


class ConnectNzbnBulkLine(models.Model):
    """A register entry read from a bulk data file, waiting for the cron;
    deleted once applied."""

    _name = 'connect.nzbn.bulk.line'
    _description = 'NZBN Bulk Data Entry'
    _log_access = False

    bulk_id = fields.Many2one('connect.nzbn.bulk', required=True, index=True, ondelete='cascade')
    nzbn = fields.Char(required=True)
    entity = fields.Json(required=True)

    def _drop(self):
        """Delete the entries without unlink's log line of every id: a file
        queues tens of thousands. Nothing refers to them."""
        self.env.cr.execute('DELETE FROM connect_nzbn_bulk_line WHERE id = ANY(%s)', [self.ids])
        self.invalidate_model()
