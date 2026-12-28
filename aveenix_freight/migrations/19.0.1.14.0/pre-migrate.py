from odoo.tools.sql import column_exists, create_column, table_exists


def migrate(cr, version):
    """Job charges get a vendor price (cost_unit). Made here, so the ORM does
    not compute it on update: its compute prices the whole charge again,
    which would undo the prices set by hand. Jobs priced so far had no vendor
    and no markup, so their vendor price is their price. A database from
    before job charges existed has none to keep."""
    if table_exists(cr, 'freight_shipment_charge') and not column_exists(cr, 'freight_shipment_charge', 'cost_unit'):
        create_column(cr, 'freight_shipment_charge', 'cost_unit', 'numeric')
        cr.execute("UPDATE freight_shipment_charge SET cost_unit = price_unit")
