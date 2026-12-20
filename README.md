# Mushroom Tracker

A local web application for tracking mushroom cultivation — substrate recipes, spawn details, environmental conditions, flush yields, and sales — with a phone-friendly quick-entry page, Govee sensor auto-sync, smart light control, push/email alerts, an AI daily briefing, and a full culture-lineage chain from LC lot through grain spawn to fruiting block.

---

## Requirements

- Python 3.9 or later
- A modern web browser

---

## Installation

### 1. Clone the repository

```bash
git clone https://github.com/prhaugen/Mushroom-Tracker.git
cd Mushroom-Tracker
```

### 2. Install dependencies

```bash
pip install flask rich waitress anthropic apscheduler google-generativeai pyyaml pillow
```

| Package | Purpose |
|---|---|
| `flask` | Web application framework |
| `rich` | Terminal output for the CLI tool |
| `waitress` | Production WSGI server (multi-threaded, replaces Flask dev server) |
| `anthropic` | Claude API SDK for AI briefing, Q&A, and chamber recommendations |
| `apscheduler` | Runs scheduled jobs: daily briefing, Govee sensor poll, light schedules |
| `google-generativeai` | Gemini API SDK (alternative AI briefing model) |
| `pyyaml` | Reads change sets for `tools/apply_changeset.py` (and its tests) |
| `pillow` | Draws the 40 x 30 mm label images (Label buttons) |

> **Optional:** Install `reportlab` if you want to regenerate the PDF guides:
> ```bash
> pip install reportlab
> ```

### 3. Set environment variables

The app reads API keys and credentials from Windows user environment variables.

**How to set a variable on Windows:**
1. Open **Start → Search → "Edit environment variables for your account"**
2. Click **New**, enter the name and value, click OK
3. Restart the app after adding variables

| Variable | Required for | Where to get it |
|---|---|---|
| `ANTHROPIC_API_KEY` | AI briefing, Q&A assistant, chamber fit recommendation | [console.anthropic.com](https://console.anthropic.com) |
| `GEMINI_API_KEY` | Gemini-powered AI briefing (alternative to Claude) | [aistudio.google.com](https://aistudio.google.com) |
| `GOVEE_API_KEY` | Govee sensor auto-sync, light control | Govee Developer Platform |
| `GMAIL_APP_PASSWORD` | Email alerts | Google Account → Security → 2-Step Verification → App Passwords |
| `MUSHROOM_OPS_DIR` | Quick-entry photos and change-set backups | A private folder of your choice **outside the repo** (photos go to `inbox/photos/`, backups to `backups/`) |

| `MUSHROOM_LABEL_BASE_URL` | Optional: the address the label QR codes point to | The address your phone uses to open the app, e.g. `http://<PC's LAN address>:5000`. Unset: the address the page was opened with; `localhost` is swapped for the PC's LAN address |

All features work without these keys except their respective functions. If a key is missing, the app disables that feature gracefully rather than crashing. Without `MUSHROOM_OPS_DIR` (or if it points inside the app folder), quick-entry photos are switched off.

Don't put the live `mushroom_data.db` in a cloud-synced folder (OneDrive, Dropbox and the like): syncing an open SQLite file can corrupt it. Closed backup copies are fine there.

---

## Running the app

```bash
python mushroom_app.py
```

Then open **http://localhost:5000** in your browser. The app is served by **Waitress** — a multi-threaded WSGI server — so concurrent requests (multiple tabs, background briefings, sensor polls) are handled without queuing.

Keep the terminal window open while using the app. To stop it, press **Ctrl+C**.

On Windows, `launch.bat` starts the server minimized and opens the app in Chrome (edit the Python and Chrome paths in it to match your machine).

The server listens on your local network, so a phone on the same Wi-Fi can open the quick-entry page at `http://<computer's IP address>:5000/quick`. There is no login: keep it on a network you trust.

---

## First-time setup

On a fresh database the app redirects you to a one-time chamber setup page. Fill in your chamber name, location, type, and (optionally) temperature and humidity targets, which are used only when a species has none. After saving you land on the Dashboard.

If you start blocks yourself, also add an incubation chamber under **Chambers** (type **Incubation Chamber**, e.g. `INC-1`). A block's stage is where it is: new blocks from **Quick → New block** start *colonizing* in the incubation chamber with no fruiting chamber, and **Quick → Move to fruiting** moves them into a fruiting chamber as *colonized*. You can also click **+ New Batch** for the full form, which assigns a fruiting chamber straight away.

The database file (`mushroom_data.db`) is created automatically in the same folder on first run, at the current schema (version 5).

---

## Key features

| Feature | Where |
|---|---|
| Quick entry — phone-sized New block, Move to fruiting, Harvest, Block ended (with photo); double taps save once | **Quick** (nav bar) |
| Entry log — read-only list of quick-entry saves for a weekly review | Quick → Entry log (`/quick/log`) |
| Block codes and labels — fixed codes for your main species, unique automatic codes for the rest, auto-numbered labels (e.g. `KO-006`) | Quick → New block, + New Batch |
| Species-first targets — fruiting targets and a colonizing temperature per block, from the species, else the chamber | Batch Detail |
| Incubation and retired chambers — stage = location; retired chambers hidden from new work but kept in history | Chambers |
| Batch tracking — substrate, spawn, lifecycle, flush log, sales | Batches → Batch Detail |
| Culture lineage — LC lot → LC jar (with recipe) → grain jar → fruiting block | Supply → LC Lots / LC Jars / Grain Jars |
| Recipe calculator — agar and LC recipes scaled by volume, adjustable concentration | Supply → Recipes |
| Saved recipe presets — name and save custom recipes from the calculator | Supply → Saved Recipes |
| Slant / culture library — track agar slants by species, generation, and use history | Supply → Slants |
| Substrate batches — log and reuse prepared substrate batches across blocks | Supply → Substrate Batches |
| Vendor management — master vendor list linked to LC lots, expenses, and spawn | Supply → Vendors |
| Expense & labor logs — money out and time in, optionally linked to batches | Reports → Expenses / Labor |
| Sales tracking — log sales per batch with species, weight, and price | Sales (nav bar) |
| Checklists (SOPs) — step-by-step process checklists (substrate block prep, agar slants, more) | Supply → Checklists |
| Species reference library — 258 entries with grow parameters and out-grow.com guide links | Species (nav bar) |
| AI Q&A assistant — ask cultivation questions answered in context of your live data | Ask (nav bar) |
| Govee sensor auto-sync (H5179 / H5140) — polls every 10 min, one reading per sensor per poll | Environment → Govee Auto-Sync |
| Multi-shelf sensor charts — separate line per shelf on batch charts | Batch Detail → Environment tab |
| Smart light & plug control (H6159 strip, H5083 plugs), light brightness | Lights (nav bar) |
| Daily light schedules — on/off times via APScheduler | Lights → Light Schedules |
| Environment alerts — push (ntfy) + email after 3 consecutive out-of-range readings (~30 min); fruiting chambers only | Alerts (nav bar) |
| Harvest forecast — projects harvest dates from species timelines | Dashboard |
| AI daily briefing — Claude or Gemini analysis of all active batches | Briefing (nav bar) |
| Roadmap — milestone page. The roadmap is being redone: a fresh install gets the old default milestones once, and they are never re-seeded after you remove them | Roadmap (nav bar) |

---

## File overview

| File | Purpose |
|---|---|
| `mushroom_app.py` | Flask web application — run this to start the server |
| `mushroom_tracker.py` | Database schema, migrations, and CLI tool |
| `mushroom_agent.py` | AI briefing agent (Claude + Gemini) and APScheduler setup |
| `agent_config.py` | Species timelines, environment guardrails, flush targets |
| `quick_entry.py` | Quick-entry page (`/quick`) and entry log (`/quick/log`) |
| `species_picker.py` | Block codes, species picker and the one label-code rule |
| `species_targets.py` | Species-first target resolution and the shared species-name matcher |
| `roadmap_gates.py` | Evaluates roadmap milestone gates against live DB data |
| `populate_species_conditions.py` | One-time script: populates grow conditions for species_db via Claude |
| `add_grow_guide_urls.py` | One-time script: populates grow_guide_url for species_db from out-grow.com |
| `add_new_species_from_outgrow.py` | One-time script: adds species present on out-grow.com not yet in db |
| `seed_data.py` | Generates realistic test data for the sandbox database (wipes batch data first, see below) |
| `tools/apply_changeset.py` | Applies a reviewed YAML change set to the DB (backup first, one transaction) |
| `tools/changeset.example.yaml` | Example change set (made-up values) |
| `tests/` | Unit tests (`python -m unittest discover -s tests -t .`) |
| `launch.bat` | Windows launcher: starts the server and opens Chrome |
| `generate_guide.py` | Regenerates `mushroom_tracker_guide.pdf` |
| `generate_getting_started.py` | Regenerates `mushroom_tracker_getting_started.pdf` |
| `mushroom.ico` | App icon used by the Windows desktop shortcut |

---

## CLI usage

The CLI provides core functions without a browser:

```bash
python mushroom_tracker.py status           # Dashboard summary
python mushroom_tracker.py batch add        # Add a new batch
python mushroom_tracker.py batch list       # List all batches
python mushroom_tracker.py batch update <id>  # Update batch status
python mushroom_tracker.py flush log <id>   # Log a harvest
python mushroom_tracker.py env log          # Log an environment reading
python mushroom_tracker.py report           # BE% performance report
```

---

## Reviewed change sets

For corrections the web pages can't make, `tools/apply_changeset.py` applies a YAML change set:

```bash
python tools/apply_changeset.py my-change.yaml --dry-run   # validate and count rows, write nothing
python tools/apply_changeset.py my-change.yaml             # real run
python tools/apply_changeset.py my-change.yaml --db mushroom_data_sandbox.db --backup-dir <folder>
```

- Only `insert`, `update`, `delete`, `upsert` and `dedupe` ops (no raw SQL); tables and columns are checked against the DB and values are bound as parameters.
- `dedupe` (`table`, `key`, `expect_rows`, optional `where`) deletes rows that are exact copies of another row: every column except `key` equal, NULL matching NULL. The columns come from the table's schema at run time; the change set cannot pick a subset. The lowest `key` in each set of copies is kept, and `key` must be the table's single-column primary key.
- Refuses to run if the DB, the code and the change set disagree on the schema version.
- A real run backs the DB up first with SQLite's backup API (to `--backup-dir`, else `$MUSHROOM_OPS_DIR/backups/`; with neither it refuses), applies every op in one transaction, rolls back if any op's row count differs from its `expect_rows`, and appends a line to `changeset.log` in the backup folder.
- See `tools/changeset.example.yaml` for the format (`id`, `approval`, `author`, `created`, `description`, `ops`).

---

## Tests

```bash
python -m unittest discover -s tests -t .
```

The tests build their own temporary databases and never touch `mushroom_data.db`. They need `flask` and `pyyaml`.

---

## Sandbox mode

The app includes a sandbox database completely separate from your production data. Click the **PROD** pill in the top-right of the navbar to switch into sandbox mode. To seed it with six months of realistic test data:

```bash
python seed_data.py --sandbox
```

This builds the sandbox from nothing if the file is missing. **Warning:** `seed_data.py` deletes every batch, flush, environment reading and sale in the database it targets before adding test data (chambers are kept). Always pass `--sandbox`; without it, the script targets `mushroom_data.db` and wipes your real records.

---

## PDF guides

Two PDF guides are included (and ignored by `.gitignore` since they are generated files):

- `mushroom_tracker_guide.pdf` — full user guide (29 sections)
- `mushroom_tracker_getting_started.pdf` — step-by-step first session walkthrough

To regenerate them after making changes (needs `reportlab`):

```bash
python generate_guide.py
python generate_getting_started.py
```
