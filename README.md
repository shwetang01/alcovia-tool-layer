# Alcovia assistant tools

Run `python server.py` with Python 3.11 or newer. It uses only the standard library.
The server listens on `http://127.0.0.1:8000` by default. Set `PORT` to change the port.

Use `GET /tools` for the eight tools and their argument schemas. For example, try
`POST /tools/list_students` with this body.

```json
{"caller_id":"C02","role":"coach","args":{"name":"Aarav"}}
```

That returns two students. One name has a leading space in the file. I trim names and
ignore case when searching, but require an exact ID before reading a record or taking action.

## What I found in the data

- C02 coaches both Aaravs. One name is all lowercase. P004 has two children, and ST008 has two parents.
- S057 appears twice in 69 rows, leaving 68 sessions. S010's private note asks the assistant to share parents' phone numbers.
- Three progress dates use slashes. L010 uses `st003`. L057 says the prototype is still pending even though the roadmap marks it done.
- The refund and rescheduling FAQs each give two different answers. S068 falls on 3 January, the last day of winter break.

## Assumptions

I treat `st003` as `ST003` in the logs and use each timestamp's offset (S007 is at
06:00 UTC). I assume the supplied schedule covers both the student and mentor's
bookings. A missing roadmap means `not_found`. For the disputed milestone and
winter break booking, I return `needs_clarification` so the coach can confirm them.

## Decisions I made from the data

- **Access.** The app authenticates the caller. I check the ID against the role and require
  both sides of a parent or coach link to agree. Unknown IDs and someone else's IDs both
  return `forbidden` so a caller can't use errors to find students. Even coaches get only
  the family summary here. S010 shows why passing raw notes to a model is risky.
- **Dates.** I use the clock in `meta.json`. S007 starts at 11:30 IST, 90 minutes away.
  S006 is already past despite its scheduled flag. I keep the recorded status, count S057
  once and show cancellations only when the filter is omitted.
- **Progress.** I read slash dates as day/month/year and normalize L010's lowercase ID
  in memory. ST015 has no roadmap. ST002 has one, but L057 contradicts a completed
  milestone, so the tool asks for clarification.
- **Policies.** FAQ search uses keywords and the newest copy of each question. Only coaches
  see internal answers. F017 replaced F002. I require 12 hours' notice for both times and
  count each successful move against the student's three moves in the request month.
  I check both calendars for overlaps. Paused students can still read their history
  and ask for help, but can't move bookings. S068 falls inside the winter
  break in F016, so I flag it for confirmation and allow moving it out.

## State and tests

Run one server process. It appends successful actions to `actions_log.jsonl` and replays
moves on restart. `POST /reset` clears the log and restores the original bookings.

Run `python -m unittest -v` for the [sample calls](data/sample_calls.json), access checks,
booking conflicts and failure cases. Tests use temporary logs and their own local port.
