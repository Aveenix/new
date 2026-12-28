from odoo import SUPERUSER_ID, Command, api
from odoo.tools.sql import column_exists, table_exists


def migrate(cr, version):
    """Rate cards as the customer's price list (a row per charge, 20FT and
    40FT prices), the jobs a charge applies to on the charge itself, FAF and
    congestion apart, and the depot / port booking fees as charges priced on
    the rate cards. The old columns and the booking fee table are still in
    the database here: their data is carried over, as far as it goes. A
    rate card line's own conditions (empty / full, site, port, weight band)
    have no place any more: import the customer's price list again."""
    env = api.Environment(cr, SUPERUSER_ID, {})

    # Quote and shipment numbers for every company of the group: they were the
    # main company's, so a branch (Aveenix Freight) found none.
    for xmlid in ('aveenix_freight.seq_freight_quote', 'aveenix_freight.seq_freight_shipment'):
        sequence = env.ref(xmlid, raise_if_not_found=False)
        if sequence:
            sequence.company_id = False

    # FAF and congestion: both where "FAF & Congestion Apply" was ticked.
    if column_exists(cr, 'product_template', 'freight_truck_movement'):
        cr.execute("""
            UPDATE product_template
               SET freight_faf = COALESCE(freight_truck_movement, FALSE),
                   freight_congestion = COALESCE(freight_truck_movement, FALSE)
             WHERE freight_charge_type IS NOT NULL
        """)

    # The single leg charge: a surcharge on 1 way moves.
    cr.execute("""
        UPDATE product_template
           SET freight_charge_type = 'surcharge', freight_move_type = 'one_way', freight_auto = TRUE
         WHERE freight_charge_type = 'single_leg'
    """)
    cr.execute("""
        UPDATE freight_shipment_charge c
           SET auto_key = 'charge:' || c.product_id
         WHERE c.auto_key = 'single_leg'
    """)
    cr.execute("""
        UPDATE freight_shipment_charge
           SET auto_key = 'charge:' || substring(auto_key FROM 11)
         WHERE auto_key LIKE 'surcharge:%'
    """)
    overweight = env.ref('aveenix_freight.product_freight_overweight', raise_if_not_found=False)
    if overweight and not (overweight.freight_min_weight_kg or overweight.freight_max_weight_kg):
        overweight.freight_min_weight_kg = 25000

    if column_exists(cr, 'freight_rate_card_line', 'price'):
        # A charge priced per tonne on every line of it.
        if column_exists(cr, 'freight_rate_card_line', 'basis'):
            cr.execute("""
                UPDATE product_template t
                   SET freight_basis = 'tonne'
                 WHERE EXISTS (SELECT 1 FROM freight_rate_card_line l JOIN product_product p ON p.id = l.product_id
                                WHERE p.product_tmpl_id = t.id AND l.basis = 'tonne')
                   AND NOT EXISTS (SELECT 1 FROM freight_rate_card_line l JOIN product_product p ON p.id = l.product_id
                                    WHERE p.product_tmpl_id = t.id AND l.basis = 'container')
            """)
        # The price in its size's column, both for a line of every size...
        cr.execute("""
            UPDATE freight_rate_card_line
               SET price_20 = CASE WHEN container_size IS NULL OR container_size = '20' THEN price ELSE 0 END,
                   price_40 = CASE WHEN container_size IS NULL OR container_size = '40' THEN price ELSE 0 END
        """)
        # ...then one row per charge: the first price of each size.
        cr.execute("""
            WITH agg AS (
                SELECT card_id, product_id, MIN(id) AS keep_id,
                       (ARRAY_AGG(price_20 ORDER BY sequence, id) FILTER (WHERE price_20 <> 0))[1] AS p20,
                       (ARRAY_AGG(price_40 ORDER BY sequence, id) FILTER (WHERE price_40 <> 0))[1] AS p40
                  FROM freight_rate_card_line
              GROUP BY card_id, product_id
            )
            UPDATE freight_rate_card_line l
               SET price_20 = COALESCE(agg.p20, 0), price_40 = COALESCE(agg.p40, 0)
              FROM agg
             WHERE l.id = agg.keep_id
        """)
        cr.execute("""
            DELETE FROM freight_rate_card_line l
             USING (SELECT card_id, product_id, MIN(id) AS keep_id
                      FROM freight_rate_card_line GROUP BY card_id, product_id) k
             WHERE l.card_id = k.card_id AND l.product_id = k.product_id AND l.id <> k.keep_id
        """)

    # Booking fees: a charge each, priced on every rate card of its company.
    if table_exists(cr, 'freight_port_fee'):
        cr.execute("""
            SELECT id, port_id, name, amount, auto_apply, company_id
              FROM freight_port_fee ORDER BY port_id, sequence, id
        """)
        fees = cr.dictfetchall()
        booking_fee = env.ref('aveenix_freight.product_freight_booking_fee', raise_if_not_found=False)
        taxes = booking_fee.taxes_id if booking_fee else env['account.tax']
        Card = env['freight.rate.card'].with_context(active_test=False)
        has_fee_column = column_exists(cr, 'freight_shipment_charge', 'port_fee_id')
        for fee in fees:
            product = env['product.product'].create({
                'name': fee['name'],
                'type': 'service',
                'sale_ok': False,
                'purchase_ok': False,
                'list_price': fee['amount'],
                'taxes_id': [Command.set(taxes.ids)],
                'freight_charge_type': 'booking_fee',
                'freight_port_ids': [Command.set([fee['port_id']])],
                'freight_auto': bool(fee['auto_apply']),
            })
            cards = Card.search([('company_id', '=', fee['company_id'])])
            if not cards:
                cards = Card.create({'name': 'Standard', 'is_default': True, 'company_id': fee['company_id']})
            for card in cards:
                card.line_ids = [Command.create({
                    'product_id': product.id, 'price_20': fee['amount'], 'price_40': fee['amount'], 'sequence': 900,
                })]
            if has_fee_column:
                cr.execute("""
                    UPDATE freight_shipment_charge
                       SET product_id = %(product)s,
                           auto_key = CASE WHEN auto_key IS NULL THEN NULL ELSE 'charge:' || %(product)s END
                     WHERE port_fee_id = %(fee)s
                """, {'product': product.id, 'fee': fee['id']})
