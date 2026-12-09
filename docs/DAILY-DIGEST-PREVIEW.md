# Local Daily Digest preview

This source candidate adds a local seven-day HTML/text view. It reads a complete `family preview` and private Family Decisions. It does not send mail, submit RSVP, write Calendar events, or install a timer.

First complete the [read-only installation](INSTALL-SV.md), fill in your own private `family.yaml`, and run `family validate` and `family preview`. The Family preview must print `FAMILY_PREVIEW_PASS`; it then contains private `result.json`, `private-review.json`, and `display.json`. `display.json` gets child names and source identifiers from your own configuration. An incomplete source or destination is HOLD and cannot produce a Digest.

Create private state and a **new empty** output directory outside the source checkout:

```sh
install -d -m 700 "$HOME/.config/family-activity-sync/decisions"
install -d -m 700 "$HOME/.config/family-activity-sync/digest-001"
.venv/bin/family-digest-preview \
  --preview "$HOME/.config/family-activity-sync/preview-001" \
  --state "$HOME/.config/family-activity-sync/decisions" \
  --output "$HOME/.config/family-activity-sync/digest-001"
```

Open `digest-001/digest.html` or `digest-001/digest.txt` locally. Files are created once at mode `0600`; the directories must be `0700`. An empty decision state is valid and shows **No family decision**. To save internal choices, use the existing `family-decisions --preview ... --state ...` command with the same paths; choices are matched by exact activity identity and current time. Changed or missing identities show **Review again**. Official RSVP is explicitly absent from this view. For another preview, use a new Family preview directory and a new Digest output directory; do not overwrite old results.

The preview may read Google Calendar or HTTPS iCal when `family preview` runs, using only the configured reader. `family-digest-preview` itself reads local private files and makes no network request. No private YAML, token, journal, preview or rendered HTML/text belongs in Git.
