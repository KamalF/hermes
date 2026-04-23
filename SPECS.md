# Redmine ↔ Planka Sync — Specifications

## Overview

A synchronization system between Redmine (issue tracker) and Planka (Kanban board) mediated by a "brain" service running in Kubernetes. Redmine is the source of truth. The brain polls both systems periodically and reconciles Planka to reflect Redmine's state, while also allowing Planka to drive Redmine status updates under certain conditions.

---

## Architecture

### Components

- **Redmine**: source of truth. Accessible via its REST API over the internet. Cannot reach the internal network or Planka directly.
- **Planka**: Kanban board. Accessible on the internal network. Cannot reach Redmine directly.
- **The Brain**: a stateless Python service running as a Kubernetes CronJob. Polls both APIs, reconciles state, applies changes.

### Communication Flow

```
Brain ──read/write──► Planka
  │
  ├──read/write──► Redmine API (internet)
  │
  └──read-only──► Gerrit API (optional, internet)
```

- The brain discovers boards where the bot user is a member.
- The brain polls Redmine for ticket state.
- The brain polls Planka for card state and action history.
- If configured, the brain reads live review data from Gerrit (read-only; the brain never writes to Gerrit).
- All writes go from the brain to either Planka or Redmine — never directly between the two.

---

## Configuration

### Gerrit Integration (optional)

Set the following environment variables to enable Gerrit enrichment:

| Variable | Description |
|---|---|
| `GERRIT_URL` | Gerrit instance base URL |
| `GERRIT_USERNAME` | Gerrit HTTP username |
| `GERRIT_HTTP_PASSWORD` | Gerrit HTTP password (from Gerrit account settings) |
| `GERRIT_LABELS` | Comma-separated label names to display (default: `Code-Review,Verified`) |

All three of `GERRIT_URL`, `GERRIT_USERNAME`, and `GERRIT_HTTP_PASSWORD` must be set for Gerrit enrichment to activate. If any is absent, Gerrit enrichment is silently skipped.

The Gerrit client uses HTTP Basic Auth, strips the Gerrit XSSI prefix (`)]}'`) from every response, and calls the authenticated `/a/` API path. The brain reads from Gerrit only — it never writes to Gerrit.

### Board Setup

Add the bot user as a member of any Planka board you want synced. The bot will automatically discover all boards where it is a member.

### Status Mapping

Planka list names must match Redmine status names using a **case-insensitive prefix match**. No explicit mapping table is needed.

For example, if Redmine has statuses `New`, `In Progress`, `Resolved`, the Planka board should have lists named `New`, `In Progress`, `Resolved`. A list named `In Progress — Dev` also matches the status `In Progress` because the list name starts with the status name.

### Card Convention

Users manually create cards with a `[#ID]` prefix in the card name, where `ID` is the Redmine ticket number. For example: `[#1234] Fix login bug`.

Cards without this prefix are ignored by the bot.

---

## Data Mapping

### Card ↔ Ticket

One Planka card corresponds to exactly one Redmine ticket.

| Redmine field | Planka field |
|---|---|
| Issue ID | Card name prefix `[#ID]` |
| Subject | Card title (after prefix) |
| Status | List (matched by name, case-insensitive prefix) |
| Assignee | Card member (matched by email via shared identity provider) |
| Tester (custom field) | Card member (matched by email, bot-tracked) |
| — | Card description (Redmine ticket link inserted at top) |
| Gerrit Review (custom field) | Card description Gerrit Review link (inserted below ticket link) |
| — (Gerrit live data) | Card description `**Gerrit Labels**` block (label votes, worst-case across series) |
| — (Gerrit live data) | Card members: voters and commenters resolved by email |

### Membership Sync

Membership sync is **bidirectional** with bot-tracking:

- **Redmine→Planka (Case 1):** The bot adds Redmine assignees and testers as card members. It also removes card members that were **previously added by the bot** and are no longer the assignee, tester, or a Gerrit reviewer. Human-added members are never removed.
- **Planka→Redmine (Case 2):** If a Redmine assignee or tester is resolvable on the board but no longer a card member, their role is cleared on Redmine. If exactly one member remains on the card and they are not the current tester, they are set as the Redmine assignee.
- **Gerrit reviewers (always):** If Gerrit is configured and the ticket has a Gerrit Review URL, all voters and commenters across the change series are added as card members (resolved by email), unless a human previously removed them. Gerrit-added members are never removed during Case 1 reconciliation.

Bot-added vs human-added members are distinguished using Planka's action history (`addMemberToCard` / `removeMemberFromCard` actions where `userId` matches the bot user).

**Out of scope for MVP:** priority, due date, labels, comments.

---

## Bot Users

The brain authenticates with its own dedicated user in both Redmine and Planka (e.g. `sync-bot`). This makes all brain-initiated changes clearly identifiable in the activity logs of both tools, distinct from human-initiated changes.

This is the key mechanism used to decide which side to update on each run.

---

## Sync Logic (Brain — CronJob)

### Trigger

Kubernetes CronJob, runs every few minutes (interval configurable via `CRON_INTERVAL_MINUTES`, default 5).

### Lookback Window

The brain examines activity logs within a lookback window of `CRON_INTERVAL_MINUTES * 2` minutes. This provides overlap to avoid missing changes near run boundaries. Changes outside this window are not considered.

### Per-run Steps

1. **Discover boards** where the bot user is a member (via Planka API).
2. **For each board:**
   1. Fetch cards and lists from the Planka board.
   2. Filter to cards with `[#ID]` prefix ("managed cards").
   3. Fetch each corresponding Redmine ticket individually.
   4. For cards where the ticket was not found in Redmine, post a warning comment on the card (deduplicated — skipped if the same warning already exists).
   5. Fetch recent action history from Planka (card actions) and Redmine (issue journals) to identify who made the last change within the lookback window.
   6. If Gerrit is configured, fetch live review data (labels and reviewer emails) for each ticket that has a Gerrit Review URL. Related changes in the same series (excluding ABANDONED) are aggregated. Errors are caught per-ticket; a failed fetch leaves `gerrit_info` as `None` for that ticket.
   7. Build a Planka user email→ID map for assignee/tester matching.
   8. Match tickets to cards by `[#ID]`.
   9. Reconcile each matched pair.

### Reconciliation Rules

For each ticket↔card pair, determine who made the most recent relevant change on each side within the lookback window. Changes by the bot user are attributed to BOT; all others to HUMAN.

**Tiebreaker:** If both sides have human changes within the lookback window, the side with the more recent timestamp wins (the other side is treated as BOT).

#### Always applied (before case determination)

Regardless of which case applies, for every matched pair:
- If the card name is `[#ID]` with no subject, complete it from the ticket subject.
- Ensure the card description contains a link to the Redmine ticket at the top. If the ticket has a **Gerrit Review** custom field set, also upsert a Gerrit link on the line immediately below the ticket link. If Gerrit data was fetched, upsert a `**Gerrit Labels**` block (header line + votes line) immediately after the Gerrit link. If label votes are absent or Gerrit is not configured, the block is removed if present. The approved format is:
  ```
  [#42](https://redmine/issues/42)
  [Gerrit Review](https://gerrit/c/proj/+/12345)
  **Gerrit Labels**
  Code-Review: +2  Verified: +1
  ```
- If Gerrit is configured, add all Gerrit voters and commenters (across the change series) as card members, unless a human previously removed them. Gerrit-added members are protected from removal during Case 1.

#### Case 1: Last change on Redmine was by a human
→ **Redmine wins**: update the Planka card to match:
- Move card to the list matching the ticket's status (case-insensitive).
- Update card name to `[#ID] Subject`.
- Add Redmine assignee as card member (if not already a member).
- Add Redmine tester (custom field) as card member (if not already a member).
- Remove card members that were bot-added and are no longer the assignee, tester, or a current Gerrit reviewer.
- Never remove human-added members.

#### Case 2: Last change on Planka was by a human (card moved or members changed)
→ **Attempt Planka→Redmine write**:
- If the card has a recorded "moved from" list AND the destination list has a matching Redmine status → **write the new status to Redmine**, with a note attributing the change to the Planka user. This applies even when the current Redmine status has no corresponding Planka list (i.e. the card may have been in any list).
- If the destination list has no matching Redmine status → **leave the card as-is** and log a debug message.
- If no move was detected (e.g. only membership changes occurred) → **leave the card as-is**.
- **Member sync** (applied in all sub-cases): If a Redmine assignee/tester is resolvable on the board but missing from the card → clear their role on Redmine. If exactly one member remains and is not the tester → set as Redmine assignee.

#### Case 3: Last change on both sides was by the bot
→ **Nothing to do**, already in sync.

#### Invalid Ticket ID
- If a card has a `[#ID]` prefix but the ticket was not found in Redmine → **post a warning comment** on the card (deduplicated: checked against existing comment actions to avoid posting the same warning twice).

#### Unmapped Statuses

- If a Redmine ticket's status has no matching list name on the board:
  → **skip the card update**, **log an error**.

### Statelessness

The brain carries no state between runs. Change attribution is determined entirely from the activity logs of Redmine and Planka, using the bot user identity as the distinguishing factor. No PersistentVolume or external state store is required.

---

## User Identity

- Redmine and Planka share the same identity provider (OIDC).
- User matching is done by **email address**.
- No separate user mapping table is needed.

---

## Kubernetes Deployment

- Deployed as a **CronJob** (no Deployment, no Service, no ingress).
- Stateless: no PersistentVolume needed.
- Credentials (Redmine API key, Planka API token) injected as **Kubernetes Secrets** via environment variables.
- `concurrencyPolicy: Forbid` prevents overlapping runs.
- `activeDeadlineSeconds: 240` (4-minute deadline per job).
- `backoffLimit: 0` (no retry on failure).

---

## Logging

| Situation | Level |
|---|---|
| Ticket status has no matching list on the board | `WARNING` |
| Invalid ticket ID (not found in Redmine) | `WARNING` |
| Duplicate board ID skipped | `WARNING` |
| Card moved to non-synced list, leaving as-is | `DEBUG` |
| Planka→Redmine status update applied | `INFO` |
| Card updated (list, name) | `INFO` |
| Card name completed from ticket subject | `INFO` |
| Card description updated (ticket/Gerrit link/labels block) | `INFO` |
| Card member added (assignee, tester, or Gerrit reviewer) | `INFO` |
| Bot-added member removed (no longer in Redmine roles or Gerrit reviewers) | `INFO` |
| Failed to fetch Gerrit info for a ticket (exception caught) | `ERROR` (via `logger.exception`) |
| Board discovered / synced | `INFO` |
| Both sides bot-changed (no-op) | `DEBUG` |
| Case determination (1, 2, or 3) | `DEBUG` |

---

## Out of Scope (MVP)

- Priority, due date, label sync
- Webhook-based triggering (replaced by polling)
- Multi-board conflict resolution beyond "Redmine wins"
- Automatic card creation or deletion by the bot
