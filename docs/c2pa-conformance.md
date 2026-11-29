# C2PA conformance and a trusted signing certificate

Status as of 2026-11-29: **eligible as an Israeli osek murshe; EOI filled in, awaiting Daniel's reCAPTCHA submit; then the agreement with Erin Barratt.**

## Why
`src/noise_recorder/c2pa_sign.py` signs with a locally generated CA. Verifiers report the
signature as valid and the signer as untrusted (`signingCredential.untrusted`). A trusted signer
needs a claim signing certificate from a CA on the C2PA Trust List. CAs issue one only against a
C2PA conformance record ID.

## Cheapest route (confirmed on ssl.com, 2026-11-29)
SSL.com C2PA Free Tier: one Level 1 Claim Signing Certificate, valid 1 year, issued through the
SSL.com portal. You must apply with a valid C2PA conformance record ID. SSL.com also asks for a
CSR, Organization Validation and "Generator Product Validation".
- https://www.ssl.com/article/free-c2pa-claim-signing-certificates-why-ssl-is-giving-away-trust/
- Timestamp allowance: the pages disagree (2,500 or 10,000 a year). That is irrelevant here, because
  the app uses DigiCert's public TSA.

## Conformance Program process (program v0.2)
Source: https://opensource.contentauthenticity.org/docs/conformance/conformance-impl-guide
1. Expression of Interest (Google Form, linked from https://c2pa.org/conformance/). It asks for
   the legal organisation name and address "as registered with your jurisdiction", plus the product type.
2. Generator Product Company Agreement (Linux Foundation e-signature, by an authorised officer).
   Templates: https://github.com/c2pa-org/conformance-public/tree/main/legal-agreements
3. Intake form: certificate DN (CN = product name, O = legal org, C), implementation class
   (this app would be **Edge**), max assurance level, and media types generated or validated.
4. Security architecture document (Markdown template, Appendix C):
   https://github.com/c2pa-org/conformance-public/blob/main/docs/v0.2/C2PA%20Generator%20Product%20Security%20Architecture%20Document%20Template.md
   Worked example: https://github.com/contentauth/conformance-example-app
5. TOE diagram (recommended).
6. Sample evidence: a signed file plus a crJSON or JSON manifest report for each media type (WAV, MOV, MP4).
7–9. Review by an administrator and a second approver, then a Notice of Conformant Status
   (contains the record ID), then publication in
   https://github.com/c2pa-org/conformance-public/blob/main/conforming-products/conforming-products-list.json

Level 1 (quoted from the docs): "secure authentication when requesting certificates, an
encrypted signing key with controlled access, scanning for known vulnerabilities with timely
patching, and protected traffic and hosting". No attestation is required. Level 2 adds
hardware-backed key storage.

## Known gaps before applying
- The signer key is stored unencrypted (`openssl pkcs8 -nocrypt`, mode 0600). Level 1 appears
  to require an encrypted key.
- Unconfirmed: fees; whether individuals or open-source projects can apply (the forms and
  agreements are worded for companies); the exact Edge-class Level 1 rules (in the Generator
  Product Security Requirements PDF, not yet read).

## Log
- 2026-11-29: email sent to conformance@c2pa.org asking about individual eligibility, fees, and
  software key storage at Level 1 for Edge (Gmail message ID 1a2249cc84742c5b). Awaiting reply.
- 2026-11-29: Scott Perry (conformance admin) replied that individuals can't sign, but registration with a legal
  organisation in Israel is enough: fill in the EOI, then Erin Barratt arranges the legal agreement. A VAT-registered
  sole trader (osek murshe, trading as DSR Holdings) qualifies. Answers: no fees now (nominal cost-recovery fees
  expected within a year); an encrypted software-stored key is fine at Level 1 Edge.
- 2026-11-29: EOI Google Form filled in by agent browser (Legal Org "Daniel Rosehill, trading as DSR Holdings
  (Osek Murshe, Israel)", the DSR Holdings business address in Jerusalem; Generator Product).
  It hit a reCAPTCHA image challenge, so the agent left it unsubmitted. Google saved the draft to Daniel's account for him to submit. Reply sent saying the
  EOI is coming and offering the VAT certificate (Gmail 1a227fd145bf72d4).
- 2026-11-29: the EOI reCAPTCHA kept failing for Daniel too, so the answers went to Scott by email instead
  (Gmail 1a22804002835833), asking him to accept them that way. Waiting for his reply.
