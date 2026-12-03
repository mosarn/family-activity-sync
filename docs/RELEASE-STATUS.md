# V1 read_only beta

Base: published read_only 1.1 commit `86ce6650021cbc8068e1b8124baf659ca85bea65`.
Compared with read_only 1.1, this version adds private `family.yaml` compilation and the `family validate` / `family preview` commands. It reuses existing Google/iCal readers, Family planning, relevance filtering and read_only write barriers. Later Digest delivery experiments are excluded.

A previous private-family live run verified complete Google/iCal and Family destination reads, two selected activities, uncertain club candidates and zero external writes. It does not verify a new family's OAuth or calendar access. Networkless package tests verify CLI, configuration and synthetic Family planning, but not unattended scheduler operation. Incomplete reads remain HOLD.

A separate private two-child read-only preview of this team-code candidate verified three unconfirmed `F2017` activities and three unconfirmed `P14` activities on the configured sources, with zero external writes. These are team-relevant candidates, not verified personal attendance. The HTML separates personally verified activities, unconfirmed team activities and other uncertain candidates. Textual `LT9 Vit` is not matched, `P14` and `P2014` are not aliases, and ambiguous team matches remain uncertain. The private run does not establish a new family's onboarding.

Calendar CREATE/UPDATE/CANCEL, provider Save, OSA and Digest sending are outside this read_only beta. CREATE proposals are not approved for writing. Legacy Family copies have not been migrated. Provider bindings need separate verification. English is the default Family text language; Swedish standard Family text is available. Digest/OSA localization remains incomplete.

MIT LICENSE and dependency notices are included. No Docker image is distributed. The manifest and SHA256SUMS specify the exact source package.
