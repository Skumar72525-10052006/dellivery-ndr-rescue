# Security Policy

## Supported Versions
| Version | Supported | Notes |
|---|---|---|
| `main` (V1 pilot) | Yes | Active 5-day FDE pilot branch |
| Older commits | No | Pilot repo — always use latest `main` |

## Reporting a Vulnerability
If you discover a security issue, **please do not open a public GitHub issue** with exploit details, secrets, or sensitive data.

Instead, report it privately via **GitHub Private Vulnerability Reporting** (Security tab -> *Report a vulnerability* on this repository).

Include:
1. A clear description of the vulnerability and potential impact.
2. Steps to reproduce (using **synthetic test data only** — never real customer data).
3. Affected endpoint, module, or commit hash.

**Response Targets:**
- Acknowledgement: within **48 hours**
- Initial triage & severity assessment: within **5 business days**
- Fix / mitigation plan communicated as soon as confirmed

## Scope & Security Commitments
This repository enforces the following baseline protections:
- **No real customer data:** Pilot datasets (`Client Shared Files/`) are strictly local-only and gitignored. Tests and fixtures use synthetic data only.
- **No secrets in source:** API keys, TMS sandbox tenant keys, `.env` files, and credentials must never be committed.
- **PII & free-text protection:** Raw customer phone numbers, names, addresses, landmarks, and API keys are never logged. Customer free text is not sent to cloud LLMs by default.
- **Opt-out & write-back safety:** `STOP` opt-outs and human takeover checks are enforced before outbound sends and TMS writes.
- **Template-bound replies:** Automated customer messages must never promise refunds, discounts, or free delivery.

## Out of Scope
- Issues against the external hosted mock TMS sandbox itself (`d2fx6o52qv8n2b.cloudfront.net`), which is operated outside this repository.
- Automated denial-of-service or rate-limit flooding against shared demo/grading endpoints.

> For internal architecture, threat modeling, authentication, and PII-handling implementation details, see [docs/SECURITY.md](docs/SECURITY.md) *(to be populated)*.
