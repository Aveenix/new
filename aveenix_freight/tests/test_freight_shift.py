from datetime import datetime

import pytz
from freezegun import freeze_time

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged

from .test_freight_dispatch import FreightDispatchCommon

AUCKLAND = pytz.timezone('Pacific/Auckland')


def utc(*local):
    """A pickup time in Auckland (NZDT, UTC+13 in December), as stored (UTC)."""
    return AUCKLAND.localize(datetime(*local)).astimezone(pytz.utc).replace(tzinfo=None)


@tagged('post_install', '-at_install')
class TestFreightShift(FreightDispatchCommon, TransactionCase):
    """Pickup shifts (the v14 Picking Dashboard): day 06:00-18:00, night
    18:00-06:00, in the company's timezone."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.tz = 'Pacific/Auckland'
        cls._setup_dispatch()

    def _job(self, number, pickup, state='booked'):
        cycle = self.env['freight.container.cycle'].create({
            'name': number, 'cycle_type': 'export', 'partner_id': self.customer.id,
            'site_id': self.cycle.site_id.id, 'depot_id': self.cycle.depot_id.id,
            'port_id': self.cycle.port_id.id, 'container_type': '40hc',
        })
        cycle.action_create_first_job()
        job = cycle.first_job_id
        job.pickup_datetime = pickup
        if state != 'draft':
            job.action_book()
        if state == 'in_transit':
            job.action_depart()
        return job

    def test_shift_of_the_pickup(self):
        for pickup, shift in [
            (utc(2026, 12, 18, 10, 0), '2026-12-18 Fri Day Shift'),
            (utc(2026, 12, 18, 18, 0), '2026-12-18 Fri Day Shift'),
            (utc(2026, 12, 18, 18, 1), '2026-12-18 Fri Night Shift'),
            # After midnight: still the night shift that started the evening before.
            (utc(2026, 12, 19, 2, 0), '2026-12-18 Fri Night Shift'),
            (utc(2026, 12, 19, 6, 0), '2026-12-18 Fri Night Shift'),
            (utc(2026, 12, 19, 6, 1), '2026-12-19 Sat Day Shift'),
            (False, False),
        ]:
            self.job.pickup_datetime = pickup
            self.assertEqual(self.job.pickup_shift, shift, pickup)

        self.job.pickup_datetime = utc(2026, 12, 18, 22, 0)
        Job = self.env['freight.shipment']
        self.assertIn(self.job, Job.search([('pickup_shift', '=like', '% Night Shift')]))
        self.assertNotIn(self.job, Job.search([('pickup_shift', '=like', '% Day Shift')]))

    def test_move_to_another_shift(self):
        """Dragged onto another shift: same time of day on a shift of the same
        kind, else 30 minutes after the shift starts."""
        self.job.pickup_datetime = utc(2026, 12, 18, 10, 0)
        self.job.pickup_shift = '2026-12-19 Sat Day Shift'
        self.assertEqual(self.job.pickup_datetime, utc(2026, 12, 19, 10, 0))
        self.job.pickup_shift = '2026-12-19 Sat Night Shift'
        self.assertEqual(self.job.pickup_datetime, utc(2026, 12, 19, 18, 30))

        self.job.pickup_datetime = utc(2026, 12, 20, 2, 0)
        self.assertEqual(self.job.pickup_shift, '2026-12-19 Sat Night Shift')
        self.job.pickup_shift = '2026-12-20 Sun Night Shift'
        self.assertEqual(self.job.pickup_datetime, utc(2026, 12, 21, 2, 0))

        # A job with no pickup time yet starts 30 minutes into the shift.
        self.job.pickup_shift = False
        self.assertFalse(self.job.pickup_datetime)
        self.job.pickup_shift = '2026-12-21 Mon Day Shift'
        self.assertEqual(self.job.pickup_datetime, utc(2026, 12, 21, 6, 30))

        for wrong in ('tomorrow', '2026-12-21 Tue Day Shift'):
            with self.assertRaises(ValidationError):
                self.job.pickup_shift = wrong

    def test_lapsed_jobs_move_to_the_next_shift(self):
        """A booked job not picked up by the end of its shift moves to the next
        one; jobs on the road, not booked yet or still in their shift stay."""
        self.job.pickup_datetime = utc(2026, 12, 18, 20, 0)
        moving = self._job('MSCU1234565', utc(2026, 12, 18, 20, 0), state='in_transit')
        draft = self._job('TGHU7654321', utc(2026, 12, 18, 20, 0), state='draft')
        later = self._job('OOLU1112223', utc(2026, 12, 19, 9, 0))
        Job = self.env['freight.shipment']

        with freeze_time(utc(2026, 12, 19, 5, 59)):
            Job._cron_move_lapsed_jobs()
        self.assertEqual(self.job.pickup_datetime, utc(2026, 12, 18, 20, 0))

        with freeze_time(utc(2026, 12, 19, 6, 5)):
            Job._cron_move_lapsed_jobs()
            Job._cron_move_lapsed_jobs()
        self.assertEqual(self.job.pickup_datetime, utc(2026, 12, 19, 6, 30))
        self.assertEqual(self.job.pickup_shift, '2026-12-19 Sat Day Shift')
        self.assertEqual(moving.pickup_datetime, utc(2026, 12, 18, 20, 0))
        self.assertEqual(draft.pickup_datetime, utc(2026, 12, 18, 20, 0))
        self.assertEqual(later.pickup_datetime, utc(2026, 12, 19, 9, 0))

        with freeze_time(utc(2026, 12, 19, 18, 10)):
            Job._cron_move_lapsed_jobs()
        self.assertEqual((self.job | later).mapped('pickup_datetime'), [utc(2026, 12, 19, 18, 30)] * 2)

    def test_shift_board_columns(self):
        """The board shows the shift on now and the next three, empty ones
        too, after the shifts that have jobs; jobs with no pickup time last."""
        self.job.pickup_datetime = utc(2026, 12, 16, 8, 0)
        self._job('MSCU1234565', False)
        Job = self.env['freight.shipment'].with_context(freight_dispatch_board=True, read_group_expand=True)
        with freeze_time(utc(2026, 12, 19, 20, 0)):
            groups = Job.web_read_group(
                [('cycle_id', '!=', False), ('state', '=', 'booked')], ['pickup_shift'], ['__count'])['groups']
        self.assertEqual([(g['pickup_shift'], g['__count']) for g in groups], [
            ('2026-12-16 Wed Day Shift', 1),
            ('2026-12-19 Sat Night Shift', 0),
            ('2026-12-20 Sun Day Shift', 0),
            ('2026-12-20 Sun Night Shift', 0),
            ('2026-12-21 Mon Day Shift', 0),
            (False, 1),
        ])
