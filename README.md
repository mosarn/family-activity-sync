# FamilySync — V1 read_only beta

Parents often have to piece together a child's week from several calendars, club invitations, and messages. FamilySync aims to put the relevant activities in one place, show what needs a decision, and keep the family calendar useful without guessing who will attend.

The complete product vision is a daily overview by email, a mobile way to answer personal club invitations, and a Family Calendar that reflects verified activities and decisions. The diagram shows that **product vision**, including stages beyond the published beta:

```mermaid
flowchart TB
  A[Calendars + club invitations] --> B[FamilySync]
  B --> C[Daily Digest]
  B --> D[Mobile RSVP]
  B --> E[Family Calendar]
```

**GitHub `main` provides the manual, read-only Family beta and an off-by-default Gmail Digest delivery command.** With private, explicitly enabled configuration and `--execute`, that command can send one shared HTML/text Digest with independent Sent readback. It sends no separate OSA request. No schedule is installed.

The later local 004 source candidate also offers an **opt-in official RSVP library path** for Svenskalag and SportAdmin. It uses the same Digest sender, a single owner-only OSA request, the existing mobile form, provider readback and shared RSVP journal. Live Gmail sender authentication must be supplied by each installation; this candidate has no standalone OSA scheduler or live acceptance. See [official RSVP integration](docs/OFFICIAL-RSVP.md).

The local 005 source candidate adds an opt-in, single-action [Family Calendar writer path](docs/CALENDAR-WRITER.md) from an exact, complete Family preview. CREATE, UPDATE and REUSE reuse the existing planner, journal, Google transport and readback. The public example is inactive; no live Calendar grant or scheduler is installed.

The [feature matrix](docs/FEATURES.md) distinguishes this beta from private pilot results, development, and plans. The private pilot has sent Daily Digests, processed mobile RSVP decisions, and made bounded Calendar changes with journals and independent readback; those results do not make the public write paths ready for use. See the [architecture](docs/ARCHITECTURE.md), [roadmap](docs/ROADMAP.md), and [change history](CHANGELOG.md).

## Start

For the local read-only view, see [Daily Digest preview](docs/DAILY-DIGEST-PREVIEW.md). The optional, inactive-by-default sender is documented in [Daily Digest delivery](docs/DAILY-DIGEST-DELIVERY.md).

Python 3.12 and separately installed dependencies are required. From this package root:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[family-config,google-readonly]'
install -d -m 700 "$HOME/.config/family-activity-sync"
install -m 600 config/examples/family.example.yaml "$HOME/.config/family-activity-sync/family.yaml"
```

Edit the private YAML with your own children, sources, and Family Calendar destination. Use your family's Google Cloud Desktop OAuth client to connect a Google account that can read every selected calendar. The [installation guide](docs/INSTALL-SV.md#google-och-direkt-ical) covers the Cloud settings, private client file, and browser consent. Then run:

```sh
.venv/bin/family connect-google --client "$HOME/.config/family-activity-sync/google-client.json" --token "$HOME/.config/family-activity-sync/google-reader-token.json"
```

The command requests only Calendar events read access and creates a private token file. Use a **new** private output directory for the first preview:

```sh
.venv/bin/family validate --config "$HOME/.config/family-activity-sync/family.yaml"
.venv/bin/family preview --config "$HOME/.config/family-activity-sync/family.yaml" --output "$HOME/.config/family-activity-sync/preview-001"
```

Open `preview-001/overview.html` locally. `result.json` contains source status and counts; `private-review.json` contains personal details and must stay private. An incomplete source or destination gives HOLD, never an empty calendar. Set each child's organization, team, calendar source and optional multiword `group` in the private YAML. A standalone team code such as `F2017`, or a configured whole group phrase such as `LT9 Vit`, appears under **Team activities – not yet confirmed** only with one matching child and source. Similar fragments and ambiguous matches remain uncertain; `P14` and `P2014` are distinct. A team or group match never proves personal participation or enters the Calendar action plan. If its activity type is unclassified, the preview marks it unsupported rather than assuming TRAINING or MATCH. The preview does not start a scheduler, send mail, or write to Calendar or providers.

The beta has been tested with synthetic data and a previously configured private family's read-only sources. In one private preview of this candidate, two `LT9 Vit` group activities, two `F2017` activities and three `P14` activities were displayed as unconfirmed, with complete configured reads and zero external writes. The cause of one `F2017` occurrence-time difference from an earlier preview is unknown. No matching unknown-type group activity appeared live; unsupported-type behavior has synthetic tests. A new family's OAuth setup, complete source access, and unattended scheduling have not been verified as a general installation.

See the [Swedish installation guide](docs/INSTALL-SV.md), [release status](docs/RELEASE-STATUS.md), and [dependency notices](docs/DEPENDENCIES.md). The source uses [MIT](LICENSE), Copyright (c) 2026 Mo Creations. Python dependencies are installed separately; no Docker image is distributed.
