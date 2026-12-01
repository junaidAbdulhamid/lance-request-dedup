# Guest Request Link Preview

**One guest request, two channels.** A guest calls for two towels, then texts to ask about the same order. This read-only prototype suggests a link to the original request. It leaves “two more towels” and an unrelated request from the same room separate.

This is an independent, offline portfolio demo inspired by [Lance Guest Communications](https://lance.center/product/guest-communications) and [Lance AI Task Management](https://www.lance.live/news/ai-task-management). Lance publicly documents connected call/SMS threads and routed work orders. This demo explores a review step ahead of any merge; it does not claim Lance lacks an equivalent feature. No affiliation, API access, live hotel data, messages, or writes.

## Run the demo

Requires Python 3.10 or newer, with no dependencies.

```sh
python lance_dedup.py --html preview.html
python -m unittest -v
```

The first command reads the included synthetic events, prints JSON and writes an offline HTML report. Open `preview.html` in a browser. [Example JSON](demo-output.json) and [example HTML](demo.html) are included.

| Case | Preview |
| --- | --- |
| SMS explicitly follows up on one earlier towel call | Suggest a link to the earlier call |
| Guest asks for two more towels | Keep separate |
| Guest also asks for water | Keep separate |
| Later call could refer to either open towel request | Staff review |
| SMS follows up on the already fulfilled request | Staff review |
| An event is re-delivered with the same ID and content | Ignore the replay |

The fixture has 10 deliveries and 9 distinct events: **1 suggested link, 3 reviews, 4 distinct requests, 1 ignored lifecycle event**. It also ignores one exact replay.

## Compare your own synthetic events

```sh
python lance_dedup.py events.json --window-minutes 20 --html preview.html
```

Supply a JSON array of normalized records; see [the fixture](demo-events.json) for fields. Every event needs a unique `event_id` and timezone-aware `occurred_at`, a `channel` (`call` or `sms`), an `action` (`request`, `follow_up`, `additional`, `cancellation`, or `confirmation`), and a `state` (`open`, `fulfilled`, or `cancelled`). Required matching fields are `property_id`, `stay_id`, `room_id`, `request_type`, `item`, `quantity` (positive integer up to 100), `destination`, and `service_slot`. Structured IDs and codes are case sensitive after trimming. An event may include `references_event_id` and a human-readable `message`. The message is never parsed or echoed into the report. The report shows normalized service details but omits property, stay, and room identifiers.

- A suggestion requires an earlier open request on the other channel within the time window, exact matching fields, and either an explicit valid event reference or a classified follow-up with a unique possible anchor across both channels.
- Plain lookalikes are sent to review rather than linked automatically. Valid terminal events close their named anchor. An unbound terminal event with matching earlier or simultaneous requests makes those anchors ineligible rather than guessing which was closed.
- Inputs are sorted by timestamp and reported in UTC; equal timestamps never establish which event happened first. A simultaneous competing request sends an unreferenced follow-up to review regardless of event ID order. Identical replays don't count twice; conflicting payloads for one ID fail fast.
- This prototype accepts post-classification data. It does not transcribe calls, infer intent from messages, resolve chat identity, model hotel operations beyond the included events, or change a work order.

The lookback is 1–120 minutes (default 20), input limit is 5 MB / 5,000 records, and exit status is 2 for invalid input or file errors. A successful preview exits 0 regardless of the recommendations.
