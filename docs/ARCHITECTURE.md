# Architecture

## Product model

A family defines children, calendar sources, a Family Calendar destination, and optional club settings in private configuration. The public beta turns that configuration into a **local plan**. A watched team calendar is a source of candidates, not proof that a child will attend. Relevance needs an explicit child binding, a verified personal invitation, or an exact known Family copy.

```mermaid
flowchart LR
  C[Private family.yaml and read token] --> R[Google Calendar and HTTPS iCal readers]
  R --> I[Identity and relevance checks]
  I --> P[Family planner]
  P --> H[Local HTML and JSON review]
  P --> X[HOLD on incomplete or uncertain evidence]
  G[Optional Gmail and provider inspection] -.-> I
  P -. future gated release .-> W[Calendar writer]
  I -. future gated release .-> D[Digest and mobile RSVP]
```

Solid arrows describe the supported public manual beta. Dotted arrows identify components in source or private development, not enabled public workflows.

## Public read-only path

1. `family_cli.py` loads and validates private YAML through `family_yaml.py` and the existing configuration schema.
2. `google_readonly.py` reads configured Google calendars and the Family destination with read scope. `direct_ical.py` reads explicitly configured HTTPS iCal/ICS sources. Incomplete inventories produce HOLD.
3. `v01_integration.py`, `live_runtime.py`, the shared identity/semantics modules, and `family_calendar.py` check relevance, identity, ownership, and duplicates. Title and time alone do not prove that two events are the same. The planner distinguishes REUSE, proposed CREATE/UPDATE/CANCEL, and HOLD.
4. `family_overview.py` and `family_cli.py` write a local HTML overview and private JSON reports. `family preview` requires read-only mode and all write flags off. Reports can contain family details and belong in a private directory.

Calendar-only operation can omit Gmail/provider inspection. Future personal invitation workflows must bind an invitation and provider panel to the exact child, source event, and observed provider state.

## Write design and boundary

The repository also contains `family_rsvp.py`, `mobile_digest.py`, `digest_svenskalag.py`, `gmail_sent.py`, and transaction code in `family_calendar.py`. They are partial building blocks, not a supported public write release. The published beta keeps `gmail_send`, `provider_save`, and `calendar_write` off.

The intended write contract requires exact child/source/destination binding, complete fresh reads, duplicate and ownership checks, a durable attempt record before one external action, HOLD and no automatic retry on uncertainty, and independent readback before COMMITTED. A private pilot has exercised parts of this contract. A new family's public write path needs separate acceptance. Historical Family copies need an explicit ownership decision before a writer can alter them.

## Deployment and data boundaries

The manual beta is installed from source. Docker and Compose examples support isolated demonstrations and development; no image is distributed and unattended operation is unverified for a new family. Keep OAuth tokens, invitation links, provider sessions, recipients, journals, and generated reports outside the repository. Public examples are synthetic. See [features](FEATURES.md) and the [Swedish installation guide](INSTALL-SV.md).
