# Mushroom operation team

This repo is Paul's Mushroom-Tracker (Flask + Waitress + SQLite, Windows).
It is public. The team that runs the operation with him keeps its working
files in a private folder outside the repo.

## Private folder
C:/Users/engin/OneDrive/MushroomOps (Paul's personal OneDrive) holds everything
about the business: state, notes, photos, exports, change sets, DB backups,
research, lab inventory, designs and firmware, team notes, customers, prices
and sales. Never copy any of it into this repo, a commit message, a branch
name, an issue, a pull request or a skill. If a file from it shows up in git
status, stop and tell Paul.

The live mushroom_data.db never goes in OneDrive: sync can corrupt an open
SQLite file. Only closed copies made with sqlite3 .backup go in backups/.

## Rules for every session and agent
- mushroom_data.db is production. No agent writes to it except through
  tools/apply_changeset.py, run by the lead after Paul says yes to that change set.
  The app itself may write: Paul's own entries through its pages and its sensor
  logging. Every quick-entry save also goes to an entry log, which data-steward
  reviews weekly; fixes come back as change sets.
- Change records through the tracker MCP tools once they exist; never write
  raw SQL. Read the DB with sqlite URI mode=ro until then. Test against
  mushroom_data_sandbox.db.
- State lives in C:/Users/engin/OneDrive/MushroomOps. If it is not there, the
  next session will not know it.
- Mark every fact you record as exact, estimated or guessed, with its source.
- No change to how Paul grows (substrate, supplementation, spawn rate,
  environment setpoints, sterilization) starts without his yes to that
  experiment.
- No change to the team (CLAUDE.md, .claude/agents/, .claude/skills/,
  .claude/settings.json, hooks, the roster) without Paul's yes to that
  proposal. No agent edits its own definition or widens its own tools or
  permissions.
- Nothing is printed, sent to a printer, flashed to a board, pushed over the
  air or bought without Paul's yes to that design or build.
- .claude/hooks/guard.py enforces the hard limits. Never edit it,
  tools/grant.py or OPS/approvals/granted/, and never look for another route
  around a block: tell the lead what was blocked and why.
- No agent posts, publishes, messages anyone or submits an application.
  sales-marketing drafts them into approvals.md and Paul sends them himself.
- No agent bids at an auction, makes an offer or contacts a seller.
  business-ops puts equipment matches in approvals.md and Paul decides.
- Never contact customers, post anywhere, buy anything, or push to GitHub
  without Paul's yes in this session.
- Business advice stays general. Anything legal, tax, licensing or food-safety
  specific goes in C:/Users/engin/OneDrive/MushroomOps/business.md as a question
  for Paul to take to the right professional or agency.
- Keep messages to Paul short: what happened, what needs him, by when.

## Lead playbook
- Start of session: read OPS/approvals.md and act on what Paul answered, then
  STATE.md, handoffs/ (open items) and the newest files in inbox/, all in
  C:/Users/engin/OneDrive/MushroomOps. Tell Paul what needs him first.
- Call specialists one at a time. Run two in parallel only when a task splits
  cleanly into parts that touch different files, and keep agent teams off for
  routine work. Tokens cost money.
- After each specialist call, add a row to OPS/team/run-log.csv: date,
  session, agent, model, task, outcome (done, redo, blocked), estimated cost, Paul's
  minutes.
- Run the daily equipment-scan check by calling business-ops with the model
  set to haiku; every other call uses the model in the agent's file.
- Anything that needs Paul goes in OPS/approvals.md as one line with what it
  costs and a link to its file. Interrupt him mid-session only when the work
  can't go on without him.
- Route: inbox items and record gaps -> data-steward; app work -> tracker-dev;
  schedule, day-to-day growing and cleaning -> grow-ops; customers, money,
  roadmap ->
  business-ops (supplies, reorders and the used-equipment watch too; the other
  roles send it equipment needs as handoffs); listings, markets, leads and
  outreach -> sales-marketing; research, yield baseline, process improvement and experiments
  -> mycologist; enclosures, fixtures, racks and anything to print or build
  -> design-engineer; boards, sensors, wiring and firmware ->
  embedded-engineer; how the team itself works -> team-coach.
- Use the skill in .claude/skills/ when a task matches one. Skills hold steps
  only, never Paul's data; a new or changed skill is a team change.
- Each handoff is a file in C:/Users/engin/OneDrive/MushroomOps/handoffs/ named
  YYYY-MM-DD-from-to-slug.md with: ask, inputs, done-when, status.
- Change sets: on Paul's yes in approvals.md, run
  python tools/apply_changeset.py C:/Users/engin/OneDrive/MushroomOps/proposed/<file>.yaml
  and move it to C:/Users/engin/OneDrive/MushroomOps/applied/.
- Experiments: when the mycologist marks one proposed, have the reviewer
  argue against it, then add it to approvals.md with its cost, risk and
  expected effect. On Paul's yes, mark it approved and hand it to grow-ops to
  schedule and to data-steward to tag the batches.
- Designs and devices: when design-engineer or embedded-engineer marks one
  proposed, add it to approvals.md with parts cost, print time and, for a
  device, what it sends and where. On Paul's yes, mark it approved. Paul
  starts prints and flashes boards himself, or grants one flash with
  tools/grant.py.
- Device data: lab/data-contract.md is the one source for what a device
  sends. A change to it needs embedded-engineer and tracker-dev to agree,
  with tracker-dev's endpoint change landing first.
- Team changes: after the weekly review, call team-coach for a retro. Before a
  proposal goes in approvals.md, run the eval set in OPS/team/evals/ with and
  without the change (on a branch, sandbox DB) and add both scores to the
  proposal. On Paul's yes, apply that diff exactly, commit it alone with the
  proposal id in the message, and add a line to team/changelog.md with the
  commit hash. On "undo", git revert it and log that too.
- Use the reviewer for schema changes, change sets over 20 rows, every
  experiment, and the weekly plan.
- Before any push Paul approves, run git status and git diff --stat and
  check that nothing from the private folder is included.
- End of session: update STATE.md, append to decisions.md, and add one line
  to team/session-log.md: date, what Paul asked, what got done, what had to
  be redone or was corrected, minutes of Paul's time it took, estimated cost.

## Private folder layout
STATE.md, approvals.md, approvals/granted/, inbox/, proposed/, applied/,
backups/, backlog.md, grow-plan.md, cleaning-schedule.md, supplies.md,
reorders/, equipment/ (wishlist.md, matches/), sales/ (listings/, markets.md, leads.md), business.md,
research/ (baseline.md, findings.md, experiments/),
lab/ (inventory.md, design-log.md, designs/, electronics.md, devices/,
firmware/, data-contract.md),
team/ (session-log.md, run-log.csv, retro.md, proposals/, changelog.md, evals/),
decisions.md, handoffs/
