# Family Activity Sync — read_only 1.1 candidate

This candidate reads configured Google Calendar and direct HTTPS iCal/ICS
sources and plans Family Calendar changes without making them. A private
single-family acceptance run verified complete reads, English Family
projections and zero external writes for one configured calendar window.
That run does not prove every provider, family or future calendar window.

Set `mode` to `read_only`, `provider_inspection` to `false`, and all write
flags to `false` in a private `installation.json`. The Family Calendar
projection supports `communication_language` `en` (default) or `sv`.
Source text that cannot be rendered reliably receives a review marker.
Personal, owner-approved text stays in a private file outside this package.

No Calendar CREATE, UPDATE or CANCEL is executed in read_only mode. Provider
Save, Digest sending and mobile OSA are outside this beta. Existing Family
copies are not adopted or migrated. See [installation](docs/INSTALL-SV.md)
and [release status](docs/RELEASE-STATUS.md).

This is a source-code read_only beta prepared for publication. The owner
has confirmed publication rights to the project code and selected the
[MIT license](LICENSE) under the Mo Creations public name. Direct Python
dependencies are listed in [dependency notes](docs/DEPENDENCIES.md); they
are installed separately and are not bundled here. Isolated dependency
installation, synthetic startup and the local Git history have been
verified. Onboarding with another family's real Google accounts remains
unverified. No Docker image is distributed with this package.

Calendar-only Family review can use a token with only Calendar read scope when
provider inspection is disabled. A local private HTML overview separates
existing activities, unexecuted proposals and HOLD rows. See the
[1.1 setup guide](host-install/v1-readonly-003-README.md). New-family OAuth
and unattended scheduler operation remain unverified. This 1.1 candidate
has not been published.
