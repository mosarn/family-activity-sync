# Family Activity Sync — V1 read_only beta

Configure a family in one private `family.yaml`, validate it, and generate a local Family Calendar preview. The preview reads Google Calendar and direct HTTPS iCal/ICS sources plus the Family destination. It shows verified personal activities, proposed actions, and HOLD. **No proposed action is executed.**

## Start

Python 3.12 and separately installed dependencies are required. From this package root:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[family-config,google-readonly]'
install -d -m 700 "$HOME/.config/family-activity-sync"
install -m 600 config/examples/family.example.yaml "$HOME/.config/family-activity-sync/family.yaml"
.venv/bin/family validate --config "$HOME/.config/family-activity-sync/family.yaml"
```

Edit the private YAML with your own children, sources, and Family Calendar destination. Store your Google authorized-user read token separately as `google-reader-token.json` (mode `0600`) beside the YAML. Then use a **new** private output directory:

```sh
.venv/bin/family preview --config "$HOME/.config/family-activity-sync/family.yaml" --output "$HOME/.config/family-activity-sync/preview-001"
```

Open `preview-001/overview.html` locally. `result.json` contains source status and counts; `private-review.json` contains personal details and must stay private. An incomplete source or destination gives HOLD, never an empty calendar. A watched team or generic club calendar does not prove participation: such entries remain candidates. The preview does not start a scheduler, send mail, or write to Calendar or providers.

See the [installation guide](docs/INSTALL-SV.md), [release status](docs/RELEASE-STATUS.md), and [dependency notices](docs/DEPENDENCIES.md). The source uses [MIT](LICENSE), Copyright (c) 2026 Mo Creations. Python dependencies are installed separately; no Docker image is distributed.
