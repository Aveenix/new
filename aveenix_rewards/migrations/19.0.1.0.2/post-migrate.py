from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Reward numbers for every company of the group: the sequences were the
    main company's, so orders of a branch (Aveenix Express) found none."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    for xmlid in ('aveenix_rewards.seq_aveenix_reward_record', 'aveenix_rewards.seq_aveenix_reward_redemption'):
        sequence = env.ref(xmlid, raise_if_not_found=False)
        if sequence:
            sequence.company_id = False
