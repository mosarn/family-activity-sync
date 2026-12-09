# Features and evidence levels

**Published** means part of the supported manual read-only beta. **Included in this source package** means available in the version containing this file, with the evidence and limits shown below. **Private pilot verified** means observed in a separately configured private installation; it does not imply a usable public workflow. **In development** means source, staging, or synthetic tests exist but general live acceptance is outstanding. **Planned** means a product goal rather than a released capability. A feature can have a published read-only part and a later write part.

| Capability | Level | Current boundary |
| --- | --- | --- |
| Private `family.yaml`, `family validate`, local `family preview` | **Published** | Manual use; synthetic package acceptance and a previously configured private family's read-only preview. New-family OAuth remains unverified. |
| Google Calendar sources and Family destination | **Published, read-only** | Read scope and completeness checks; no Calendar modification. |
| Direct HTTPS iCal/ICS and explicit child binding | **Published, read-only** | General source/UID/occurrence handling and synthetic regression; write effects are disabled. |
| Identity, relevance, duplicate checks, Family plan and HOLD | **Published, read-only** | Watched club entries remain candidates. CREATE/UPDATE/CANCEL are proposals; exact existing copies can be REUSE. |
| Team and configured group activities in local preview | **Included in this source package, read-only** | Exact child- and source-bound codes and whole multiword group phrases, such as `LT9 Vit`, appear as not yet confirmed and outside the action plan. `P14` and `P2014` are distinct; fragments and ambiguous matches remain uncertain. Unknown group activity types are marked unsupported, not inferred as training or match. |
| In-memory Google Calendar token renewal | **Included in this source package, read-only** | An invalid access token with an existing refresh token is renewed in memory after exact scope checks; failed renewal holds. One private refresh and bounded Calendar source/target GET passed. The token file was unchanged. |
| Local HTML/JSON overview and English/Swedish Family standard text | **Published** | English is default. Reports contain private details. Digest/RSVP localization is incomplete. |
| Seven-day local Daily Digest HTML/text preview | **Included in this source candidate, read-only** | Requires a complete private Family preview and exact Family Decisions; no Gmail, official RSVP, Calendar write or timer. Private output is create-once. |
| Personal Svenskalag and SportAdmin inspection | **In development** | One selected Svenskalag invitation passed a private staging read without Save. A new family's full provider path is not accepted. |
| Daily Digest with seven-day view, deadlines and attention items | **Private pilot verified; public version in development** | The private installation sent a Digest with independent Gmail Sent readback. Public sending is off; preview and delivery work has synthetic tests. |
| Mobile RSVP, provider Save and independent readback | **Private pilot verified; public version in development** | Private YES/NO cases exist. Public form and transaction components are partial and disabled. Uncertainty requires HOLD/NO_RETRY. |
| Mobile receipts, second provider readback and grouped failure alert | **Private pilot installed; public version in development** | Installed private code passed synthetic tests. A genuine post-install alert and all new readback cases remain unobserved. |
| Family Calendar CREATE/UPDATE and scheduled execution | **Private pilot verified; public version in development** | The private schedule has written bounded changes; a later exact CREATE had independent readback. Public preview never executes. |
| CANCEL after verified NO or complete source absence | **Private pilot rules; public write behavior planned** | Requires exact ownership, complete observations, a journal and readback. Absence alone is not permission to delete. |
| Unattended scheduler and new-family onboarding | **Planned acceptance** | Development/container examples exist; live OAuth setup and stable unattended operation for a new family are unverified. |

Private pilot evidence cannot be transferred to another family's account, provider session, calendar, or journal. See [architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md), and [release status](RELEASE-STATUS.md).
