// Single source of truth for the Smart Security AI Cab backend URL.
//
// The Java (Spring Boot) backend that used to run at localhost:8080 is
// retired — the Python FastAPI service is now the ONE backend for the
// whole app (bookings, tracking, live video, auth, pricing, evidence).
//
// Resolution order:
//   1. VITE_API_URL            — explicit override (new Render service, etc.)
//   2. VITE_PREVIEW_API_PORT   — sandbox/preview environments, where the
//                                backend runs on another port of the SAME
//                                preview domain (e.g. "5173-xxx.e2b.app"
//                                -> "8081-xxx.e2b.app"). Set only in dev.
//   3. The production Python backend on Render.
function resolveApiBase() {
  const env = typeof import.meta !== "undefined" ? import.meta.env : null;
  if (env && env.VITE_API_URL) return env.VITE_API_URL;

  if (env && env.VITE_PREVIEW_API_PORT && typeof window !== "undefined") {
    const host = window.location.host;
    const match = host.match(/^\d+-(.+)$/); // "5173-<sandbox>.e2b.app"
    if (match) {
      return `${window.location.protocol}//${env.VITE_PREVIEW_API_PORT}-${match[1]}`;
    }
  }

  return "https://smart-cab-security-platform-1.onrender.com";
}

export const API_BASE = resolveApiBase();

// ---------------------------------------------------------------------------
// 🔐 AUTH HELPERS — after login the backend returns { ...user, token }.
// We keep the token in localStorage (smartcab_token) and send it as
// `Authorization: Bearer <token>` on every protected API call.
// ---------------------------------------------------------------------------
/** Headers object for plain fetch() calls that need the bearer token. */
export function authHeaders() {
  const token = getAuthToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export function getAuthToken() {
  try {
    const token = localStorage.getItem('smartcab_token');
    if (token) return token;
    const rawUser = localStorage.getItem('smartcab_user');
    if (rawUser) {
      const user = JSON.parse(rawUser);
      if (user && user.token) return user.token;
    }
  } catch (e) { /* storage unavailable */ }
  return null;
}

export function storeAuth(user) {
  if (!user) {
    localStorage.removeItem('smartcab_token');
    localStorage.removeItem('smartcab_user');
    return;
  }
  const token = user.token || null;
  const safeUser = { ...user };
  delete safeUser.token;
  if (token) localStorage.setItem('smartcab_token', token);
  localStorage.setItem('smartcab_user', JSON.stringify(safeUser));
}

// ---------------------------------------------------------------------------
// 🎫 RIDE ACCESS TOKENS — every booking returns a secret `accessToken` once.
// Guests (no account) prove they own a ride by sending it as `X-Trip-Token`.
// We remember the last few in localStorage, keyed by trip id.
// ---------------------------------------------------------------------------
const TRIP_TOKENS_KEY = 'smartcab_trip_tokens';

function readTripTokens() {
  try {
    const parsed = JSON.parse(localStorage.getItem(TRIP_TOKENS_KEY) || '{}');
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch (e) { return {}; }
}

/** Call with the booking response so the browser can act on this ride later. */
export function rememberTrip(trip) {
  if (!trip || trip.id == null || !trip.accessToken) return;
  try {
    const all = readTripTokens();
    all[String(trip.id)] = trip.accessToken;
    const ids = Object.keys(all);
    // keep only the 20 most recent rides
    ids.slice(0, Math.max(0, ids.length - 20)).forEach((id) => delete all[id]);
    localStorage.setItem(TRIP_TOKENS_KEY, JSON.stringify(all));
  } catch (e) { /* storage unavailable */ }
}

export function getTripToken(tripId) {
  if (tripId == null) return null;
  return readTripTokens()[String(tripId)] || null;
}

/** Headers proving ownership of a ride (empty object when we have no token). */
export function tripHeaders(tripId) {
  const token = getTripToken(tripId);
  return token ? { 'X-Trip-Token': token } : {};
}

/**
 * Unguessable id for a live-share link. The link id IS the secret protecting a
 * rider's live location and camera feed, so it must come from a CSPRNG —
 * never from a booking id or a timestamp.
 */
export function newShareLinkId() {
  const bytes = new Uint8Array(18);
  (typeof crypto !== 'undefined' && crypto.getRandomValues
    ? crypto.getRandomValues(bytes)
    : bytes.forEach((_, i) => { bytes[i] = Math.floor(Math.random() * 256); }));
  const b64 = btoa(String.fromCharCode(...bytes))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `RIDE_${b64}`; // 5 + 24 chars, [A-Za-z0-9_-] only
}

export function getAdminKey() {
  try {
    return sessionStorage.getItem('smartcab_admin_key') || '';
  } catch (e) { return ''; }
}

export function storeAdminKey(key) {
  try {
    if (key) sessionStorage.setItem('smartcab_admin_key', key);
    else sessionStorage.removeItem('smartcab_admin_key');
  } catch (e) { /* noop */ }
}

/**
 * fetch() wrapper that attaches the auth token + admin key and parses JSON.
 * Returns the parsed response body; throws on !ok with the API detail.
 */
export async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  const token = getAuthToken();
  if (token) headers.set('Authorization', `Bearer ${token}`);
  const adminKey = getAdminKey();
  if (adminKey) headers.set('X-Admin-Key', adminKey);
  if (options.body && typeof options.body === 'string' && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  let data = null;
  const contentType = res.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    data = await res.json();
  } else {
    data = await res.text();
  }
  if (!res.ok) {
    const detail =
      (data && typeof data === 'object' && (data.detail || data.message)) ||
      (typeof data === 'string' && data) ||
      `Request failed (${res.status})`;
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}
