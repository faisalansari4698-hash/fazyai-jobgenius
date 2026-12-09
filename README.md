# JobGenius AI

A resume feedback and job-matching prototype. It runs locally by default and
uses a small built-in ruleset. A limited public web preview is deployed on
Render and uses Neon for account storage; it is not production-ready.

## Run locally on Windows

Run `.\run-local.ps1` from the repository folder. The first run creates a
Python virtual environment and installs only the pinned local web dependencies;
internet access is needed for those package downloads. Then open
http://127.0.0.1:8080/ in your browser. The service binds to localhost only, so
the app is not publicly accessible. Resume processing is handled by the local
API and does not upload files to a cloud service. Press Ctrl+C in the terminal
to stop it.

The API documentation is available at http://127.0.0.1:8080/docs and health
status at http://127.0.0.1:8080/healthz.

The local app now uses a SQLite database under `backend/.local/` for account
records. The run script generates a local session secret there. Both are
excluded from Git.

## Android app scaffold

The native app is in `android/`. It can select a resume and call the local API
for analysis or job matching. Open the `android/` folder in Android Studio to
sync the Gradle project. Debug builds target `http://10.0.2.2:8080/` from the
Android emulator, which reaches the host machine when the local API is running
on port 8080.

The emulator's HTTP exception is limited to the debug build and the emulator
host address. Release builds require HTTPS and have no default backend URL. Set
the Gradle property `jobgeniusApiBaseUrl` when building a release APK, for
example `-PjobgeniusApiBaseUrl=https://your-api-host/`. Do not put API keys or
credentials in the Android app.

The app's current prototype workflow sends the selected resume to the backend
for in-memory analysis or matching. Use the local API at `10.0.2.2:8080` from
the Android emulator during debug; uploads are limited to 10 MB.

## Local resume analysis prototype

The backend can analyze PDF and DOCX files locally at
`POST /api/v1/resumes/analyze`, or compare one with a job description at
`POST /api/v1/resumes/match`. The authenticated
`POST /api/v1/resumes/draft` endpoint returns extracted resume text for editing
along with recognized skill-match guidance. All three endpoints accept
multipart form data and process files in memory; files are not stored. Uploads
are limited to 10 MB, PDFs to 100 pages, and analysis is rule-based with no
model or external AI API. The browser draft editor can print or save its
contents as PDF using the browser's print dialog. DOCX paragraph and list
boundaries are retained and displayed with resume-style headings, spacing, and
bullets. It also provides deterministic improvement prompts and copyable
templates, explicitly labeled as rule-based rather than AI-generated. Prompts
use placeholders and verified detected skills; they do not rewrite the resume
or add missing skills automatically.
The estimated compatibility indicator is not an employer's proprietary ATS
score. Matching currently compares a built-in list of recognized IT skills and
does not make hiring recommendations.

### Optional Gemini-assisted job-description matching

The authenticated `POST /api/v1/resumes/match/gemini` endpoint compares an
uploaded resume with a user-pasted job description using Google Gemini, then
returns the existing rule-based skill comparison alongside the AI assessment.
The user must separately consent for each Gemini request. Extracted resume text
and the job description are sent to Google; JobGenius does not intentionally
store either text or the Gemini result. Gemini output is untrusted and is
validated before being returned. It is an estimate, not an ATS score or hiring
decision.

Set `GEMINI_API_KEY` as a private server environment variable and never expose
it in the browser or commit it. The default model is
`gemini-4-hydrogen`; configure `GEMINI_MODEL` only to a model available to the
AI Studio project. The endpoint is limited to five requests per user per hour
per server process. Gemini free-tier quotas and data-use terms can change, and
free-tier requests may be used to improve Google's products; see the Gemini
terms before enabling the feature. Without server configuration, this endpoint
returns service unavailable and ordinary rule-based matching remains usable.

## Accounts and privacy

The prototype has open email/password registration. New passwords may contain
any characters and must be 6 to 15 characters long; no exact length or
character mix is required. Passwords are stored as salted PBKDF2 hashes.
Existing accounts with longer passwords can still sign in. Sessions use
eight-hour signed HTTP-only cookies, with same-origin checks and a basic
in-process authentication-attempt limit. Accounts can be deleted from the
workspace. There is no email verification or password-reset flow yet. The
limit is per server process and is not a substitute for a production
abuse-prevention service.

Resume uploads require a separate consent checkbox and are processed in memory;
the application does not intentionally save resume files or job descriptions.
Account email, password hash, and consent/account timestamps are stored in the
database. Hosting providers may have their own connection/security logs and
retention policies. See the draft [data handling notice](./backend/app/static/privacy.html).
The operator details supplied are FazyAi (India), support/privacy contact
`support@jobgenius.ai`, an expected three-day response time, and an intended
global audience. No mailing address or separate support page was supplied.
The notice remains a draft and needs operator/legal review for the regions
served before accepting public users.

## Partner management

Signed-in users can apply as a college, recruitment agency, training institute,
or influencer. Applications require administrator approval. Approved partners
receive a unique referral code/link and a dashboard with attributed
registrations, paid-subscription conversions, accrued earnings, and payout
status. Commission rates are set per partner and constrained to 15–25%;
existing commissions retain the rate captured when payment was recorded.

Set `JOBGENIUS_ADMIN_EMAILS` to a comma-separated list of administrator account
emails in the deployment environment (for example
`admin@example.com,ops@example.com`). Create/sign in to an account with one of
those addresses to use the administrator dashboard and APIs. Do not grant admin
access to a public or shared mailbox.

Database changes are versioned in `backend/migrations/`. With the backend
environment configured, run `cd backend && alembic upgrade head` before
deploying. Startup retains the existing SQLAlchemy schema creation path and
adds the partner columns for compatibility with existing installs. `DATABASE_URL`
continues to use the existing Neon PostgreSQL configuration; local development
and tests use SQLite.

There is no payment-provider integration in this repository. After a
subscription payment is confirmed in the billing provider, an administrator
records it through `POST /api/v1/admin/subscription-payments` using the referred
user ID, a unique provider payment reference, and the amount in INR paise.
Recording is idempotency-protected by the unique reference and creates the
partner commission only when the user has approved-partner attribution.
Partners can request their available accrued balance; administrators mark
payout requests paid or rejected. The API does not collect or transfer money.
The relevant endpoints require the existing signed-in session and
same-origin protection; admin operations additionally require the configured
admin role.

## Public web preview

The source is in a private GitHub repository and the public preview is hosted
on Render with Neon PostgreSQL for account storage. These are third-party
hosted services, not local processing. Review current terms and usage limits;
do not add a payment method, upgrade, or enable paid resources without explicit
approval. Keep `DATABASE_URL` and `JOBGENIUS_SESSION_SECRET` only in provider
environment settings and never commit or share them.

The Render free web service can sleep when idle and uses an ephemeral local
filesystem; it is not intended for production-grade workloads. The Neon
database connection is configured to resolve IPv4 addresses for Render
connectivity while retaining the hostname for TLS verification and routing.

The Render free web service uses Neon for account storage because free Render
filesystems cannot persist SQLite data across restarts. The app creates its
small account table on startup. For PostgreSQL, the app resolves IPv4
addresses for each new connection while retaining the database hostname for
TLS verification and routing. Confirm database backups, retention, privacy
notice and operator contact details before inviting users. This prototype has
no email verification or password-reset flow; account abuse controls are
basic and process-local. Public access should initially be treated as a small,
low-risk preview, not a production service.

Before inviting a larger audience:

- Review the privacy notice and applicable requirements for each region served.
- Verify Neon backup/restore and account deletion using a controlled test
  account; do not use a real user's resume or credentials for these checks.
- Replace or supplement the in-process authentication-attempt limit before
  running multiple service instances or inviting a large audience. It does not
  persist across restarts or coordinate limits between instances.
- Confirm the support contact and account recovery process.

GitHub Actions now compiles the backend, runs a health smoke check, and runs
backend tests on pushes to `main` and pull requests; the workflow can also be
started manually. No account credentials or secrets belong in source control.

## Important status

Resume analysis and ordinary job-description matching use limited heuristics.
Optional Gemini-assisted matching is available when the operator configures a
Gemini API key; it only matches an uploaded resume to a job description pasted
by the user and does not provide live job listings. The editable draft is
extracted source text with matching guidance, not an AI rewrite. PDF export
uses the browser's print/save dialog. Authentication and account storage are
implemented for the preview, but there is no email verification or password
reset. The optional R2 endpoints are not used by the current resume workflow,
and no Android APK has been built.
