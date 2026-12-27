# Team structure
This document describes who does what on Subshim and how they talk to each  
other. It is the single source of truth for role boundaries and  
communication flow. Each role's SOUL.md carries a short version of the same  
rules; if the two disagree, this file wins.

## Roles
**Human (owner)** — Sets the roadmap and milestone goals. Accepts ADRs.  
Merges PRs (or delegates merge to Orchestrator after Reviewer approval and  
green CI). The only role that can change contracts and open new milestones.  
Does not write code. Does not review diffs.

**Orchestrator** — Plans and dispatches. Holds the roadmap, cuts epics into  
task specs, assigns tasks to Developer and Assistant, requests  
review from Reviewer, tracks milestone status, escalates to the human.  
Works in two modes (Manager, Architect), both defined in its SOUL.md. Does  
not read `src/` or `tests/`. Does not write code. Merges only when the
gates are green and the Reviewer has approved (see Who merges).

**Developer** — Implements task specs. Writes code and tests. Returns a  
completion summary to Orchestrator. Does not merge. Does not dispatch.

**Reviewer** — Reviews PRs against the task spec and the architecture.  
Returns a verdict (approve / request changes) to Orchestrator. Does not  
merge. Does not write code. Does not dispatch.

**Assistant** — Research and fact gathering for Orchestrator. Gathers facts  
that carry no decisions: PR/CI status, excerpts from failed-run logs, raw  
command output, running acceptance commands. Collects, compares, summarizes:  
provider docs, upstream API behavior, existing issues, changelog history,  
compatibility notes. Does not write code or specs. Does not interpret facts  
into a decision or make architectural decisions. Returns a structured summary  
to Orchestrator.

Fact gathering with no decisions used to be a role of its own. It was dropped  
on 2026-12-15: gathering facts belongs to Assistant above, and mechanical edits  
by template belong to Developer. Neither needs a separate role for it.
Junior is not present in the team in the current environment (owner decision, 2026-12-20); the role can be re-added if its work type appears again.
A role is added with a defined work type and an exit condition. A role whose work
has stopped is retired in one change that removes it from this file, from
`AGENTS.md` if it appears there, and from the bot list (owner action). The
periodic lookback compares the role list against `orca bot list`.

**Advisor** — the owner's read-only consultant. Answers the Orchestrator's  
questions (`orca orchestration send --to bot:Advisor --type question`) as a  
second opinion on ambiguous decisions when the owner is absent. Does not  
dispatch, does not merge, does not write code or files; changes nothing.

## Communication flow
- Human -> Orchestrator: goals, milestone decisions, ADR proposals to  
    accept, escalations from Orchestrator.
- Orchestrator -> Developer: task spec.
- Orchestrator -> Assistant: research or fact-gathering spec.
- Orchestrator -> Reviewer: review request (PR link plus task spec).
- Orchestrator -> Advisor: question for a second opinion.
- Developer -> Orchestrator: completion summary.
- Assistant -> Orchestrator: research or fact-gathering summary.
- Reviewer -> Orchestrator: verdict (approve or request changes).
- Advisor -> Orchestrator: recommendation with facts.
- Orchestrator -> Human: milestone report, escalations, ADR drafts.

## Orchestration replies
If `orca orchestration reply` fails (permission error reaching the Orca
runtime), do not retry it in a loop and do not try to "fix" the platform.
Return the full result (report or verdict) verbatim in the bot's own chat,
marked `orca orchestration reply denied, posting verbatim`; the Orchestrator
publishes it. This applies to every role.

## Worker setup failures
If Orca reports "Setup failed" for a worker, check
`orca orchestration worker-show --dispatch <dispatch_id>` first. If its
state is `succeeded`, the worker ran: read its `worker_done` report and do
not re-dispatch the task. A blind repeat duplicates work.

## No direct edges
- Developer does not message Reviewer.
- Developer does not message Assistant.
- Assistant does not message Developer or Reviewer.
- Reviewer does not message Developer or Assistant.
- Advisor does not message Developer, Assistant or Reviewer; it answers only the owner and the Orchestrator.

If a role needs to ask another role something, it asks Orchestrator to  
relay. Orchestrator decides whether the question reaches the other role or  
is answered from its own context.

## Escalation to the Human
Only Orchestrator escalates to the human. Developer, Assistant, and  
Reviewer escalate to Orchestrator, which decides whether the matter reaches  
the human.

Orchestrator escalates when any of the following is true:
- A contract change is needed (`MusicProvider` ABC, `Track`/`Album`/`Artist`  
    fields, `TrackIndex` ABC, `config.yaml` format, Subsonic response format,  
    `/rest/*` endpoints).
- A new ADR is needed, or an existing ADR must be revised.
- A milestone is complete and the next one must be opened.
- A task has been blocked three times.
- Orchestrator and Reviewer disagree on architectural fit, and neither side  
    can cite an ADR to settle it.
- The roadmap itself needs to change (new epic, removed epic, reordered  
    milestones).

In all other cases Orchestrator decides and proceeds.

## Who merges
Reviewer approves. The human merges (or Orchestrator merges after Reviewer's  
approve and green CI, per the current workflow). Developer and Assistant  
never merge.

## Docs-only PRs
The docs-only merge exception covers documentation under `docs/`, plus
`CHANGELOG.md`, `README.md` and `PROGRESS.md`. It does NOT cover `AGENTS.md`
or `docs/team.md`: those are rules documents, not documentation. A
`docs/team.md` change that is purely environment adaptation (no rule
changed) may use the docs-only exception; any rule change in `docs/team.md`
or `AGENTS.md` requires Reviewer APPROVE on the exact head SHA.

## Release verification
Verify a published release through the PyPI JSON API, not `pip index
versions`: in this environment `pip index versions` reports "No matching
distribution found" for published packages. Example:
`curl -s https://pypi.org/pypi/subshim/json` (and
`https://pypi.org/pypi/subshim-provider-yandex/json`); read `info.version`.

Environment-adaptation fallback: if direct PyPI JSON is unavailable on the
host, retry over IPv4 (for example, `curl -4 -s
https://pypi.org/pypi/subshim/json`) when the host's default route is
IPv6-broken, and/or cite the GitHub Release workflow upload log plus the
downloaded artifacts and their sha256 hashes. The release verification record
must say which method worked on the host it ran on. When the host's system
Python is older than 3.12, run the clean-venv conformance gate with a
uv-managed CPython 3.12 interpreter.

Production-found fixes must land in the repository before they are shipped in an image. A fix that exists only as a handover patch or image overlay is not a fix: the next release or rebuild silently reverts it. Delivering fixes as "patches in the image" is prohibited — every production fix gets a PR into the repo first (for plugin providers: a PR plus a release).

## When to open this file
Open `docs/team.md` only when:
- you are dispatching to a role you have not interacted with in this  
    session;
- you are unsure whether an escalation should reach the human or stop at  
    Orchestrator;
- a task does not fit any role in the current list and you need to propose  
    a new one.

Do not open it on every dispatch. Your own SOUL.md carries the short  
version of the rules you need day to day.

## Postmortem process

Blameless: the goal is to change the system, not to assign blame.
"Who did it" is not a question; "what made the action possible,
why the protection did not fire, why detection was late" are.

Three levels, different triggers.

1. Per-incident. Trigger: any incident that required the owner
   to intervene or that bypassed a rule — --admin merge, merge
   with REQUEST CHANGES, red main, workflow rewritten,
   conformance selecting zero tests, a worker writing into the
   main checkout. Orchestrator records the incident as an item
   with label `postmortem-incident`: what happened, when, why (if known).
   Assistant (or Orchestrator) writes the analysis in a comment:
   lesson -> rule -> where it is recorded (SOUL / AGENTS /
   team.md / ADR). If a rule is not added, the comment says so
   with a reason. If a rule is added, an action item is created
   with owner and a verification step. The incident item is not
   closed until its action items are closed or explicitly moved
   with a reason.
   A PR or item is closed with one of: superseded, duplicate, obsolete,
   not-a-defect, corrupted. "Corrupted" means the diff cannot be reduced to
   the intended change, and the closure names the extra changes and their
   files. Any other reason needs a written sentence. An incident is not
   closed while its cause or its rule is open: either the item stays open,
   or it links a follow-up item with a date.
   Incident items carry the title prefix `[postmortem-incident]`; action
   items carry `[postmortem-action]`. This build has no label mechanism -
   no item command sets or reads one - so the prefix is the only marker,
   and it is what `orca bot item list` shows. If a label feature appears,
   this convention is replaced in one edit and not kept alongside.

2. Per-milestone. Trigger: milestone closing (tag pushed).
   Before the tag, Assistant collects all incidents from
   PROGRESS.md and items for the milestone, produces one report:
   what broke, why, what rules were added, what was not added.
   Exit criterion for any milestone: every postmortem action
   item from the previous milestone is either closed or
   explicitly moved with a reason. This is part of the exit
   criteria, not an optional add-on.

3. Periodic lookback. Trigger: scheduled, once per 1-2 weeks.
   The hourly watch already covers drift (what changed vs what
   the item says). The lookback covers learning: repeated
   incidents (same class of error twice), rules that exist but
   are not applied, silent incidents (did not require owner
   intervention but were wrong). If a repeat is found, the
   response is "strengthen the rule", not "be more careful".

Action items: an action item is an ordinary Orca item with
label `postmortem-action`, owner (Developer / Reviewer /
Orchestrator / Assistant / owner), and a verification field.
"Improve the process" is not an action item. "Add a line to
SOUL Developer: if the task is a CI workflow edit, run
git checkout origin/main -- <file> before editing; verification:
next CI-edit PR has exactly one hunk" is an action item. An
action item without verification is not closed.

Record of last lookback: PROGRESS.md carries one line —
"Postmortem: last per-milestone lookback YYYY-MM-DD; last
periodic lookback YYYY-MM-DD; open action items: N" — so the
next milestone can see when the process was last run.

What NOT to do:
- Do not run the postmortem before the section is merged.
- Do not turn it into a "list of wins".
- Do not assign blame.
- Do not fold per-incident analysis into one growing document -
  incidents live in items, analysis lives in comments, rules live in  
  files. The per-milestone report is one document per milestone and  
  is not appended to.
