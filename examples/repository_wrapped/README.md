# Repository Wrapped

A year in review for a DSpace repository, as an Atmire-branded PDF, in the style of the
"Wrapped" summaries many apps send at the end of the year. It highlights what the repository
and the people behind it achieved: new items, reviews, collections that grew and, where usage
statistics are available, how far the work reached. It closes with a few concrete suggestions
for the next year.

It needs nothing but the DSpace REST API and a site administrator account: no Solr access,
no shell on the server, nothing installed on the repository. It only **reads**: it creates,
changes and deletes nothing.

- [What you get](#what-you-get)
- [Install](#install)
- [Run it](#run-it)
- [Modes](#modes)
- [Keeping the server healthy](#keeping-the-server-healthy)
- [Views and downloads: Atmire Content and Usage Analysis](#views-and-downloads-atmire-content-and-usage-analysis)
- [Options](#options)
- [Where the numbers come from](#where-the-numbers-come-from)
- [DSpace 7 and 9](#dspace-7-and-9)
- [Limits worth knowing](#limits-worth-knowing)

## What you get

For every report, in `wrapped-reports/` (`--out` to change):

- a **PDF**, Atmire-branded, A4;
- the same report as a **self-contained HTML** file (fonts and logo embedded);
- the raw numbers as **JSON**, so you can check any figure before you send a PDF to anyone.

All text in the report is chosen from the data: no "grew month by month" over a year whose
deposits all arrived in one month, no "busiest month" when months tie, no card for a zero.

## Install

The client is not on PyPI (the name there belongs to another project): it is installed from
source, as described in the main [README](../../README.md#installation). Repository Wrapped
needs one extra on top of that: Playwright, with its headless Chromium, which prints the PDF.

### If you already installed the client

Open a terminal in the project folder, activate the virtual environment you created then,
and add the extra:

**macOS / Linux**

```bash
source .venv/bin/activate
pip install -e ".[wrapped]"
python -m playwright install chromium
```

**Windows** (Command Prompt or PowerShell)

```bat
.venv\Scripts\activate
pip install -e ".[wrapped]"
python -m playwright install chromium
```

### From scratch

You need **Python 3.11 or newer**, **Git** (the client also uses it at runtime, to fetch the
DSpace REST API docs) and **pip 21.3 or newer** (upgraded below). Then:

**macOS / Linux**

```bash
git clone https://github.com/atmire/dspace-python-client.git
cd dspace-python-client
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install --upgrade pip
pip install -e ".[wrapped]"
python -m playwright install chromium
```

**Windows** (Command Prompt or PowerShell)

```bat
git clone https://github.com/atmire/dspace-python-client.git
cd dspace-python-client
py -m venv .venv
.venv\Scripts\activate
py -m pip install --upgrade pip
pip install -e ".[wrapped]"
python -m playwright install chromium
```

If you received the project as a zip file instead, unzip it and start from the `cd` line
inside the unpacked folder. `playwright install chromium` downloads the browser once (about
150 MB); without it you can still run the script with `--no-pdf` and print the HTML file
from any browser.

Every later session: open a terminal in the project folder and activate the environment
again (`source .venv/bin/activate`, or `.venv\Scripts\activate` on Windows) before running
the script.

### You also need

- **A site administrator account** on the repository. Only an administrator can list other
  people's drafts and workflow tasks and read the items' provenance; the script checks this
  right after logging in and stops if the account is not one.
- **A test or staging copy first.** As with every script in this repository: run it there,
  look at the PDF and the JSON, then run it on production (see
  [Keeping the server healthy](#keeping-the-server-healthy)).

> **Personal data.** Reports name people and show their activity: the hall of fame lists
> names and email addresses, user reports show one person's work. Share a user's report with
> that user; the repository report is meant for the repository team. The saved progress in
> `wrapped-reports/.cache/` also holds titles and email addresses. Each run offers to delete
> what is older than 24 hours; delete the folder yourself when you are done.

## Run it

Run it from the project folder, with the virtual environment active. Interactively, with no
options, the script asks for everything it needs:

```bash
python examples/repository_wrapped/main.py
```

It asks for the repository URL, the administrator's email, the year, what to wrap (the
whole repository, one account, or a file of accounts), the email or the file, how many
people to list in the hall of fame, and the password (never shown, never stored). After
logging in it may ask two more things:

- **"This repository has N Person profiles. Include them in the counts and lists?"**:
  only when the repository uses entities. Enter means no: they are left out (see
  [Person profiles](#person-profiles)).
- **Read all of the year's items?**: only when the year has more than 1,000 new items. It
  shows an estimate of the time it will take, from how fast the server answered the first
  page, and offers: read them all, read only the newest N, or stop with what was read.
  User reports ask the same before reading more than 1,000 items one person deposited in
  the year.

Everything can also be given on the command line, for scripted runs:

```bash
# The whole repository, 2026, hall of fame of 15
python examples/repository_wrapped/main.py --url https://repo.example.org \
    --user admin@example.org --year 2026 --mode repository --top 15

# One account
python examples/repository_wrapped/main.py --url https://repo.example.org \
    --user admin@example.org --mode user --email jane.doe@example.org

# Every account in a file, unattended
python examples/repository_wrapped/main.py --url https://repo.example.org \
    --user admin@example.org --mode users-file --emails-file depositors.txt --yes
```

The examples are split over several lines with `\` for macOS and Linux shells. On Windows,
put the command on one line, or end the lines with `^` (Command Prompt) or `` ` ``
(PowerShell) instead.

The password is always asked for. The year defaults to the current year from July onwards,
and to last year before that, so a January run wraps the year that just ended.

While it runs, the script prints each step ("Counting the repository's items…",
"Collecting the top users…"), progress through the year's items, and every change in pacing.
It ends with a line such as `120 requests in 380s, 300s of it spent pacing; 0 load signals
(429/503) from the server`. **Ctrl+C is safe at any moment**: nothing is half-written on the
server, and the year's items read so far are kept for the next run.

## Modes

### Repository (`--mode repository`)

One report for the whole repository: `2026-wrapped-<host>.pdf`.

- **The year in numbers**: new items, items live today and the growth that means, active
  depositors, submissions approved and by how many reviewers, collections that grew, the
  share of new items with files, and a "personality" for the repository.
- **Growth**: new items per month, the busiest collections, hot topics and the most prolific
  authors of the year.
- **Readers and reach** (with Atmire's usage module, see
  [below](#views-and-downloads-atmire-content-and-usage-analysis)): views and downloads,
  the most viewed item and the runners-up (ranks 2 to 4), the most downloaded file, where
  visitors came from. A sudden, lasting drop in usage gets a note: after a major DSpace
  upgrade, better bot filtering is often part of the cause.
- **Hall of fame**: the top N people (`--top`, 10 by default) who deposited and approved the
  most, with their drafts and open workflow tasks.
- **Make next year even better**: new items without files, embargoes to plan, workspace
  drafts untouched for more than six months, the review queue.

### One account (`--mode user`)

One report for one person: `2026-wrapped-<email>.pdf`.

- Items they deposited in the year (and how they rank among depositors), submissions they
  approved, their deposits per month, the collections they went into, their topics, the
  oldest work they deposited, and a personality.
- **Your readers**, with the usage module: views and downloads, in the year, of the items
  they deposited that year. Earlier deposits are not included, so the number of requests
  stays reasonable for someone with many years of submissions. Without deposits in the
  year, this page is left out.
- **Make next year even better**:
  - up to 10 of their items with **no files, or files under embargo**, asking: "any
    opportunity to make the content of these items more openly available?";
  - drafts still in their workspace;
  - workflow tasks waiting for them (pooled or claimed);
  - their submissions currently with the reviewers.

A single user report does not read the whole year when the year has more than 3,000 new
items: it then leaves out the approvals and the depositor ranking (which need that read) and
says so. `--full-scan` reads the year anyway.

### Every account in a file (`--mode users-file`)

The same report for each address in a text file, one per line; blank lines and lines
starting with `#` are ignored, duplicates are dropped:

```text
# depositors to wrap
jane.doe@example.org
john.smith@example.org
```

One PDF per account, plus `2026-wrapped-summary.csv` with one line per address (unknown
addresses are listed there and skipped). The year's items are read once and shared by every
report. Start with a short file: each person adds roughly 10 to 20 requests.

### Person profiles

Repositories that use DSpace entities hold Person profiles next to publications, datasets
and other works. Their growth and visits are much less interesting than the works, so by
default they are **left out**: of new and live items, growth, collections, topics and
authors, depositors, the "next year" suggestions, and the most viewed and most downloaded
lists. Every other entity type (Publication, Dataset, Project, ...) is counted. The script
asks when the repository has profiles; `--persons include` or `--persons exclude` answers
in advance. The report's "About these numbers" says how many profiles were left out, or
that they are included; the JSON file records the choice (`person_profiles`).

The usage module cannot filter its totals by entity type, so **total views, views per month
and visitor countries still include visits to profile pages**; the report says so too.

## Keeping the server healthy

The script is read-only, but every request still costs the server some work, and a few are
heavy (a page of 100 full item records, a year of usage statistics). So every request it
sends, including the logins and token renewals the library sends on its own, goes through
one shared throttle (`polite.py`), and the limits below cannot be switched off.

**Hard limits**

- **One request at a time.** Nothing runs in parallel: the script never takes more than one
  of the server's workers, less than a single visitor's browser does.
- **At least 2 seconds between two requests**, always. `--min-delay` and `--initial-delay`
  can make it slower, never faster; a lower value, or the library's
  `DSPACE_THROTTLE_MIN_DELAY` environment variable, is ignored.
- **At most 20 requests in any 60 seconds**, whatever else the pacing does.
- **Three "too busy" answers in a row stop the run.** A 429, 503, or a 502/504 from a gateway
  that gave up waiting for DSpace counts as "too busy". After the third in a row the script
  stops, says so, and leaves the server alone, instead of trying again. A normal answer in
  between resets the count.

**Adapting to the server**

- **It slows down when the server does.** The pause between requests grows when answers get
  slow (the slowest 5% taking more than 2.5 s), up to `--max-delay` (15 s), and shrinks back
  carefully, never below 2 s, when answers are fast again.
- **It backs off when asked to.** A 429 or 503 doubles the pause at once; a `Retry-After`
  header is honoured (up to 120 s).
- **Heavy pages get smaller.** When one page of items does not come back within
  `--request-timeout` (120 s), the script asks for fewer items at a time (100, 50, 25, 5).
- **Dropped connections** are tried again after 2, 10, 30 and 60 s, then the run stops.
- **Idle connections are not reused** after 2 s, since many servers close them after about
  5 s and reusing one just as it closes makes a request fail.

**Doing less work**

- **The year is read once.** The year's new items are read once per run, 100 per request,
  and shared by every report in it (a users file reads them once for everyone).
- **No deep paging.** The year is read in date ranges of at most 1,000 items, split with
  cheap count queries: on some servers each page further into one long search result gets
  slower than the one before.
- **Nothing is asked twice within 24 hours.** Every answer the server gives is saved in
  `wrapped-reports/.cache/` for 24 hours: the year's items, and also every count, topic list,
  account lookup, file detail, draft and task list and usage table. A rerun (after Ctrl+C, a
  failure, to try another setting, or another user from the same server) asks the server only
  for what it does not know yet, and says how many answers it reused. The year's items are
  reused even with other settings; it says when saved progress does not fit. `--fresh`
  ignores everything saved and asks again (and saves the new answers). Only logins, the
  administrator check and the version check are never saved. For up to 24 hours a rerun
  therefore shows drafts and review tasks as they were at the first run.
- **Old saved data is cleaned up.** At the start of a run, the script checks
  `wrapped-reports/.cache/` (a hidden folder) for saved data older than 24 hours, which no
  run uses any more. If there is any, it says how much and asks to delete it (`--yes`
  deletes without asking). Files with only old data are deleted; files that also hold
  recent answers keep those and lose only the old ones.
- **It asks before a long read.** Above 1,000 items (`--confirm-above`), whether the
  year's or one person's, it shows an estimate and asks first. Without a terminal, it stops
  instead of starting a long read, unless `--yes` is given.
- **User reports reuse the year.** When the year's items were read (by this run, or by a
  repository report in the last 24 hours), a person's deposits are taken from them with no
  requests, after one count to check the numbers match.
- **Counts, not lists.** Totals come from search counts and facets, not from reading items;
  a person's usage is asked for 50 items per request.

**Staying logged in**

DSpace logins expire after about 30 minutes. Before every request the script renews a login
older than 25 minutes, and a "not logged in" answer gets one new login and one retry, so a
long run does not end half-way with HTTP 401.

**On production**

- Run it outside office hours in the repository's time zone, and not while a backup, a
  reindex or a big harvest runs.
- For a slower pace still: `--initial-delay 5 --min-delay 3 --max-delay 30`.
- Watch the first minutes. Repeated "Adaptive throttle: slowing down" lines mean the server
  is working hard: answer `3` at the "read all?" question, or press Ctrl+C, and try another
  time.
- For a users file, start with a few people.

## Views and downloads: Atmire Content and Usage Analysis

Standard DSpace has no REST endpoint that gives usage for one year: `/api/statistics/usagereports`
only returns all-time totals, one object at a time. So usage is added **only when the repository
has the Atmire Usage Analysis bundle enabled** (Content and Usage Analysis, CUA), which has
year-scoped REST tables (`/api/statistics/usagestatisticstables`). This is detected
automatically with three requests.

To determine whether the bundle is enabled, the check also asks, without logging in, which
standalone reports the repository shows its visitors
(`/api/statistics/statlets/search/object?position=standAloneSite` for the Site). With the bundle
there are several; without it there are none. If that cannot be determined, the console says so
and the report tries the figures anyway.

| Module check | What the report shows |
|---|---|
| The bundle is enabled | A "Readers and reach" page: views and downloads per month, the most viewed item and the runners-up, the most downloaded file, where visitors came from, marked "Powered by the Atmire Usage Analysis bundle". |
| Not installed (404) | A page explaining that the report could have been much richer with the module. |
| The bundle is not enabled | The same page, saying the bundle is not enabled. No usage figures are requested. |
| No permission (401/403) or an error | The same page, saying the figures did not come through and why. |

Known robots and internal traffic are left out of the figures. Some automated traffic can
still remain: today's automated traffic can closely resemble human visitors, so the report
presents the counts as an indication of interest rather than an exact number of human
readers.

Notes:

- The account running the report must be allowed to use the CUA statistics (site admin, or
  the group in `atmire-cua.statistics.permissions.group`).
- A repository report sends about ten usage requests, most of them year-long queries on
  the statistics index, which can take a few seconds each on a large one.
- For a person, only the items they deposited in the year are passed to CUA, 50 ids per
  request (about 4 requests per 100 items). `--usage-item-cap` sets a limit (newest
  first); the report then says how many items the figures cover.
- Checked against CUA 5.1.5 for DSpace 7.6 and 9.0, which have the same API.

## Options

| Option | Default | Meaning |
|---|---|---|
| `--url`, `--user` | asked | the repository's base URL (without `/server`) and the administrator's email |
| `--year` | asked | the year to wrap |
| `--mode` | asked | `repository`, `user` or `users-file` |
| `--email` / `--emails-file` | asked | user mode: the account / users-file mode: the file |
| `--top` | 10 | repository mode: how many people in the hall of fame |
| `--persons` | asked, else `exclude` | `exclude` or `include` Person profiles |
| `--yes` | off | do not ask before a long read (unattended runs) |
| `--confirm-above` | 1000 | above this many items (the year's, or one person's), estimate the time and ask before reading them all |
| `--full-scan` | off | user reports: always read the whole year, for approval counts and the depositor ranking |
| `--scan-limit` | 20000 | read at most this many of the year's new items |
| `--fresh` | off | ignore everything saved and ask the server again |
| `--hint-limit` | 10 | max items listed per "next year" suggestion |
| `--access-scan` | 500 | DSpace 7 only: how many items with files are checked one by one for embargoes (DSpace 8 and later count them with one search) |
| `--usage-item-cap` | all | user reports with CUA: look up usage for at most this many of the items the person deposited in the year |
| `--request-timeout` | 120 s | how long to wait for one answer; pages shrink after a timeout |
| `--min-delay` / `--initial-delay` / `--max-delay` | 2 / 2 / 15 s | pacing; never below 2 s |
| `--out` | `wrapped-reports` | where reports (and saved progress) go |
| `--ui-url` | from the server | base URL for links in the report |
| `--no-pdf` | off | HTML and JSON only |
| `--skip-version-check` | off | for servers newer than the declared versions |

## Where the numbers come from

| Figure | Source |
|---|---|
| New items, items live, per month, without files | Discovery search (`/discover/search/objects`), whose `query` accepts Solr syntax: `dc.date.accessioned_dt:[2026-01-01T00:00:00Z TO 2027-01-01T00:00:00Z}`, `has_content_in_original_bundle:false`. "Live" is what the default discovery configuration returns: archived, not withdrawn, discoverable. |
| Person profiles | The discovery field `entityType_keyword` (`NOT entityType_keyword:Person`). |
| A person's deposits | The same, with `submitter_authority:<uuid>`. |
| Who deposited and who approved (rankings, hall of fame, approvals) | Each new item's `dc.description.provenance` (visible to administrators): "Submitted by Name (email) on ..." and "Approved for entry into archive by Name (email) on ...". |
| Collections | Embedded in the search results: `embed=owningCollection`. |
| Embargoes | DSpace 8 and later: the `access_status_keyword` discovery field, one count. DSpace 7: `embed=accessStatus` on up to `--access-scan` items with files. |
| Hot topics, most prolific authors, a person's topics | Discovery facets (`/discover/facets/subject`, `/discover/facets/author`) on the year's items. |
| Oldest work deposited | The earliest `dc.date.issued` among the year's items, shown only when it is at least 25 years old. |
| Drafts, stale drafts, review queue (repository) | The `supervision` and `workflowAdmin` discovery configurations (stale: not changed for 6 months). |
| Drafts, workflow tasks, submissions in review (user) | `workspaceitems/search/findBySubmitter`, `pooltasks` and `claimedtasks/search/findByUser`, `workflowitems/search/findBySubmitter`. |
| Views, downloads, countries | Atmire CUA's `usagestatisticstables/search/{dso,date,visitors}`, filtered to the year, without bots and internal traffic. |

"Approvals" are review steps someone accepted in the year, as the workflow records them in
provenance. Rejections and edits made in the workspace leave no such trace, so they are not
counted.

## DSpace 7 and 9

Written for and checked against the DSpace **7.6.7** and **9.4** sources (`TARGET_VERSIONS =
["7.6", "8.0", "9.0"]`). Both pass the discovery `query` to Solr unescaped, both have the
`supervision` and `workflowAdmin` configurations, the `subject` and `author` facets, the
`entityType_keyword` field, the `accessStatus` link and the same provenance wording.
Tested end to end against a local DSpace 11 (`--skip-version-check`) and a DSpace 9.0 test
server with the CUA module (about 230,000 items, 64,000 Person profiles). Run it against a
DSpace 7 test copy before you trust its numbers there.

## Limits worth knowing

- Deposits are counted by **accession date**. Items imported in bulk (SAF, migrations) count
  in the year they were imported, under whichever account did the import.
- Rankings and approvals need provenance. Items without it (some imports) or repositories
  with `metadata.privacy.dc.description.provenance = true` have no submitter details; the
  report then leaves the hall of fame out and says why.
- The hall of fame picks people by provenance, but its "Deposited" column counts the items'
  submitter; for batch accounts the two can differ.
- A person's report counts their deposits with `submitter_authority`, which also works without
  provenance; only their rank among depositors needs it.
- Facets show what the repository's discovery configuration offers. A customised
  configuration without `subject` or `author` facets simply leaves those lists out.
- The search index can list a few entries the server then does not return (stale or
  unreadable ones), so the items read can be a handful fewer than the count.
- For more than `--scan-limit` new items in a year, or when you choose to read only the
  newest ones, rankings and approvals are based on the most recent items, and the report
  says so.

## Files

| File | What |
|---|---|
| `main.py` | CLI and prompts, login, modes, output files |
| `collect.py` | REST data collection (discovery, provenance, workspace and workflow), the year read and saved progress |
| `answers.py` | the 24-hour store of every other answer, so reruns ask the server nothing twice |
| `cua.py` | year-scoped usage from Atmire CUA |
| `polite.py` | the shared throttle and its hard limits |
| `insights.py` | personalities, fun facts, next-year suggestions (pure functions) |
| `render.py` | HTML/CSS template, SVG charts, PDF printing |
| `model.py` | the data written to the JSON dump |
| `assets/` | Fira Sans (SIL OFL 1.1) and the Atmire logo |
