# smart-cab-security-platform
  AI-powered taxi safety platform with GPS tracking, SOS alerts, route deviation detection, and emergency response features.

## ℹ️ Brand

**Product name: Smart Security AI Cab** — displayed consistently across the app
(navbar, login, rides, safety center, admin, browser tab & favicon), just like
Uber/Ola keep their brand everywhere. Internal technical names (API routes,
`SMARTCAB_*` env vars, `smartcab_*` localStorage keys) stay unchanged so
existing logins and deployments are never broken.

## 🚀 Product upgrade (v3)

The app now runs like a real product instead of a demo:

### 🔐 Security
- Passwords are **hashed with PBKDF2-HMAC-SHA256 (210k iterations)** — never stored in plain text.
- Login/signup return a **signed auth token** (`Authorization: Bearer <token>`); every user-scoped
  endpoint (`/api/users/*`, trips, contacts, profile) is **owner-checked (401/403)**.
- **Rate limiting** on auth + emergency endpoints, **CORS allowlist** via env, **debug endpoints disabled**
  unless `SMARTCAB_DEBUG=true`, and **no hard-coded secrets** (keys come from the environment).

### 🚕 Real ride experience
- Every ride gets a **Ride ID** like `SC-2026-000184` (persisted, never reused).
- Full **ride lifecycle**: `REQUESTED → DRIVER_ASSIGNED → DRIVER_ACCEPTED → DRIVER_ARRIVING →
  RIDE_STARTED → IN_PROGRESS → COMPLETED` (+ `CANCELLED`, `DANGER`) with validated transitions
  (`POST /api/trips/{id}/status`).
- **My Rides** page (`/rides`) — Active / Upcoming / Completed / Cancelled with driver cards,
  Ride IDs, fares and live tracking.

### 🛡️ Safety Center (`/safety`)
- **Emergency SOS workflow** with confirmation → alert state (Ride ID, driver, vehicle, location,
  notified contacts, quick-dial 112/181/108). Honest notice: it does **not** auto-call emergency services.
- **Share Live Ride** creates a 24-hour tracking link and prepares the SMS for trusted contacts.
- **Real route-deviation detection** (`POST /api/ai/route-safety/check`): GPS point vs. the
  pickup→dropoff line, returns the actual distance in meters — a rule-based geometric check,
  **not** fake random "AI" scores. Every check is explicitly labeled as not claiming danger.

### 🛠️ Admin / Safety dashboard (`/admin`)
- Stats (active rides, emergencies, drivers online, deviations), active emergency cards with
  **Respond**, and an active-rides table with ride-status controls. Locked behind `X-Admin-Key`.

## ⚙️ Environment variables (backend)

| Variable | Purpose | Default (dev) |
|---|---|---|
| `SMARTCAB_SECRET_KEY` | Signs auth tokens | none — random per boot if unset (logins reset on restart) |
| `SMARTCAB_ADMIN_KEY` | Admin dashboard key | none — **admin stays locked until set** |
| `SMARTCAB_EVIDENCE_KEY` | Evidence upload key | none — upload endpoint disabled until set |
| `SMARTCAB_CORS_ORIGINS` | Comma-separated allowed origins | `*` (set to your Vercel URL in production) |
| `SMARTCAB_DEBUG` | Local dev only: `/api/debug/*` + public dev keys | off |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` | Online payments (UPI / cards / netbanking) | unset → payments off |
| `RAZORPAY_WEBHOOK_SECRET` | Verifies Razorpay's server-to-server confirmations | unset → webhook returns 503 |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` | Real SMS to emergency contacts | unset → preview only |
| `DATABASE_URL` | Postgres (Supabase) persistence | unset → in-memory + disk |

Set `SMARTCAB_SECRET_KEY`, `SMARTCAB_ADMIN_KEY` and `SMARTCAB_CORS_ORIGINS` in production.

**Local development only** (`SMARTCAB_DEBUG=true`): demo login `aayushi@example.com` / `smartcab123`,
admin key `smartcab-admin-dev-key`. These public values are **rejected when `SMARTCAB_DEBUG` is off**, so a
production deploy can never be opened with a key that is written in this README.

## 💳 Online payments (Razorpay)

Riders — logged in **or guests** — can pay for a ride with UPI, cards, netbanking or wallets from the booking
screen and from **My Rides**. Card/UPI details never touch this server.

1. Create a Razorpay account → **Settings → API Keys** (start with *Test mode* keys `rzp_test_…`).
2. In Render set `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`.
3. In Razorpay **Settings → Webhooks** add `https://<your-render-service>.onrender.com/api/payments/webhook`,
   events `payment.captured`, `order.paid`, `payment.failed`; put the secret you choose into `RAZORPAY_WEBHOOK_SECRET`.
4. Redeploy. The **Pay** button appears automatically (`GET /api/payments/config` → `enabled: true`).
   Test with Razorpay's test UPI/card details, then switch to Live keys when you are ready.

| Endpoint | Purpose |
|---|---|
| `GET /api/payments/config` | Public: is payment enabled + public key id |
| `POST /api/payments/create-order` | Creates an order for the ride's **server-computed fare** (never a client amount) |
| `POST /api/payments/verify` | Verifies Razorpay's HMAC signature, then marks the ride `PAID` |
| `POST /api/payments/webhook` | Signed confirmation from Razorpay (works even if the rider closes the tab) |
| `GET /api/admin/payments` | Admin: all orders + total collected (`X-Admin-Key`) |

Fares are always recomputed on the server when a ride is booked, so a tampered request cannot lower the price.
Without Razorpay keys nothing is charged and the API answers `503` — it never fakes a payment.

## 🔐 Security notes

- Ride data is private: `GET /api/trips` is admin/owner-scoped; a single ride needs the owner's login or the
  ride's secret `X-Trip-Token` (returned once at booking and kept by the browser — this is how guests work).
- Live-share link ids are random 24+ character secrets (they protect live location and camera) and are validated
  before touching the filesystem.
- The AI assistant can only read or act on a ride the caller can prove they own.
- Wrong admin keys are rate-limited; uploads are size-capped and filenames sanitised; `/api/evidence` is admin-only.
- If a real password ever lived in `database/*.json` (now redacted) it is still in git history — **change it**.

## 🚀 Deploy: Render (backend) + Vercel (frontend)

### 1. Render — backend
1. Push this branch to GitHub.
2. Render Dashboard → **New → Blueprint** → select the repository.
3. Render reads the root [`render.yaml`](render.yaml) and creates the `smartcab-backend` service from `backend-python-ai/`.
4. Environment variables are auto-generated: `SMARTCAB_SECRET_KEY`, `SMARTCAB_ADMIN_KEY`, `SMARTCAB_EVIDENCE_KEY` (shown once — **copy the admin key**, it's the password for `/admin`).
5. After the first deploy, set **`SMARTCAB_CORS_ORIGINS`** to your real Vercel URL, e.g. `https://smart-cab-security-platform.vercel.app` (the blueprint defaults to `*` so the app works immediately; tighten it for production).
6. Optional: add `DATABASE_URL` (Supabase pooler) for Postgres persistence, or `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `TWILIO_FROM_NUMBER` to send real SMS.

> Render free tier sleeps after inactivity — the keep-alive workflow (`.github/workflows/keep-alive.yml`) pings `/api/health` every 10 minutes. Update `RENDER_HEALTH_URL` (repo secret) or the URL inside it after deploy.

### 2. Vercel — frontend
1. Vercel → **Add New Project** → import the repo → **Root Directory: `frontend`** (or configure a monorepo setting).
2. Framework preset: **Vite** (auto-detected via `frontend/vercel.json`).
3. Add environment variable (Settings → Environment Variables):
   - `VITE_API_URL` = `https://<your-render-service>.onrender.com`
4. Deploy. The SPA rewrites in `vercel.json` already handle `/rides`, `/safety`, `/admin`, `/track/:id`.

### 3. Connect the two
- Backend is reachable from the frontend via `VITE_API_URL`; without it, `frontend/src/api.js` falls back to the previous backend URL.
- The frontend sends `Authorization: Bearer <token>` automatically (see `src/api.js`), so the browser never stores credentials in cookies.

### Sanity checks after deploy
- `GET https://<backend>/api/health` → `{"status": "ok", ...}`
- `POST /api/auth/login` with the demo account → returns a `token`
- `GET /api/admin/stats` with `X-Admin-Key: <copied key>` → stats JSON
- Open `<frontend>/admin` and unlock with the same key

## Documentation

- [Project Idea](docs/Project_Idea.md)
- [Requirements](docs/Requirements.md)
- [System Architecture](docs/System_Architecture.md)
- [Team Roles](docs/Team_Roles.md)
- [Project Roadmap](docs/Project_Roadmap.md)
- [Project Timeline](docs/Project_Timeline.md)
- [Technology Stack](docs/Technology_Stack.md)

## Week 2 - UML Diagrams

### Use Case Diagram
See: [Use Case Diagram](docs/Use_Case_Diagram.md)

### Class Diagram
See: [Class Diagram](docs/Class_Diagram.md)

### Sequence Diagram
See: [Sequence Diagram](docs/Sequence_Diagram.md)

### State Diagram

See: [State Diagram](docs/State_Diagram.md)

### Activity Diagram

See: [Activity Diagram](docs/Activity_Diagram.md)


## Week 3 - Database Design

### ER Diagram
See: [ER Diagram](docs/ER_Diagram.md)

### Database Schema
See: [Database Schema](docs/Database_Schema.md)

### Data Dictionary
See: [Data Dictionary](docs/Data_Dictionary.md)

### Database SQL
See: [Database.sql](docs/Database.sql)

### System_Architecture_Diagram
See:  [System_Architecture_Diagram](docs/System_Architecture_Diagram.md)


## Week 4 - Backend Development

### API Design
- [API Design](docs/API_Design.md)

### Module Design
- [Module Design](docs/Module_Design.md)

### Backend Architecture
- [Backend Architecture](docs/Backend_Architecture.md)

### Business Logic
- [Business Logic](docs/Business_Logic.md)

## Login Page
See: [Login Page](docs/Login_Page.md)  

## Driver Registration Page
See: [Driver Registration](docs/Driver_Registration.md)

## Ride Booking Page
See: [Ride Booking](docs/Ride_Booking.md)

## Live Tracking Page
See: [Live Tracking](docs/Live_Tracking.md)

## SOS Emergency Page
See: [SOS Emergency](docs/SOS_Emergency.md)


## Week 5 - Frontend Development

### User Interface Design
- [User Interface Design](docs/UI_Design.md)

### Home Page Design
- [Home Page Design](docs/Home_Page.md)

### Authentication Pages
- [Authentication Pages](docs/Authentication_Pages.md)

### Dashboard Design
- [Dashboard Design](docs/Dashboard_Design.md)

### Frontend Integration
- [Frontend Integration](docs/Frontend_Backend_Integration.md)

### API Integration
- [API Integration](docs/API_Integration.md)

### Responsive Design
- [Responsive Design](docs/Responsive_Design.md)

## Project Modules

### Frontend
See: [Frontend Source Code](frontend/)

### Backend (Python — FastAPI) ✅ ACTIVE
The Python FastAPI service in [`backend-python-ai/`](backend-python-ai/) is the **single backend for the whole app**:
bookings (`/api/bookings` + `/api/trips`), SOS, live GPS tracking (`/api/location/*`),
live cabin video streaming (`/api/video/stream/*`), auth, pricing, evidence and emergency logging.

- Share links and live video chunks are persisted to disk, so they survive service restarts (Render free-tier sleeps).
- The frontend points at this backend via one config file: [`frontend/src/api.js`](frontend/src/api.js).

### 🤖 AI Safety Agent (LangChain + Gemini) ✅ ACTIVE
The rider app's Help chat is a **real LangChain ReAct agent** (`POST /api/agent`): a Gemini LLM
runs a ReAct loop (LangGraph) and decides which of 5 tools to call — `get_ride_status`,
`share_live_location`, `trigger_sos`, `report_driver`, `get_safety_tips`. It may only report
what those tools return (no invented ride data). If the rider says "I'm scared, call for
help", the agent fires a real SOS itself (ride → DANGER, emergency logged, contacts attached).

- Set `GEMINI_API_KEY` in the Render environment (free tier: [aistudio.google.com](https://aistudio.google.com/apikey)) to activate the LLM.
- Without the key, or if a call fails, the endpoint **automatically falls back** to the scripted
  multilingual assistant (`/api/assistant` logic) — the app never breaks. The chat shows a
  🤖 AI Agent badge on replies that came from the LLM.
- Agent tools + fallback are covered by automated tests in [`backend-python-ai/tests/test_api.py`](backend-python-ai/tests/test_api.py).

### Backend (Java — Spring Boot) ⚠️ RETIRED
See: [Java Backend](backend-java-core/)

The Java backend is **retired** — the app no longer calls it. Its endpoint contract
(`POST /api/bookings`, `GET /api/bookings`, `PUT /api/bookings/{id}/sos`) is fully
re-implemented in the Python backend so nothing depends on it. The folder is kept
only for reference and can be deleted safely.

### Database
See: [Database Files](database/)




## Week 6 - GPS Tracking Integration

### Live Tracking
- [Live Tracking](docs/Live_Tracking.md)

### Live Tracking Test Guide
- [Live Tracking Test Guide](TEST_LIVE_TRACKING.md)


## Week 7 - Testing and Bug Fixing

### Test Cases
- [Test Cases](docs/Test_Cases.md)

### Bug Fixing
- [Bug Fixing](docs/Bug_Fixing.md)

# Week 8 - Deployment and Documentation

The final week focused on API integration, integration testing, final feature enhancement, deployment testing, and final project verification.

### Week 8 Documentation

- [API Integration](docs/API_Integration.md)
- [Integration Testing](docs/Integration_Testing.md)
- [Final Feature Enhancement](docs/Final_Feature_Enhancement.md)
- [Deployment Testing](docs/Deployment_Testing.md)

### Week 8 Activities

- API integration between frontend and backend
- Integration testing of major modules
- Final feature enhancement
- GPS and emergency workflow verification
- Error handling verification
- Frontend and backend deployment testing
- Final system verification
- Final project documentation

