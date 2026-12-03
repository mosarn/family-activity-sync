# Changelog

This file records public repository milestones. Unreleased plans and private pilot evidence appear in [features](docs/FEATURES.md) and [roadmap](docs/ROADMAP.md), not as shipped features.

## Unreleased — team activity preview candidate

- Show exact, child- and source-bound team-code matches in a separate read-only preview group without treating them as confirmed participation.
- Keep ambiguous matches among uncertain candidates and outside the Calendar action plan.
- Document that textual `LT9 Vit` is unsupported and that `P14` and `P2014` are distinct codes.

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
