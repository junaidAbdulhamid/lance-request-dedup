import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from lance_dedup import preview, render, parse_time

DIR = Path(__file__).resolve().parent

def event(event_id, minute, **changes):
    return dict({
        'event_id': event_id, 'occurred_at': f'2026-11-30T12:{minute:02}:00Z',
        'channel': 'call', 'action': 'request', 'quantity': 2, 'state': 'open',
        'property_id': 'hotel', 'stay_id': 'stay-a', 'room_id': '300',
        'request_type': 'housekeeping', 'item': 'towels', 'destination': 'room',
        'service_slot': 'now',
    }, **changes)

class PreviewTests(unittest.TestCase):
    def decision(self, events, eid='second', **kw):
        return next(r for r in preview(events, **kw)['events'] if r['event_id'] == eid)
    def test_demo(self):
        with (DIR / 'demo-events.json').open() as f:
            report = preview(json.load(f))
        self.assertEqual(report['counts'], {'suggest_link': 1, 'review': 3, 'distinct': 4, 'ignore': 1})
        self.assertEqual(report['ignored_exact_replays'], 1)
    def test_out_of_order_uses_timestamp(self):
        first = event('first', 0)
        second = event('second', 2, channel='sms', action='follow_up')
        self.assertEqual(self.decision([second, first])['anchor_event_id'], 'first')
    def test_exact_matching_only(self):
        first = event('first', 0)
        for field, value in [('property_id','hotel2'), ('room_id','301'), ('stay_id','stay-b'),
                             ('item','water'), ('quantity',3), ('destination','lobby'),
                             ('service_slot','tomorrow'), ('request_type','maintenance')]:
            with self.subTest(field=field):
                second = event('second', 2, channel='sms', action='follow_up', **{field:value})
                self.assertEqual(self.decision([second, first])['decision'], 'review')
    def test_same_channel_match_creates_ambiguity(self):
        self.assertEqual(self.decision([event('first', 1), event('third', 2, channel='sms'),
                                       event('second', 3, channel='sms', action='follow_up')])['decision'], 'review')
    def test_reference_resolves_competing_open_requests(self):
        self.assertEqual(self.decision([event('first', 1), event('third', 2, action='additional'),
                                       event('second', 3, channel='sms', action='follow_up',
                                             references_event_id='first')])['anchor_event_id'], 'first')
    def test_missing_reference_never_falls_back(self):
        self.assertEqual(self.decision([event('first', 1), event('second', 2, channel='sms',
                                       action='follow_up', references_event_id='not-there')])['decision'], 'review')
    def test_closed_anchor(self):
        first = event('first', 1)
        second = event('second', 3, channel='sms', action='follow_up', references_event_id='first')
        for extra in [{}, {'references_event_id':'first'}, {'references_event_id':'unknown'}]:
            stop = event('stop', 2, action='cancellation', state='cancelled', **extra)
            self.assertEqual(self.decision([first, second, stop])['decision'], 'review')
    def test_terminal_tie_quarantines_request(self):
        first = event('first', 1)
        follow = event('second', 3, channel='sms', action='follow_up', references_event_id='first')
        for extra in [{}, {'references_event_id':'first'}]:
            stop = event('stop', 1, action='cancellation', state='cancelled', **extra)
            self.assertEqual(self.decision([first, stop, follow], 'first')['decision'], 'review')
            self.assertEqual(self.decision([first, stop, follow])['decision'], 'review')
    def test_additional_request_always_distinct(self):
        self.assertEqual(self.decision([event('first', 0), event('second', 1, channel='sms',
                                       action='additional', references_event_id='first')])['decision'], 'distinct')
    def test_equal_timestamp_is_review(self):
        self.assertEqual(self.decision([event('first', 0), event('second', 0, channel='sms',
                                       action='follow_up')])['decision'], 'review')
    def test_simultaneous_competitor_is_visible_regardless_of_id_order(self):
        first = event('first', 0)
        for competing_id in ('aaa', 'zzz'):
            ambiguous = event(competing_id, 2, action='additional')
            second = event('second', 2, channel='sms', action='follow_up')
            self.assertEqual(self.decision([second, first, ambiguous])['decision'], 'review')
            second['references_event_id'] = 'first'
            self.assertEqual(self.decision([second, first, ambiguous])['anchor_event_id'], 'first')

    def test_two_simultaneous_plain_requests_are_both_reviewed(self):
        report = preview([event('first', 0), event('second', 0, channel='sms')])
        self.assertEqual([r['decision'] for r in report['events']], ['review', 'review'])

    def test_equal_instant_replays_produce_stable_utc_report(self):
        first = event('first', 0)
        same_event = dict(first, occurred_at='2026-11-30T13:00:00+01:00')
        report = preview([first, same_event])
        self.assertEqual(report, preview([same_event, first]))
        self.assertEqual(report['ignored_exact_replays'], 1)
        self.assertEqual(report['events'][0]['occurred_at'], '2026-11-30T12:00:00+00:00')
        with self.assertRaisesRegex(ValueError, 'invalid occurred_at'):
            parse_time('0001-01-01T00:00:00+01:00')

    def test_invalid_unicode_fails_before_writing_cli_output(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / 'events.json'
            dest = Path(tmp) / 'demo.html'
            source.write_text(json.dumps([event('first', 0, item=chr(0xD800))]), encoding='utf-8')
            result = subprocess.run([sys.executable, str(DIR / 'lance_dedup.py'), str(source),
                                     '--html', str(dest)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('valid Unicode', result.stderr)
            self.assertFalse(dest.exists())

    def test_cli_does_not_replace_input_through_hard_link(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / 'events.json'
            dest = Path(tmp) / 'demo.html'
            original = json.dumps([event('first', 0)])
            source.write_text(original, encoding='utf-8')
            os.link(source, dest)
            result = subprocess.run([sys.executable, str(DIR / 'lance_dedup.py'), str(source),
                                     '--html', str(dest)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('may not overwrite', result.stderr)
            self.assertEqual(source.read_text(encoding='utf-8'), original)

    def test_window_inclusive(self):
        first = event('first', 0)
        for minute, expected in [(20, 'suggest_link'), (21, 'review')]:
            second = event('second', minute, channel='sms', action='follow_up')
            self.assertEqual(self.decision([first, second])['decision'], expected)
    def test_conflicting_replay_fails(self):
        with self.assertRaisesRegex(ValueError, 'conflicting records'):
            preview([event('first', 0), event('first', 1)])
    def test_iso_fraction_lengths(self):
        for digits in ('1', '12', '123', '1234', '12345', '123456'):
            for offset in ('Z', '+00:00', '-07:30'):
                with self.subTest(digits=digits, offset=offset):
                    parsed = parse_time(f'2026-11-30T12:01:00.{digits}{offset}')
                    self.assertEqual(parsed.microsecond, int(digits.ljust(6, '0')))

    def test_bad_timestamp_and_types(self):
        for bad in ['2026-11-30T12:01:00', '2026-11-30T12:01:00+00:99', '2026-11-31T12:01:00Z']:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_time(bad)
        with self.assertRaisesRegex(ValueError, 'quantity'):
            preview([event('first', 0, quantity=True)])
    def test_escaped_display_and_cli_output(self):
        self.assertIn('&lt;example&gt;', render(preview([event('<example>', 0)])))
        with TemporaryDirectory() as tmp:
            dest = Path(tmp) / 'demo.html'
            result = subprocess.run([sys.executable, str(DIR / 'lance_dedup.py'), '--html', str(dest)],
                                    cwd=tmp, check=True, capture_output=True, text=True)
            self.assertTrue(json.loads(result.stdout)['read_only'])
            self.assertIn('Guest Request Link Preview', dest.read_text(encoding='utf-8'))

if __name__ == '__main__':
    unittest.main()
