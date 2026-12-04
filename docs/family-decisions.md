# Local family planning decisions

This isolated feature uses a completed, private `family preview` report. It does not fetch sources or send anything. It accepts one parent's choice for one child and one exact source occurrence: **Plan to attend**, **Not attending**, or **Decide later**. These are family planning choices only. They are never official provider RSVP answers or Google Calendar decisions.

## Use on the server

1. Make a fresh `read_only` Family preview with this candidate's `family_cli.py`, into a new private directory outside the Git repository. The preview must finish `PASS` with every configured source complete and zero external writes. Old previews lack the event ID and iCal UID needed for team rows.
2. Add a private `0600` `display.json` in the preview directory with `timezone`, `children` and `calendars` mappings. Use the family's configured time zone; if the preview includes `config/installation.json`, the app checks that they match. Every visible child and calendar source needs a readable name. Keep the exact IDs only as mapping keys, never as display values.
3. Make a separate private state directory outside the repository: `install -d -m 700 ~/.local/state/family-decisions-test`. Keep the preview and state accessible only to the parent account.
4. From this candidate checkout, run:

   ```sh
   PYTHONPATH=src python3 -m family_decisions \
     --preview /absolute/private/path/to/preview \
     --state "$HOME/.local/state/family-decisions-test" --port 8765
   ```

5. On the MacBook, use the existing SSH connection with a local forward to the server's `127.0.0.1:8765`, then open `http://127.0.0.1:8765/` in a browser. Example forward: `ssh -L 8765:127.0.0.1:8765 SERVER_ALIAS`. Stop the local test server with Ctrl-C when finished.

The server binds only to `127.0.0.1`. The private state file is `family-decisions.json`, written atomically with mode `0600`; it remains outside Git. Only a new complete preview permits choices. The screen keeps personally verified and unconfirmed team activities separate. Ambiguous source or child identities receive no choice form. Other uncertain candidates stay in the private preview report.

For each visible row, click one choice. The click submits immediately and shows **Saved family decision** only after private readback. A failed save shows an explicit error and confirms no new choice. **No family decision** means no choice has been made; **Decide later** is an explicit saved choice. Repeat with another button to change the decision. Dates display in the configured family time zone, including the end date for overnight activities; exact timestamps remain in the private record. After replacing the preview with a fresh complete one, moved or changed occurrences show **Review again**. Missing or ambiguous activities move to **Needs new review**; their earlier choice stays stored for history but is never applied as current. This review state stays latched even if the old occurrence reappears. Choose again only after inspecting the current source.

The state file is a local planning journal, separate from Family writer, official OSA and Calendar journals. It does not drive Calendar, provider Save, Gmail or a scheduler. There is no production installation in A03-FAMILY-DECISIONS-001.
