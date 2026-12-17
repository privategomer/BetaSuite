# Security Policy

## Supported Versions

Starting with 2.0 GA, security fixes are provided for the latest stable release in the newest minor line. Install the latest stable patch in that supported line. New security fixes go to that line. Before 2.0 GA, no app release line is supported.

<!-- supported-versions:start -->

| Version | Support status |
| ------- | ------------- |
| 2.0.x (latest stable: 2.0.1) | Supported |
| Other 2.x minor lines | Unsupported |
| 1.x | Archival and unsupported |
| Prerelease builds and dependency releases | Unsupported as app releases |

<!-- supported-versions:end -->

At 2.0 GA, 1.x becomes archival and unsupported. Historical releases and tags remain available. After 3.0, the intent is to provide security fixes for only the latest minor line of the immediately preceding major, starting with 2.x, once a protected backport release path has been tested. Until that path is tested and enabled through reviewed changes, no previous-major line is supported.

## Reporting a Vulnerability

Please report suspected vulnerabilities privately using **Report a vulnerability** on the repository's **Security** tab. Do not report security issues in public issues, discussions, or pull requests.

Include the affected BetaSuite version, your operating system, the impact, and clear steps to reproduce the issue. A minimal proof of concept is helpful when it can be shared safely. Do not include personal data, private media, credentials, or other sensitive material in a report.

We aim to acknowledge reports within five business days and provide an update at least every 14 calendar days while the report is under review. Investigation and release timelines depend on the issue's severity and complexity.

If we confirm a vulnerability, we will work with the reporter on a fix and coordinated disclosure. We will publish an advisory and release a fix when appropriate. Reporter credit is optional and will be included only with the reporter's consent.

If we do not consider a report to be a vulnerability, we will explain the decision and its reasoning when possible. We may ask for more information before reaching a decision.
