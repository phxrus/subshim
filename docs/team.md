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

*Environment constraint:* in workspace `C:/Users/User/.orca/bots/coder`, process spawning can fail entirely for git, python, uv, ruff, mypy, pytest and gh — every command dies with a pipe-spawn denial ("Access to the path ... pipe ... is denied"). The lane cannot branch, commit, push or run tests until the command is re-run with `danger-full-access` escalation, which is a normal per-command mechanism, not a bypass. Permanent sandbox loosening was considered and rejected (it is a security configuration change with no established boundary). Consequence for planning: a task handed to that lane can return with nothing at all; on silence, first ask which worktree it is in and whether spawning works, not whether it is working.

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

## Communication flow
- Human -> Orchestrator: goals, milestone decisions, ADR proposals to  
    accept, escalations from Orchestrator.
- Orchestrator -> Developer: task spec.
- Orchestrator -> Assistant: research or fact-gathering spec.
- Orchestrator -> Reviewer: review request (PR link plus task spec).
- Developer -> Orchestrator: completion summary.
- Assistant -> Orchestrator: research or fact-gathering summary.
- Reviewer -> Orchestrator: verdict (approve or request changes).
- Orchestrator -> Human: milestone report, escalations, ADR drafts.

## No direct edges
- Developer does not message Reviewer.
- Developer does not message Assistant.
- Assistant does not message Developer or Reviewer.
- Reviewer does not message Developer or Assistant.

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