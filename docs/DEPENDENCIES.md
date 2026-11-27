# Direct Python dependencies

The project source is licensed under the root [MIT LICENSE](../LICENSE).
The packages below are installed separately from Python package indexes;
their source code and license texts are not bundled in this GitHub source
candidate. No Docker image, Chromium binary, or operating system package is
distributed with this source release.

| Package | Version or requirement | Use | License | Upstream |
| --- | --- | --- | --- | --- |
| `google-api-python-client` | `==2.199.0` | Google Calendar/Gmail reader | Apache-2.0 | [googleapis/google-api-python-client](https://github.com/googleapis/google-api-python-client) |
| `google-auth` | `==2.57.0` | Google reader authentication | Apache-2.0 | [googleapis/google-auth-library-python](https://github.com/googleapis/google-auth-library-python) |
| `google-auth-httplib2` | `==0.4.2` | Google API HTTP transport | Apache-2.0 | [googleapis/google-auth-library-python-httplib2](https://github.com/googleapis/google-auth-library-python-httplib2) |
| `google-auth-oauthlib` | `==1.4.1` | Optional Google OAuth setup; in `requirements-google.txt`, not the live image | Apache-2.0 | [googleapis/google-auth-library-python-oauthlib](https://github.com/googleapis/google-auth-library-python-oauthlib) |
| `playwright` | `==1.64.0` | Optional provider browser / live requirement | Apache-2.0 | [microsoft/playwright-python](https://github.com/microsoft/playwright-python) |
| `pytest` | `==9.1.1` | Tests only | MIT | [pytest-dev/pytest](https://github.com/pytest-dev/pytest) |
| `setuptools` | `>=75,<76` | Build backend only | MIT | [pypa/setuptools](https://github.com/pypa/setuptools) |

The core package declares no mandatory runtime dependencies. Exact runtime
pins are in `requirements-live.txt` and `requirements-google.txt`; the build
and optional test requirements are in `pyproject.toml`. Duplicate appearances
of a package in those files describe different installation paths, not
bundled copies. License identification is based on the matching installed
package metadata for the six exact pins and the upstream project metadata
for `setuptools`. Transitive dependencies are resolved when these packages
are installed and are not distributed in this source candidate. An image
release would need its own full dependency and notice review.
