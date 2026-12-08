# Presentation guide (about 10 minutes, no internet needed)

Start: `python app.py` → http://localhost:4179. Everything is fictional; point out the yellow **LOCAL DEMO** banner and **MOCK/SIMULATED** labels as you go. Password for seeded accounts: the `ICHEMC_DEMO_PASSWORD` you set (see FLASK_REFERENCE.md).

| Min | Persona (top-bar menu) | Do this | What it shows |
|---|---|---|---|
| 0:00 | Visitor | Home → *Conferences* → open **IChemC Annual Sessions 2027** → fees, deadlines, speakers, sponsors, *Programme* → *Download programme (PDF)* | Public site, branding, downloads |
| 1:30 | Visitor | *Publications → Search articles* (try author `Kasun`, then a nonsense title) → open an article (note MOCK identifier) | Search, empty state, DOI is mock |
| 2:30 | Participant | Open *Conferences → Frontiers in Chemical Technology Symposium 2027* → Register as **Non-member** → pick *Payment fails*, then *Payment stays pending* → resolve pending as success | Server-side price, mock outcomes, one-time resolution |
| 4:00 | Participant | Receipt PDF, ticket PDF, QR on the registration page | Real PDFs, opaque QR |
| 4:30 | Administrator | *Check-in* → choose the event → upload the QR image saved from the ticket (or type the code) → upload again | Same validator for camera/image/manual; duplicate shows first time |
| 5:30 | Participant | Registration page → certificate PDF → open the verification link | Attendance-gated certificate; minimal public data |
| 6:00 | Author | *My submissions → New submission* (journal) → fill, attach any small PDF → *Submit for review* | Validation, private files, frozen version |
| 7:00 | Editor | Editor queue → the submission → assign **Prof. Ruwan Reviewer** (authors and the submitter are excluded from the reviewer list) | Assignments |
| 7:30 | Reviewer 1 | Accept → note authors are hidden → submit review with a confidential note | Anonymity, review privacy |
| 8:15 | Editor → Author | Request revisions → as author upload a revision (Version 2 appears, Version 1 kept; the confidential note is not visible) | Immutable versions |
| 9:00 | Editor | Re-assign, accept, **Validate & publish** to an issue, *Editor queue → Manage issues → Publish issue* → search shows it publicly | Publication, visibility rules |
| 9:30 | Administrator | *Administration → Reports* (CSV), *Audit log*, *Backup & restore* (create, then restore), *Integrations* | Operations; reset with *Reset demo data* when done |

Roles help: `/help` and `/help/<role>`. Reset between runs: *Administration → Reset demo data* or `flask --app app seed` (server stopped).

## Known limitations to mention
* Camera scanning needs a real camera and permission; without one the page explains and offers QR-image upload and manual entry.
* Persona login bypasses the password on purpose; real login, signup and password reset (via the simulated inbox) also work.
* Payments, email, DOI, SSO and repository sync are simulated.
