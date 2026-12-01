"""Read-only hotel request intake preview on structured synthetic events."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import re
import sys

CHANNELS = {'call', 'sms'}
ACTIONS = {'request', 'follow_up', 'additional', 'cancellation', 'confirmation'}
STATES = {'open', 'fulfilled', 'cancelled'}
MAX_EVENTS = 5000
FIELDS = ('property_id', 'stay_id', 'room_id', 'request_type', 'item', 'destination', 'service_slot')
REQUIRED = ('event_id', 'occurred_at', 'channel', 'action', 'quantity', 'state', *FIELDS)
OPTIONAL = {'references_event_id', 'message'}

def token(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 120:
        raise ValueError('expected a nonempty string of at most 120 characters')
    value = value.strip()
    try:
        value.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise ValueError('expected valid Unicode text') from exc
    return value

def parse_time(value):
    value = token(value)
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])', value):
        raise ValueError('occurred_at must be an ISO datetime with seconds and timezone')
    # Python 3.10 accepts only 3 or 6 fractional digits in fromisoformat.
    value = re.sub(r'\.([0-9]{1,6})(?=Z|[+-])',
                   lambda match: '.' + match.group(1).ljust(6, '0'), value)
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError('invalid occurred_at') from exc

def normalize(raw):
    if not isinstance(raw, dict):
        raise ValueError('each event must be an object')
    if missing := set(REQUIRED) - raw.keys():
        raise ValueError('missing fields: ' + ', '.join(sorted(missing)))
    if unknown := raw.keys() - set(REQUIRED) - OPTIONAL:
        raise ValueError('unknown fields: ' + ', '.join(sorted(unknown)))
    result = {key: token(raw[key]) for key in REQUIRED if key not in ('quantity', 'occurred_at')}
    result['occurred_at'] = parse_time(raw['occurred_at'])
    if result['channel'] not in CHANNELS or result['action'] not in ACTIONS or result['state'] not in STATES:
        raise ValueError('unrecognized channel, action, or state')
    if type(raw['quantity']) is not int or not 1 <= raw['quantity'] <= 100:
        raise ValueError('quantity must be an integer between 1 and 100')
    result['quantity'] = raw['quantity']
    if 'references_event_id' in raw:
        result['references_event_id'] = token(raw['references_event_id'])
    if 'message' in raw:
        message = raw['message']
        if not isinstance(message, str) or len(message) > 400:
            raise ValueError('message must be text up to 400 characters')
        try:
            message.encode('utf-8')
        except UnicodeEncodeError as exc:
            raise ValueError('message must be valid Unicode text') from exc
        result['message'] = message
    return result

def matching_key(event):
    # IDs and categorical codes are exact, not fuzzy or case folded.
    return tuple(event[k] for k in FIELDS) + (event['quantity'],)

def preview(events, window_minutes=20):
    if type(window_minutes) is not int or not 1 <= window_minutes <= 120:
        raise ValueError('window must be an integer from 1 to 120 minutes')
    if not isinstance(events, list) or len(events) > MAX_EVENTS:
        raise ValueError(f'input must be an event array with at most {MAX_EVENTS} records')
    normalized = {}
    repeats = 0
    for index, raw in enumerate(events, 1):
        try:
            event = normalize(raw)
        except ValueError as exc:
            raise ValueError(f'event {index}: {exc}') from exc
        event_id = event['event_id']
        if event_id in normalized:
            if normalized[event_id] != event:
                raise ValueError(f'event {index}: conflicting records for {event_id!r}')
            repeats += 1
        normalized[event_id] = event
    # At the same instant, terminal records and amendments are processed first.
    # Strictly earlier request anchors are required to avoid guessing chronology.
    def sort_key(e):
        return e['occurred_at'], e['action'] not in {'cancellation', 'confirmation'}, e['event_id']

    # Index potential anchors before evaluation so an arbitrary event-ID sort
    # cannot hide a simultaneous competing request from a follow-up.
    simultaneous_anchors = defaultdict(set)
    for event in normalized.values():
        if event['state'] == 'open' and (
            event['action'] == 'additional'
            or (event['action'] == 'request' and 'references_event_id' not in event)
        ):
            simultaneous_anchors[matching_key(event), event['occurred_at']].add(event['event_id'])

    active = defaultdict(list)
    anchor_ids = set()
    unbound_terminal_times = set()
    seen = {}
    closed = set()
    results = []
    for e in sorted(normalized.values(), key=sort_key):
        eid = e['event_id']
        ref = e.get('references_event_id')
        k = matching_key(e)
        earlier = lambda candidate: candidate['occurred_at'] < e['occurred_at']
        def usable(candidate):
            return (candidate['event_id'] not in closed and earlier(candidate) and
                    (e['occurred_at'] - candidate['occurred_at']).total_seconds() <= 60 * window_minutes)
        open_matches = [a for a in active[k] if usable(a)]
        eligible = [a for a in open_matches if a['channel'] != e['channel']]
        peers = simultaneous_anchors.get((k, e['occurred_at']), ())
        same_timestamp = len(peers) > (eid in peers)
        target = seen.get(ref)
        status, reason, anchor = 'distinct', 'No eligible cross-channel anchor.', None

        if e['action'] in {'cancellation', 'confirmation'}:
            terminal = e['action'] == 'cancellation' or e['state'] != 'open'
            status, reason = 'ignore', 'Lifecycle event; not a new request.'
            if ref and target and matching_key(target) == k and earlier(target) and ref in anchor_ids:
                if terminal:
                    closed.add(ref)
            elif terminal:
                status, reason = 'review', 'Terminal event has no confirmed earlier request.'
                unbound_terminal_times.add((k, e['occurred_at']))
                closed.update(a['event_id'] for a in open_matches)
            elif ref:
                status, reason = 'review', 'Lifecycle reference cannot be confirmed.'
        elif (k, e['occurred_at']) in unbound_terminal_times:
            status, reason = 'review', 'A matching terminal event shares this timestamp; request order is unresolved.'
        elif e['state'] != 'open':
            status, reason = 'ignore', 'Only open service requests can be linked.'
        elif e['action'] == 'additional':
            reason = 'Guest explicitly requested additional service.'
        elif ref is not None:
            if (target is not None and ref in anchor_ids
                    and target['state'] == 'open' and matching_key(target) == k
                    and usable(target) and target['channel'] != e['channel']):
                status, reason, anchor = 'suggest_link', 'Explicit reference and exact stay/service match.', ref
            else:
                status, reason = 'review', 'Reference is missing, closed, outside the window, or inconsistent.'
        elif e['action'] == 'follow_up':
            if len(open_matches) == len(eligible) == 1 and not same_timestamp:
                status, reason, anchor = 'suggest_link', 'Explicit follow-up with one exact cross-channel anchor.', eligible[0]['event_id']
            else:
                status, reason = ('review', 'Multiple open matches; staff must select an anchor.') if len(open_matches) > 1 or same_timestamp else ('review', 'Follow-up lacks a unique earlier open match.')
        elif eligible or same_timestamp:
            status, reason = 'review', 'Matching request details alone cannot distinguish a repeat from a new request.'
        if (e['state'] == 'open' and e['action'] in {'request', 'additional'}
                and (k, e['occurred_at']) not in unbound_terminal_times
                and (status == 'distinct' or (status == 'review' and ref is None))):
            active[k].append(e)
            anchor_ids.add(eid)
        seen[eid] = e
        results.append({'event_id': eid, 'occurred_at': e['occurred_at'].isoformat(),
                        'channel': e['channel'], 'decision': status, 'anchor_event_id': anchor, 'reason': reason,
                        'request': {key: e[key] for key in ('request_type', 'item', 'quantity', 'destination', 'service_slot')}})
    counts = {k: sum(r['decision'] == k for r in results) for k in ('suggest_link', 'review', 'distinct', 'ignore')}
    return {'read_only': True, 'window_minutes': window_minutes, 'counts': counts,
            'ignored_exact_replays': repeats, 'events': results}

def render(report):
    esc = lambda s: html.escape(str(s), quote=True)
    cards = ''.join(f'<div><strong>{n}</strong><span>{esc(k.replace("_", " "))}</span></div>' for k, n in report['counts'].items())
    def request_text(request):
        return f"{request['quantity']} × {request['item'].replace('_', ' ')} · {request['destination'].replace('_', ' ')} · {request['service_slot']}"
    rows = ''.join('<tr>'+''.join(f'<td>{esc(v)}</td>' for v in (r['occurred_at'], r['event_id'], r['channel'], request_text(r['request']), r['decision'].replace('_',' '), r['anchor_event_id'] or '·', r['reason']))+'</tr>' for r in report['events'])
    return f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Guest Request Link Preview</title>
<style>body{{background:#f1f5f4;color:#193330;font:16px system-ui;margin:0}} main{{max-width:1080px;margin:auto;padding:3rem 1rem}} h1{{font-size:clamp(2rem,6vw,3.3rem);margin:.35em 0}} small{{text-transform:uppercase;letter-spacing:.16em;color:#287768;font-weight:700}} .cards{{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));margin:2rem 0}} .cards div{{background:#fff;padding:1.2rem;border-radius:12px}} strong,span{{display:block}} strong{{font-size:2rem}} .table{{overflow:auto}}table{{border-collapse:collapse;background:#fff;width:100%;text-align:left}} th,td{{padding:.85em;border-bottom:1px solid #dce7e4}} th{{background:#1c4841;color:#fff}} footer{{margin-top:1.5em}}</style>
<main><small>Independent prototype · offline · review only</small><h1>Guest Request Link Preview</h1><p>Spot a likely repeat across calls and texts without silently merging separate requests.</p><div class="cards">{cards}</div>
<div class="table"><table><thead><tr><th>Time</th><th>Event</th><th>Channel</th><th>Service</th><th>Decision</th><th>Suggested anchor</th><th>Why</th></tr></thead><tbody>{rows}</tbody></table></div><footer>{report['window_minutes']}-minute lookback · {report['ignored_exact_replays']} exact replays ignored · no write-back</footer></main></html>'''

def no_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f'duplicate JSON field: {key!r}')
        out[key] = value
    return out

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('events', nargs='?', type=Path, default=Path(__file__).with_name('demo-events.json'))
    p.add_argument('--window-minutes', type=int, default=20)
    p.add_argument('--html', type=Path, help='Write a standalone HTML report')
    args = p.parse_args(argv)
    try:
        if args.html and (
            args.html.resolve() == args.events.resolve()
            or (args.html.exists() and args.html.samefile(args.events))
        ):
            raise ValueError('HTML output may not overwrite the input')
        if args.events.stat().st_size > 5_000_000:
            raise ValueError('input exceeds 5 MB')
        report = preview(json.loads(args.events.read_text(encoding='utf-8'), object_pairs_hook=no_duplicate_keys), args.window_minutes)
        if args.html:
            args.html.write_text(render(report), encoding='utf-8')
        print(json.dumps(report, indent=2, ensure_ascii=False))
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        print(f'Input/output error: {exc}', file=sys.stderr)
        return 2
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
