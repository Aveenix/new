from odoo import SUPERUSER_ID, api

# Industry codes added to the starter categories in 19.0.1.3.0, with the new
# Transport & Freight category, so more businesses of the bulk data file are
# listed (freight and couriers, taxis, bakeries, child care, trainers...).
ADDED_CODES = {
    'category_restaurants': 'C1174',
    'category_trades': 'O7712, C251130, C251140, C251150, L663947',
    'category_home_garden': 'S9531',
    'category_health': 'Q8790',
    'category_beauty': 'S953942, S953950, S953960, S953970',
    'category_professional': 'K6420, J5420, C1611',
    'category_education': 'Q8710',
    'category_entertainment': 'J5511, N729920, N729930, L663922, L663933',
    'category_transport': 'I',
}


def migrate(cr, version):
    # Add the new codes after the ones each category already has.
    env = api.Environment(cr, SUPERUSER_ID, {})
    for xmlid, codes in ADDED_CODES.items():
        category = env.ref('aveenix_connect.%s' % xmlid, raise_if_not_found=False)
        if category:
            current = category._industry_code_list()
            added = [code for code in codes.split(', ') if code not in current]
            if added:
                category.industry_codes = ', '.join(current + added)
