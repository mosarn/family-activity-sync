# Opt-in Daily Digest delivery

This candidate adds one optional Gmail delivery step to the existing [read-only Family Digest preview](DAILY-DIGEST-PREVIEW.md). It sends one UTF-8 multipart HTML/text message per local day: the first `daily_digest.recipients` address is `To`, and any later addresses are `Cc`. `rsvp.recipients` names the single owner for a later official RSVP adapter. This delivery step sends **no separate RSVP request or reminder** and cannot submit a provider response or write Calendar.

## Private configuration and first run

Install the package with its `google-readonly` extra, and provide two **existing** scope-specific Gmail OAuth token files: `gmail.send` for sending and `gmail.readonly` for independent Sent readback. This candidate does not grant, create or broaden OAuth consent. The two tokens must be different files, mode `0600`, under private `0700` directories. The `sender` must be the mailbox authorized by the send token; this is also checked by Sent readback. Keep all config, tokens, preview, decisions, journal and rendered content outside Git.

Copy `config/examples/digest-delivery.example.json` to a private `0700` directory and set the JSON file to `0600`. Replace the sample addresses and absolute token paths with your own. The example has `enabled: false`; installation creates no active service or timer. Keep `rsvp.recipients` to exactly one address that also receives the Digest. This is a recipient policy only while official RSVP data is unavailable in the public build.

Run the existing `family validate`, `family preview` and, if desired, `family-decisions` workflow first. The Family preview must be complete, have zero external writes, and have a `result.json` no older than `daily_digest.max_preview_age_hours` (default example: 26). Create a private `0700` journal directory. Check the config without sending:

```sh
family-digest-send \
  --config "$HOME/.config/family-activity-sync/delivery.json" \
  --preview "$HOME/.config/family-activity-sync/preview-001" \
  --state "$HOME/.config/family-activity-sync/decisions" \
  --journal "$HOME/.config/family-activity-sync/digest-journal"
```

After **your own** installation and mail authorization decision, set `enabled: true` and add `--execute` to that same command. One invocation reserves `digest-YYYY-MM-DD.json` in the private journal before any Gmail call. It makes one `messages.send` call with `num_retries=0`, checks the exact Sent ID, thread, label and From/To/Cc/Subject headers through a separate read-only Gmail client, and marks the manifest `SENT` only after that readback. A missing, conflicting or uncertain result leaves `DISPATCH_RESERVED`; later invocations for that day HOLD. Inspect Gmail Sent and the journal manually before any recovery. Never delete or overwrite a reservation just to retry.

## Schedule and official RSVP boundary

The package installs **no scheduler**. To run daily, put the same `--execute` command in one scheduler of your choice, after your complete read-only Family preview. For example, an existing user service may call it at local 07:00 after a fresh Family preview; configure that unit and its timer under your own user account, set the timezone in your Family config, and enable only this one Digest chain. A user timer can use `OnCalendar=*-*-* 07:00:00` with its service invoking the command above plus `--execute`. This is a configuration example, not an installed timer; choose your own hour and confirm that the Family preview completes first. The example config does not activate a timer. If replacing an existing sender, cut over its one service rather than running both.

The public Family preview and Family Decisions renderer shows internal planning and explicitly labels official RSVP as **not shown**. A later official RSVP adapter must supply separately verified invitation identity, response state, recipient owner and current source/journal completeness before its rows can enter the Digest; that adapter must preserve the existing one-provider-answer and NO_RETRY rules. It is not part of this candidate. `rsvp.recipients` does not send RSVP mail by itself.
