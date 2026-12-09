# Changelog

## Local 005 candidate — Family Calendar writer

- Connect an exact complete Family preview to one opted-in Calendar CREATE/UPDATE/REUSE using the existing planner, Google transport, durable journal and reader GET.
- Check managed-copy ownership and committed CREATE receipt before UPDATE/REUSE; reserve CREATE aliases and occurrence identity to block duplicate attempts. Official OSA NO remains separate from Family Decisions. CANCEL holds in this path.
- Add disabled private policy example and installation guide. No timer, OAuth grant, live write, production change or GitHub push.

## Local 004 candidate — official RSVP integration

- Reuse public Svenskalag/SportAdmin intake, exact child/activity binding, owner mobile Yes/No/Later, one provider Save/readback and shared RSVP journal in one opt-in daily library chain.
- Add one per-invitation request marker across days, separate verified official status rows in the shared Digest, and optional at-most-once owner warning on mobile submission failure.
- Keep private configuration and live Gmail sender proof at the installation boundary. No timer, credentials, production change or GitHub push.

## Unreleased candidate — opt-in shared Daily Digest delivery

- Adapt private A03's one-day reservation, single Gmail call, independent Sent header readback and NO_RETRY behavior around the existing seven-day Family Digest renderer.
- Add private `daily_digest.recipients` / `rsvp.recipients` config and an off-by-default `family-digest-send` command. One MIME has To/Cc; this candidate sends no separate OSA request and installs no scheduler.
- Document private Gmail tokens, scheduling, official RSVP integration boundary and synthetic blocked-network evidence. No live Gmail or GitHub publication in this candidate.

## Unreleased candidate — local read-only Daily Digest preview

- Add the previously verified seven-day Family Digest HTML/text renderer and a packaged `family-digest-preview` command.
- Let the existing `family preview` write private `display.json` from the family's read-only configuration, so Family Decisions and the Digest view can use its complete result directly.
- Document private state/output directories, exact identity/HOLD behavior and the absence of email, official RSVP, Calendar writes and scheduling. This is a local release candidate, not a published GitHub milestone.

This file records public repository milestones. Unreleased plans and private pilot evidence appear in [features](docs/FEATURES.md) and [roadmap](docs/ROADMAP.md), not as shipped features.

## 2026-12-03 — configured group preview and Calendar token renewal

- Match an explicitly configured whole multiword group phrase such as `LT9 Vit` to exactly one child and calendar source, in the unconfirmed team category.
- Mark matched activities with unknown types as unsupported; do not infer TRAINING/MATCH or personal participation.
- Refresh an invalid Google Calendar access token in memory when the existing refresh token is present, retaining exact scope checks and fail-closed HOLD.
- A private read-only preview displayed two `LT9 Vit`, two `F2017` and three `P14` unconfirmed rows with complete configured reads and zero external writes. An earlier `F2017` time difference remains unexplained; no unknown-type group row or personal activity was observed live. New-family acceptance remains open.

## 2026-12-03 — team-code activity preview (`de8885b`)

- Show exact, child- and source-bound team-code matches in a separate read-only preview group without treating them as confirmed participation.
- Keep ambiguous matches among uncertain candidates and outside the Calendar action plan.
- Document that `P14` and `P2014` are distinct codes. Textual `LT9 Vit` remained unsupported in this earlier commit.

## 2026-12-02 — Google onboarding (`1eeda07`)

- Add a Calendar-only `family connect-google` browser flow that creates a private token once.
- Hold on missing or broader granted scopes and on interrupted consent; bound the local callback wait.
- Explain Desktop OAuth client setup and the first Family preview path.

## 2026-11-29 — documentation update (`24ab9c8`)

- Explain the product vision, architecture, feature maturity, and release order.
- Kept the manual read-only beta and its code unchanged.

## 2026-11-28 — configurable V1 read-only beta (`f70d465`)

- Added private YAML compilation and `family validate` / `family preview` commands.
- Published a source-install path and local Family overview with uncertain candidates and HOLD.
- Kept Gmail sending, provider Save, Calendar writes, and unattended scheduling outside the supported beta.

## 2026-11-27 — read-only 1.1 beta (`86ce665`)

- Added Calendar-only reader support and local Family review improvements.
- Preserved read-only guards and explicit source completeness.

## 2026-11-27 — initial read-only beta (`ed77cd4`)

- Published the initial source candidate with Google/iCal/Family planning components, synthetic examples, and tests.

Commit references describe Git history; no GitHub Release or version tag is implied.
