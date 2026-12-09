# V1 read_only beta

## Local 005 source candidate: Family Calendar writer

Unpublished, opt-in library integration on the 004 codebase. It binds a complete read-only Family preview to a fresh exact source and destination, then reuses existing Calendar CREATE/UPDATE/REUSE, journal, managed-copy ownership, reader readback and NO_RETRY. A verified official NO is distinct from Family Decisions; CANCEL HOLDs in this 005 path. Synthetic mock-Calendar integration passes. The public example is disabled, no writer grant/timer is installed, and private A03 remains unchanged. Live source/OSA completeness, actual Calendar permissions and private journal migration still require separate acceptance. [Guide](CALENDAR-WRITER.md).

## Local 004 source candidate: official RSVP integration

Unpublished, opt-in library integration on the 003 codebase. One daily invocation can put separately verified Svenskalag/SportAdmin status in the shared Digest and send one owner-only OSA request for pending invitations. The existing 25-hour mobile form, single-answer journal, provider Save/readback and NO_RETRY are reused. The synthetic two-provider chain passes with all transports blocked or mocked. The public package still needs an installation-specific authenticated Gmail sender-evidence callback for live intake; no standalone OSA command, timer, production activation or live Gmail/provider test is claimed. [Integration guide](OFFICIAL-RSVP.md).

## Local release candidate: opt-in Daily Digest delivery

This unpublished candidate adds `family-digest-send` around the existing Family HTML/text renderer: private To/Cc routing, one durable day reservation, a separate Gmail Sent reader and NO_RETRY. It is disabled without private `enabled: true` and `--execute`; no timer is installed. A blocked-network synthetic chain covers the shared MIME, separate single OSA-owner policy, Sent match/mismatch and duplicate prevention. No live Gmail or new-family delivery acceptance has occurred. Official RSVP data remains outside this public candidate; see [delivery guide](DAILY-DIGEST-DELIVERY.md). The older status below documents the published base and prior read-only evidence.

## Local release candidate: Daily Digest read_only preview

This unpublished candidate adds a packaged `family-digest-preview` command and a private `display.json` emitted by successful `family preview`. A user with their own private `family.yaml` can run the existing Family preview, optionally save internal Family Decisions, then create local HTML/text for the next seven dates. The new synthetic end-to-end CLI path passed with blocked network and zero external writes. It does not send mail, submit official RSVP, write Calendar events, or schedule itself. See [Daily Digest preview](DAILY-DIGEST-PREVIEW.md). Published `main` and its operational scope remain as described below until a separate release decision.

Base: published read_only 1.1 commit `86ce6650021cbc8068e1b8124baf659ca85bea65`.
Compared with read_only 1.1, this version adds private `family.yaml` compilation and the `family validate` / `family preview` commands. It reuses existing Google/iCal readers, Family planning, relevance filtering and read_only write barriers. Later Digest delivery experiments are excluded.

A previous private-family live run verified complete Google/iCal and Family destination reads, two selected activities, uncertain club candidates and zero external writes. It does not verify a new family's OAuth or calendar access. Networkless package tests verify CLI, configuration and synthetic Family planning, but not unattended scheduler operation. Incomplete reads remain HOLD.

A separate private two-child read-only preview of this source candidate completed all configured sport-calendar and Family-target reads. It displayed two `F2017`, two `LT9 Vit` and three `P14` activities on their exact child/source bindings as **not yet confirmed**, with zero selected activities, Calendar actions or external writes. Eighteen multiple-code titles and one shared child-ambiguous title remained uncertain. The HTML separates personally verified, unconfirmed team/group and other uncertain sections; the personal section was empty live. `P14` and `P2014` are not aliases. One earlier `F2017` occurrence was absent at its old exact time while its source/title appeared at another time; the cause was not established. No matching unknown-type group row appeared live, so `UNSUPPORTED` behavior is synthetic-test evidence only. This preview does not establish a new family's onboarding.

One separate private Calendar-only trial renewed an expired access token in memory and read a configured source and Family target. The original token file stayed byte-identical. The reader now attempts refresh when credentials are invalid and a refresh token exists, with scope checks before and after and HOLD on failure. The validated iMac runtime used `google-auth 2.57.0`; its system Python has an older incompatible credential-state behavior. Use the installed package environment rather than system Python for private tests.

Combined source verification passed 127 targeted, networkless tests across team matching, YAML compilation, Google reader, Family calendar/CLI/overview, live runtime and integration. One shared-calendar test was deselected because its contradictory expectation also fails on the previous public baseline; the actual ambiguous candidate remains non-actionable. These checks do not establish a GitHub Release, version tag or general new-family acceptance.

Calendar CREATE/UPDATE/CANCEL, provider Save, OSA and Digest sending are outside this read_only beta. CREATE proposals are not approved for writing. Legacy Family copies have not been migrated. Provider bindings need separate verification. English is the default Family text language; Swedish standard Family text is available. Digest/OSA localization remains incomplete.

MIT LICENSE and dependency notices are included. No Docker image is distributed. The manifest and SHA256SUMS specify the exact source package.
