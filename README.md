# JobGenius AI

A resume feedback and job-matching prototype. It runs locally by default and
uses a small built-in ruleset. Public hosting is not configured until the
operator supplies the required database, secret, and privacy details.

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
`POST /api/v1/resumes/match`. Both endpoints accept multipart form data and
process files in memory; files are not stored. Uploads are limited to 10 MB,
PDFs to 100 pages, and analysis is rule-based with no model or external AI API.
The estimated compatibility indicator is not an employer's proprietary ATS
score. Matching currently compares a built-in list of recognized IT skills and
does not make hiring recommendations.

## Accounts and privacy

The prototype has open email/password registration with a 12-character
minimum, salted PBKDF2 password hashes, eight-hour signed HTTP-only session
cookies, same-origin checks, and a basic in-process authentication-attempt
limit. Accounts can be deleted from the workspace. There is no email
verification or password-reset flow yet. The limit is per server process and
is not a substitute for a production abuse-prevention service.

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

## Public hosting preparation

`render.yaml` is a deployment template only; nothing is deployed by this
repository. The intended no-subscription preview uses Render's free web-service
tier and Neon's free PostgreSQL tier. These are third-party hosted services,
not local processing. Check their current terms and usage limits before
creating accounts; do not add a payment method, upgrade, or enable paid
resources without explicit approval.

1. Create a **private** GitHub repository for this project and push the source.
   The website can be public while the source repository stays private.
2. Create a Neon project on its free tier and copy the PostgreSQL connection
   string. Keep the string private; do not commit it or send it in chat.
3. In Render, create a Blueprint from the private repository and select the
   free web-service plan. Do not select or attach a paid service.
4. Before deploying, set `DATABASE_URL` to the Neon connection string,
   `JOBGENIUS_SESSION_SECRET` to a new random value of at least 32 characters,
   and confirm `APP_ENV=production`. Store secrets only in the provider's
   environment settings.
5. Deploy the blueprint. Render provides an HTTPS `*.onrender.com` address.
   Free web services can sleep when idle, have ephemeral local filesystems,
   and are not intended for production-grade workloads.

The Render free web service uses Neon for account storage because free Render
filesystems cannot persist SQLite data across restarts. The app creates its
small account table on startup. For PostgreSQL, the app resolves IPv4
addresses for each new connection while retaining the database hostname for
TLS verification and routing. Confirm database backups, retention, privacy
notice and operator contact details before inviting users. This prototype has
no email verification or password-reset flow; account abuse controls are
basic and process-local. Public access should initially be treated as a small,
low-risk preview, not a production service.

Before public release, complete the privacy notice and operator contact,
configure and verify database backups/deletion, review abuse controls and
logging, manually validate the production app, and verify that production uses
HTTPS. The GitHub Actions workflow is manual-only; its backend test step is
skipped unless explicitly selected. No account credentials or secrets belong
in source control.

## Important status

The resume analysis and job matching use a limited local heuristic; there is no
Gemini or other LLM integration, saved profile, or generated resume/PDF yet.
Authentication and account storage are implemented for the prototype, but the
web app is not publicly deployed. The optional R2 endpoints are not used by the
current resume workflow. No cloud resources, database accounts, or hosting
accounts are configured.
