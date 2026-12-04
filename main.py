# ============================================================
# FOODLOOP AI - MAIN FASTAPI APPLICATION
# ============================================================

import os
import html
import hmac
import base64
import hashlib
import secrets
import re
import math
import time
import threading
import json
import urllib.request
import urllib.error
import urllib.parse
from datetime import datetime
from urllib.parse import urlparse
from pathlib import Path

from dotenv import load_dotenv

from fastapi import (
    FastAPI,
    Request,
    Form,
    Query
)

from fastapi.responses import (
    HTMLResponse,
    RedirectResponse,
    JSONResponse,
    Response
)

from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from starlette.middleware.sessions import SessionMiddleware


# ============================================================
# LOAD ENVIRONMENT
# ============================================================

load_dotenv()


# ============================================================
# IMPORT DATABASE
# ============================================================

import database


# ============================================================
# IMPORT AI AGENT
# ============================================================

try:
    from ai_agent import (
        run_food_matching_agent,
        run_receiver_selection_agent,
    )
    AI_AGENT_AVAILABLE = True
except Exception as e:
    print("AI AGENT IMPORT ERROR:", e)
    run_food_matching_agent = None
    run_receiver_selection_agent = None
    AI_AGENT_AVAILABLE = False


# ============================================================
# PHASE 3.4 - NOTIFICATION AGENT
# ============================================================

try:
    from notification_agent import run_notification_agent
    NOTIFICATION_AGENT_AVAILABLE = True
except Exception as e:
    print("NOTIFICATION AGENT IMPORT ERROR:", e)
    run_notification_agent = None
    NOTIFICATION_AGENT_AVAILABLE = False


# ============================================================
# PHASE 3.5 - EXPIRY / RESCUE AGENT
# ============================================================

try:
    from expiry_rescue_agent import (
        analyze_food_expiry,
        scan_provider_foods,
    )
    EXPIRY_RESCUE_AGENT_AVAILABLE = True
except Exception as e:
    print("EXPIRY / RESCUE AGENT IMPORT ERROR:", e)
    analyze_food_expiry = None
    scan_provider_foods = None
    EXPIRY_RESCUE_AGENT_AVAILABLE = False


# ============================================================
# PHASE 3.6 - MULTI-AGENT WORKFLOW
# ============================================================

try:
    from workflow_agent import (
        run_multi_agent_workflow,
        run_provider_workflow_scan,
    )
    MULTI_AGENT_WORKFLOW_AVAILABLE = True
except Exception as e:
    print("MULTI-AGENT WORKFLOW IMPORT ERROR:", e)
    run_multi_agent_workflow = None
    run_provider_workflow_scan = None
    MULTI_AGENT_WORKFLOW_AVAILABLE = False


# ============================================================
# PHASE 3.7 - AGENT DASHBOARD
# ============================================================

try:
    from agent_dashboard import get_agent_dashboard
    AGENT_DASHBOARD_AVAILABLE = True
except Exception as e:
    print("AGENT DASHBOARD IMPORT ERROR:", e)
    get_agent_dashboard = None
    AGENT_DASHBOARD_AVAILABLE = False


# ============================================================
# APP CONFIGURATION
# ============================================================

app = FastAPI(
    title="FoodLoop AI",
    description="AI-powered food redistribution platform",
    version="1.0.0"
)

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "https://annasetuai.co.in").strip().rstrip("/")


# ============================================================
# DIRECTORIES & STATIC FILES
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
UPLOADS_DIR = STATIC_DIR / "uploads"

STATIC_DIR.mkdir(parents=True, exist_ok=True)
TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


# ============================================================
# SESSION SECRET
# ============================================================

SESSION_SECRET = os.getenv("SESSION_SECRET", "").strip()
if not SESSION_SECRET:
    SESSION_SECRET = secrets.token_urlsafe(48)
    print("WARNING: SESSION_SECRET is not set. A temporary session secret was generated.")
    print("Set SESSION_SECRET in .env so sessions survive application restarts.")

try:
    SESSION_MAX_AGE = int(
        os.getenv("SESSION_MAX_AGE", str(60 * 60 * 24 * 7))
    )
except ValueError:
    SESSION_MAX_AGE = 60 * 60 * 24 * 7

if SESSION_MAX_AGE < 300:
    SESSION_MAX_AGE = 300

SESSION_HTTPS_ONLY = os.getenv(
    "SESSION_HTTPS_ONLY",
    "false"
).strip().lower() in {"1", "true", "yes", "on"}

app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    max_age=SESSION_MAX_AGE,
    same_site="lax",
    https_only=SESSION_HTTPS_ONLY,
    path="/"
)


# ============================================================
# SECURITY STEP 2.6 - CSRF / ABUSE / SECURITY HEADERS
# ============================================================

CSRF_PROTECTED_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

RATE_LIMIT_WINDOW = 60
RATE_LIMIT_RULES = {
    "/login": (10, 60),
    "/register": (10, 60),
    "/verify-otp": (15, 60),
    "/resend-otp": (6, 60),
    "/post-food": (20, 60),
    "/api/request-food": (20, 60),
    "/request-food": (20, 60),
    "/food-request/": (30, 60),
    "/food/": (30, 60),
    "/receiver-location": (60, 60),
    "/notifications/": (60, 60),
    "/api/nearby-care-centers": (30, 60),
    "/api/geocode-area": (30, 60),
    "/api/ai-receiver-matches": (30, 60),
    "/api/ai-notify-receivers": (20, 60),
    "/api/ai-expiry-rescue": (20, 60),
    "/api/ai-expiry-rescue-scan": (10, 60),
    "/api/ai-multi-agent-workflow": (10, 60),
    "/api/ai-multi-agent-workflow-scan": (5, 60),
}

_rate_limit_lock = threading.Lock()
_rate_limit_buckets = {}


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").strip()
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return first_ip
    client = request.client
    return client.host if client else "unknown"


def _rate_limit_rule(path: str):
    if path in RATE_LIMIT_RULES:
        return RATE_LIMIT_RULES[path]

    for prefix, rule in RATE_LIMIT_RULES.items():
        if prefix.endswith("/") and path.startswith(prefix):
            return rule

    return None


def _is_rate_limited(request: Request) -> bool:
    rule = _rate_limit_rule(request.url.path)
    if not rule:
        return False

    limit, window = rule
    key = (_client_ip(request), request.method, request.url.path)
    now = time.time()

    with _rate_limit_lock:
        timestamps = _rate_limit_buckets.get(key, [])
        cutoff = now - window
        timestamps = [ts for ts in timestamps if ts > cutoff]

        if len(timestamps) >= limit:
            _rate_limit_buckets[key] = timestamps
            return True

        timestamps.append(now)
        _rate_limit_buckets[key] = timestamps

        if len(_rate_limit_buckets) > 5000:
            stale_cutoff = now - window
            stale_keys = [
                bucket_key
                for bucket_key, bucket_values in _rate_limit_buckets.items()
                if not bucket_values or bucket_values[-1] <= stale_cutoff
            ]
            for stale_key in stale_keys[:1000]:
                _rate_limit_buckets.pop(stale_key, None)

    return False


def _same_origin_request(request: Request) -> bool:
    host = request.headers.get("host", "").split(":")[0].lower()
    if not host:
        return False

    origin = request.headers.get("origin")
    if origin:
        try:
            parsed = urlparse(origin)
            origin_host = (parsed.hostname or "").lower()
            return origin_host == host
        except Exception:
            return False

    referer = request.headers.get("referer")
    if referer:
        try:
            parsed = urlparse(referer)
            referer_host = (parsed.hostname or "").lower()
            return referer_host == host
        except Exception:
            return False

    return True


@app.middleware("http")
async def security_step_2_6_middleware(request: Request, call_next):
    if request.method in CSRF_PROTECTED_METHODS:
        if not _same_origin_request(request):
            return JSONResponse(
                status_code=403,
                content={
                    "success": False,
                    "message": "Cross-site request blocked."
                }
            )

    if _is_rate_limited(request):
        response = JSONResponse(
            status_code=429,
            content={
                "success": False,
                "message": "Too many requests. Please try again later."
            }
        )
        response.headers["Retry-After"] = str(RATE_LIMIT_WINDOW)
        return response

    response = await call_next(request)

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(self)"
    response.headers["Cache-Control"] = (
        "no-store" if request.url.path in {
            "/login",
            "/register",
            "/verify-otp",
            "/resend-otp",
            "/logout",
            "/api/me"
        } else response.headers.get("Cache-Control", "no-cache")
    )

    return response


# ============================================================
# DATABASE INITIALIZATION & AUXILIARY TABLES (PHOTOS + GMAIL ORDERS)
# ============================================================

def _ensure_auxiliary_tables():
    conn = database.get_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS food_photos (
                food_id INTEGER PRIMARY KEY,
                photo_url TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS gmail_order_acceptances (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                food_id INTEGER NOT NULL,
                provider_id INTEGER,
                receiver_id INTEGER,
                receiver_name TEXT NOT NULL,
                receiver_email TEXT NOT NULL,
                receiver_contact TEXT DEFAULT '',
                food_name TEXT DEFAULT '',
                accepted_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
    except Exception as exc:
        print("AUXILIARY TABLE INIT ERROR:", exc)
    finally:
        conn.close()


try:
    database.create_tables()
    _ensure_auxiliary_tables()
except Exception as e:
    print("DATABASE INITIALIZATION ERROR:", e)


def _save_food_photo_record(food_id: int, photo_url: str):
    if not food_id or not photo_url:
        return
    _ensure_auxiliary_tables()
    conn = database.get_connection()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO food_photos (food_id, photo_url, created_at)
            VALUES (?, ?, ?)
            """,
            (int(food_id), photo_url, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        )
        conn.commit()
    except Exception as exc:
        print("SAVE FOOD PHOTO RECORD ERROR:", exc)
    finally:
        conn.close()


def _get_food_photo_url(food_id: int) -> str:
    if not food_id:
        return ""
    _ensure_auxiliary_tables()
    conn = database.get_connection()
    try:
        row = conn.execute(
            "SELECT photo_url FROM food_photos WHERE food_id=? LIMIT 1",
            (int(food_id),)
        ).fetchone()
        return str(row["photo_url"]) if row and row["photo_url"] else ""
    except Exception:
        return ""
    finally:
        conn.close()


# ============================================================
# UI ENHANCEMENTS INJECTED INTO HTML PAGES
# (Navbar Alignment, Show Password, Strict Validation, Dual Login,
#  50 km Live Care Map, Food Photo Camera Uploader, & Gmail Accepted Orders)
# ============================================================

UI_ENHANCEMENTS_SNIPPET = r"""
<style id="annasetu-ui-enhancements-css">
  /* 1. Clean Single-Row Navbar Order & Mobile Alignment */
  nav, .navbar, header nav, .top-nav {
    display: flex !important;
    align-items: center !important;
    justify-content: space-between !important;
    flex-wrap: nowrap !important;
    gap: 10px !important;
    padding-left: 14px !important;
    padding-right: 14px !important;
  }
  nav > a:first-child,
  .navbar > a:first-child,
  .navbar-brand,
  .brand,
  .logo {
    display: inline-flex !important;
    align-items: center !important;
    gap: 6px !important;
    white-space: nowrap !important;
    flex-shrink: 0 !important;
    font-weight: 700 !important;
    line-height: 1.2 !important;
  }
  nav .nav-links,
  .navbar .nav-links,
  nav ul,
  .navbar ul,
  nav > div:last-child,
  .navbar > div:last-child {
    display: flex !important;
    align-items: center !important;
    justify-content: flex-end !important;
    flex-wrap: nowrap !important;
    gap: 10px !important;
    margin-left: auto !important;
  }
  nav a,
  .navbar a,
  nav button,
  .navbar button {
    white-space: nowrap !important;
    flex-shrink: 0 !important;
  }
  @media (max-width: 640px) {
    nav, .navbar, header nav, .top-nav {
      padding: 10px 10px !important;
      gap: 6px !important;
    }
    nav > a:first-child,
    .navbar > a:first-child,
    .navbar-brand,
    .brand,
    .logo {
      font-size: 15px !important;
    }
    nav .nav-links,
    .navbar .nav-links,
    nav ul,
    .navbar ul,
    nav > div:last-child,
    .navbar > div:last-child {
      gap: 8px !important;
    }
    nav a,
    .navbar a,
    nav button,
    .navbar button {
      font-size: 12.5px !important;
      padding-left: 6px !important;
      padding-right: 6px !important;
    }
  }

  /* 2. Show Password Button */
  .annasetu-pw-wrap {
    position: relative !important;
    display: flex !important;
    align-items: center !important;
    width: 100% !important;
  }
  .annasetu-pw-wrap input {
    padding-right: 68px !important;
    width: 100% !important;
  }
  .annasetu-pw-toggle {
    position: absolute !important;
    right: 10px !important;
    top: 50% !important;
    transform: translateY(-50%) !important;
    background: #ecfdf5 !important;
    color: #065f46 !important;
    border: 1px solid #a7f3d0 !important;
    border-radius: 6px !important;
    padding: 4px 9px !important;
    font-size: 12px !important;
    font-weight: 600 !important;
    cursor: pointer !important;
    z-index: 5 !important;
    line-height: 1.2 !important;
  }
  .annasetu-pw-toggle:hover {
    background: #d1fae5 !important;
  }

  /* 3. Inline Validation Hint */
  .annasetu-field-error {
    color: #b91c1c;
    font-size: 12.5px;
    font-weight: 500;
    margin-top: 4px;
    display: none;
  }

  /* 4. Dual Login Buttons (Provider / Receiver) & Error Alert */
  .annasetu-login-alert {
    background: #fef2f2;
    border: 1px solid #fecaca;
    color: #b91c1c;
    border-radius: 10px;
    padding: 10px 12px;
    font-size: 13px;
    font-weight: 500;
    margin-bottom: 14px;
    line-height: 1.45;
    text-align: left;
  }
  .annasetu-login-role-group {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
    margin-top: 14px;
    width: 100%;
  }
  .annasetu-login-role-btn {
    border: none;
    border-radius: 10px;
    padding: 11px 10px;
    font-size: 13.5px;
    font-weight: 700;
    color: #ffffff;
    cursor: pointer;
    transition: opacity 0.15s ease, transform 0.1s ease;
    width: 100%;
  }
  .annasetu-login-role-btn:hover {
    opacity: 0.92;
  }
  .annasetu-login-role-btn:active {
    transform: scale(0.98);
  }
  .annasetu-login-role-btn.provider {
    background: #16a34a;
  }
  .annasetu-login-role-btn.receiver {
    background: #0f766e;
  }
  @media (max-width: 420px) {
    .annasetu-login-role-group {
      grid-template-columns: 1fr;
    }
  }

  /* 5. Food Photo Uploader Box */
  .annasetu-photo-box {
    border: 1.5px dashed #10b981;
    background: #f0fdf4;
    border-radius: 12px;
    padding: 12px 14px;
    margin: 12px 0;
  }
  .annasetu-photo-box label {
    display: block;
    font-weight: 700;
    color: #065f46;
    font-size: 13.5px;
    margin-bottom: 6px;
  }
  .annasetu-photo-btns {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
  .annasetu-photo-btn {
    background: #059669;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 8px 13px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
  }
  .annasetu-photo-btn.secondary {
    background: #ffffff;
    color: #065f46;
    border: 1px solid #6ee7b7;
  }
  #annasetu-photo-preview-wrap {
    display: none;
    margin-top: 10px;
    position: relative;
  }
  #annasetu-photo-preview {
    width: 100%;
    max-height: 220px;
    object-fit: cover;
    border-radius: 10px;
    border: 1px solid #a7f3d0;
    display: block;
  }
  #annasetu-photo-status {
    font-size: 12px;
    color: #047857;
    margin-top: 6px;
    font-weight: 500;
  }

  /* 6. Provider Dashboard - Gmail Accepted Orders Card */
  #annasetu-gmail-orders-card {
    max-width: 1100px;
    margin: 14px auto;
    padding: 0 14px;
  }
  .annasetu-gmail-orders-inner {
    background: #ffffff;
    border: 1px solid #a7f3d0;
    border-left: 5px solid #059669;
    border-radius: 14px;
    padding: 16px 18px;
    box-shadow: 0 6px 18px rgba(6, 95, 70, 0.08);
  }
  .annasetu-gmail-orders-inner h3 {
    margin: 0 0 6px 0;
    font-size: 16px;
    color: #065f46;
  }
  .annasetu-gmail-order-list {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(270px, 1fr));
    gap: 10px;
    margin-top: 10px;
  }
  .annasetu-gmail-order-item {
    background: #f0fdf4;
    border: 1px solid #bbf7d0;
    border-radius: 10px;
    padding: 11px 13px;
    font-size: 13px;
    color: #0f172a;
    line-height: 1.45;
  }
  .annasetu-gmail-badge {
    display: inline-block;
    background: #059669;
    color: #ffffff;
    font-size: 11px;
    font-weight: 700;
    padding: 2px 8px;
    border-radius: 999px;
    margin-bottom: 5px;
  }

  /* 7. Nearby NGOs, Anganwadi, Orphanages & Old Age Homes Live Map Panel */
  #annasetu-care-launcher {
    max-width: 1100px;
    margin: 14px auto;
    padding: 0 14px;
  }
  .annasetu-care-banner {
    background: linear-gradient(135deg, #065f46 0%, #047857 100%);
    color: #ffffff;
    border-radius: 14px;
    padding: 14px 18px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 12px;
    box-shadow: 0 8px 20px rgba(6, 95, 70, 0.16);
  }
  .annasetu-care-banner-text h3 {
    margin: 0 0 4px 0;
    font-size: 16px;
    font-weight: 700;
    color: #ffffff;
  }
  .annasetu-care-banner-text p {
    margin: 0;
    font-size: 13px;
    color: #d1fae5;
  }
  .annasetu-care-open-btn {
    background: #ffffff;
    color: #065f46;
    border: none;
    border-radius: 10px;
    padding: 10px 16px;
    font-size: 13.5px;
    font-weight: 700;
    cursor: pointer;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.12);
  }
  .annasetu-care-open-btn:hover {
    background: #ecfdf5;
  }
  #annasetu-care-panel {
    display: none;
    margin-top: 14px;
    background: #ffffff;
    border: 1px solid #d1fae5;
    border-radius: 16px;
    padding: 16px;
    box-shadow: 0 12px 30px rgba(15, 23, 42, 0.08);
    color: #0f172a;
  }
  .annasetu-care-toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 12px;
  }
  .annasetu-live-badge {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: #ecfdf5;
    color: #047857;
    border: 1px solid #a7f3d0;
    padding: 5px 10px;
    border-radius: 999px;
    font-size: 12.5px;
    font-weight: 600;
  }
  .annasetu-live-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #10b981;
  }
  .annasetu-care-controls {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
  .annasetu-care-controls input[type="text"] {
    padding: 7px 11px;
    border-radius: 8px;
    border: 1px solid #cbd5e1;
    background: #ffffff;
    color: #0f172a;
    font-size: 13px;
    min-width: 190px;
  }
  .annasetu-care-controls select,
  .annasetu-care-controls button {
    padding: 7px 12px;
    border-radius: 8px;
    border: 1px solid #cbd5e1;
    background: #f8fafc;
    color: #0f172a;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
  }
  .annasetu-care-controls button.primary {
    background: #059669;
    border-color: #059669;
    color: #ffffff;
  }
  .annasetu-care-filters {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-bottom: 10px;
  }
  .annasetu-filter-pill {
    padding: 6px 12px;
    border-radius: 999px;
    border: 1px solid #cbd5e1;
    background: #f8fafc;
    color: #334155;
    font-size: 12.5px;
    font-weight: 600;
    cursor: pointer;
  }
  .annasetu-filter-pill.active {
    background: #065f46;
    border-color: #065f46;
    color: #ffffff;
  }
  .annasetu-gmaps-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    margin-bottom: 12px;
    font-size: 12px;
    color: #475569;
  }
  .annasetu-gmaps-bar a {
    text-decoration: none;
    padding: 4px 10px;
    border-radius: 6px;
    background: #eff6ff;
    border: 1px solid #bfdbfe;
    color: #1d4ed8;
    font-weight: 600;
  }
  #annasetu-care-map {
    width: 100%;
    height: 340px;
    border-radius: 12px;
    border: 1px solid #cbd5e1;
    margin-bottom: 14px;
    z-index: 1;
  }
  #annasetu-care-status {
    font-size: 13px;
    color: #475569;
    margin-bottom: 10px;
    font-weight: 500;
  }
  .annasetu-care-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
    gap: 12px;
    max-height: 440px;
    overflow-y: auto;
    padding-right: 4px;
  }
  .annasetu-care-card {
    border: 1px solid #e2e8f0;
    border-radius: 12px;
    padding: 12px 14px;
    background: #f8fafc;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 8px;
  }
  .annasetu-care-cat {
    display: inline-block;
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    padding: 3px 8px;
    border-radius: 999px;
    background: #d1fae5;
    color: #065f46;
    margin-bottom: 4px;
  }
  .annasetu-care-card h4 {
    margin: 0;
    font-size: 15px;
    color: #0f172a;
  }
  .annasetu-care-meta {
    font-size: 12.5px;
    color: #475569;
    line-height: 1.45;
  }
  .annasetu-care-actions {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    margin-top: 4px;
  }
  .annasetu-care-actions a {
    text-decoration: none;
    font-size: 12.5px;
    font-weight: 600;
    padding: 6px 10px;
    border-radius: 8px;
    background: #059669;
    color: #ffffff;
  }
  .annasetu-care-actions a.secondary {
    background: #e2e8f0;
    color: #0f172a;
  }
</style>

<script id="annasetu-ui-enhancements-js">
(function () {
  function isValidWorkingGmail(raw) {
    const email = String(raw || "").trim().toLowerCase();
    const parts = email.split("@");
    if (parts.length !== 2) return false;
    const local = parts[0];
    const domain = parts[1];
    if (domain !== "gmail.com" && domain !== "googlemail.com") return false;
    if (!/^[a-z0-9](?:[a-z0-9.]*[a-z0-9])?$/.test(local)) return false;
    if (local.includes("..")) return false;
    const stripped = local.replace(/\./g, "");
    if (stripped.length < 6 || stripped.length > 30) return false;
    if (/^\d+$/.test(stripped)) return false;
    if (new Set(stripped).size === 1) return false;
    return true;
  }

  function isValidIndianMobile(raw) {
    const text = String(raw || "").trim();
    if (!/^[+0-9()\s.-]+$/.test(text)) return false;
    const digits = text.replace(/\D/g, "");
    let ten = "";
    if (digits.length === 10) ten = digits;
    else if (digits.length === 11 && digits.startsWith("0")) ten = digits.slice(1);
    else if (digits.length === 12 && digits.startsWith("91")) ten = digits.slice(2);
    else return false;

    if (!/^[6-9]\d{9}$/.test(ten)) return false;
    if (new Set(ten).size <= 2) return false;
    if (ten.slice(0, 5) === ten.slice(5)) return false;
    const blocked = new Set([
      "6789012345",
      "7654321098",
      "8765432109",
      "9876543210",
      "9876543219",
      "9123456789"
    ]);
    if (blocked.has(ten)) return false;
    return true;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function haversineKm(lat1, lon1, lat2, lon2) {
    const R = 6371;
    const dLat = ((lat2 - lat1) * Math.PI) / 180;
    const dLon = ((lon2 - lon1) * Math.PI) / 180;
    const a =
      Math.sin(dLat / 2) * Math.sin(dLat / 2) +
      Math.cos((lat1 * Math.PI) / 180) *
        Math.cos((lat2 * Math.PI) / 180) *
        Math.sin(dLon / 2) *
        Math.sin(dLon / 2);
    return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  }

  function attachHint(input) {
    let hint = input.parentElement && input.parentElement.querySelector(".annasetu-field-error");
    if (!hint) {
      hint = document.createElement("div");
      hint.className = "annasetu-field-error";
      input.insertAdjacentElement("afterend", hint);
    }
    return hint;
  }

  function initShowPassword() {
    document.querySelectorAll('input[type="password"]').forEach(function (pwInput) {
      if (pwInput.dataset.pwEnhanced === "1") return;
      pwInput.dataset.pwEnhanced = "1";

      const wrap = document.createElement("div");
      wrap.className = "annasetu-pw-wrap";
      pwInput.parentNode.insertBefore(wrap, pwInput);
      wrap.appendChild(pwInput);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "annasetu-pw-toggle";
      btn.textContent = "Show";
      btn.setAttribute("aria-label", "Show or hide password");
      btn.addEventListener("click", function () {
        const showing = pwInput.type === "text";
        pwInput.type = showing ? "password" : "text";
        btn.textContent = showing ? "Show" : "Hide";
      });
      wrap.appendChild(btn);
    });
  }

  function initStrictValidation() {
    document.querySelectorAll('input[type="email"], input[name="email"]').forEach(function (emailInput) {
      if (emailInput.dataset.gmailValidated === "1") return;
      emailInput.dataset.gmailValidated = "1";
      emailInput.setAttribute("placeholder", emailInput.getAttribute("placeholder") || "yourname@gmail.com");
      const hint = attachHint(emailInput);

      function checkEmail() {
        const val = emailInput.value.trim();
        if (!val) {
          emailInput.setCustomValidity("");
          hint.style.display = "none";
          return true;
        }
        if (!isValidWorkingGmail(val)) {
          const msg = "Please enter a valid working @gmail.com address (e.g. name@gmail.com).";
          emailInput.setCustomValidity(msg);
          hint.textContent = msg;
          hint.style.display = "block";
          return false;
        }
        emailInput.setCustomValidity("");
        hint.style.display = "none";
        return true;
      }

      emailInput.addEventListener("input", checkEmail);
      emailInput.addEventListener("blur", checkEmail);
      if (emailInput.form) {
        emailInput.form.addEventListener("submit", function (e) {
          if (!checkEmail()) {
            e.preventDefault();
            emailInput.reportValidity();
          }
        });
      }
    });

    document.querySelectorAll('input[type="tel"], input[name*="contact"], input[name*="phone"]').forEach(function (phoneInput) {
      if (phoneInput.dataset.phoneValidated === "1") return;
      phoneInput.dataset.phoneValidated = "1";
      const hint = attachHint(phoneInput);

      function checkPhone() {
        const val = phoneInput.value.trim();
        if (!val) {
          phoneInput.setCustomValidity("");
          hint.style.display = "none";
          return true;
        }
        if (!isValidIndianMobile(val)) {
          const msg = "Invalid mobile number. Enter a real 10-digit mobile number starting with 6, 7, 8, or 9.";
          phoneInput.setCustomValidity(msg);
          hint.textContent = msg;
          hint.style.display = "block";
          return false;
        }
        phoneInput.setCustomValidity("");
        hint.style.display = "none";
        return true;
      }

      phoneInput.addEventListener("input", checkPhone);
      phoneInput.addEventListener("blur", checkPhone);
      if (phoneInput.form) {
        phoneInput.form.addEventListener("submit", function (e) {
          if (!checkPhone()) {
            e.preventDefault();
            phoneInput.reportValidity();
          }
        });
      }
    });
  }

  function initDualRoleLogin() {
    if (window.location.pathname !== "/login") return;
    const form = document.querySelector('form[action="/login"], form');
    if (!form || form.dataset.dualLoginEnhanced === "1") return;
    form.dataset.dualLoginEnhanced = "1";

    const params = new URLSearchParams(window.location.search);
    const errorMsg = params.get("error");
    if (errorMsg) {
      const alertBox = document.createElement("div");
      alertBox.className = "annasetu-login-alert";
      alertBox.setAttribute("role", "alert");
      alertBox.textContent = errorMsg;
      form.insertAdjacentElement("afterbegin", alertBox);
      if (window.history && window.history.replaceState) {
        window.history.replaceState({}, document.title, "/login");
      }
    }

    const roleInput = document.createElement("input");
    roleInput.type = "hidden";
    roleInput.name = "login_role";
    roleInput.value = "";
    form.appendChild(roleInput);

    const submitBtn = form.querySelector('button[type="submit"], input[type="submit"]');
    if (!submitBtn) return;

    const btnGroup = document.createElement("div");
    btnGroup.className = "annasetu-login-role-group";

    const providerBtn = document.createElement("button");
    providerBtn.type = "submit";
    providerBtn.className = "annasetu-login-role-btn provider";
    providerBtn.textContent = "Login as Provider";
    providerBtn.addEventListener("click", function () {
      roleInput.value = "provider";
    });

    const receiverBtn = document.createElement("button");
    receiverBtn.type = "submit";
    receiverBtn.className = "annasetu-login-role-btn receiver";
    receiverBtn.textContent = "Login as Receiver";
    receiverBtn.addEventListener("click", function () {
      roleInput.value = "receiver";
    });

    btnGroup.appendChild(providerBtn);
    btnGroup.appendChild(receiverBtn);
    submitBtn.replaceWith(btnGroup);
  }

  function compressImageToJpegDataUrl(file, callback) {
    const reader = new FileReader();
    reader.onload = function (ev) {
      const img = new Image();
      img.onload = function () {
        const maxDim = 800;
        let w = img.width;
        let h = img.height;
        if (w > maxDim || h > maxDim) {
          if (w >= h) {
            h = Math.round((h * maxDim) / w);
            w = maxDim;
          } else {
            w = Math.round((w * maxDim) / h);
            h = maxDim;
          }
        }
        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(img, 0, 0, w, h);
        const dataUrl = canvas.toDataURL("image/jpeg", 0.8);
        callback(dataUrl);
      };
      img.src = ev.target.result;
    };
    reader.readAsDataURL(file);
  }

  function initFoodPhotoUploader() {
    const foodNameInput = document.querySelector('input[name="food_name"]');
    if (!foodNameInput || !foodNameInput.form) return;
    const form = foodNameInput.form;
    if (form.dataset.photoEnhanced === "1") return;
    form.dataset.photoEnhanced = "1";

    const hiddenBase64 = document.createElement("input");
    hiddenBase64.type = "hidden";
    hiddenBase64.name = "food_photo_base64";
    hiddenBase64.id = "annasetu-food-photo-base64";
    form.appendChild(hiddenBase64);

    const cameraInput = document.createElement("input");
    cameraInput.type = "file";
    cameraInput.accept = "image/*";
    cameraInput.setAttribute("capture", "environment");
    cameraInput.style.display = "none";

    const galleryInput = document.createElement("input");
    galleryInput.type = "file";
    galleryInput.accept = "image/*";
    galleryInput.style.display = "none";

    const box = document.createElement("div");
    box.className = "annasetu-photo-box";
    box.innerHTML = `
      <label>Food Picture (Sent to Receivers in Gmail)</label>
      <div class="annasetu-photo-btns">
        <button type="button" id="annasetu-take-photo-btn" class="annasetu-photo-btn">Take Picture</button>
        <button type="button" id="annasetu-choose-photo-btn" class="annasetu-photo-btn secondary">Upload Photo</button>
        <button type="button" id="annasetu-clear-photo-btn" class="annasetu-photo-btn secondary" style="display:none;">Remove</button>
      </div>
      <div id="annasetu-photo-preview-wrap">
        <img id="annasetu-photo-preview" alt="Food preview" />
        <div id="annasetu-photo-status"></div>
      </div>
    `;
    box.appendChild(cameraInput);
    box.appendChild(galleryInput);

    const submitBtn = form.querySelector('button[type="submit"], input[type="submit"]');
    if (submitBtn && submitBtn.parentNode) {
      submitBtn.parentNode.insertBefore(box, submitBtn);
    } else {
      form.appendChild(box);
    }

    const takeBtn = document.getElementById("annasetu-take-photo-btn");
    const chooseBtn = document.getElementById("annasetu-choose-photo-btn");
    const clearBtn = document.getElementById("annasetu-clear-photo-btn");
    const previewWrap = document.getElementById("annasetu-photo-preview-wrap");
    const previewImg = document.getElementById("annasetu-photo-preview");
    const statusText = document.getElementById("annasetu-photo-status");

    function handleSelectedFile(file) {
      if (!file) return;
      statusText.textContent = "Preparing photo...";
      previewWrap.style.display = "block";
      compressImageToJpegDataUrl(file, function (dataUrl) {
        hiddenBase64.value = dataUrl;
        window.__annasetuFoodPhotoBase64 = dataUrl;
        previewImg.src = dataUrl;
        clearBtn.style.display = "inline-block";
        statusText.textContent = "Photo attached! Receivers will see this picture in Gmail.";
      });
    }

    takeBtn.addEventListener("click", function () { cameraInput.click(); });
    chooseBtn.addEventListener("click", function () { galleryInput.click(); });
    cameraInput.addEventListener("change", function () {
      if (cameraInput.files && cameraInput.files[0]) handleSelectedFile(cameraInput.files[0]);
    });
    galleryInput.addEventListener("change", function () {
      if (galleryInput.files && galleryInput.files[0]) handleSelectedFile(galleryInput.files[0]);
    });
    clearBtn.addEventListener("click", function () {
      hiddenBase64.value = "";
      window.__annasetuFoodPhotoBase64 = "";
      cameraInput.value = "";
      galleryInput.value = "";
      previewImg.src = "";
      previewWrap.style.display = "none";
      clearBtn.style.display = "none";
    });

    // Ensure JSON fetch requests to /post-food also carry food_photo_base64
    if (!window.__annasetuFetchPatched) {
      window.__annasetuFetchPatched = true;
      const origFetch = window.fetch;
      window.fetch = function (input, init) {
        try {
          const url = typeof input === "string" ? input : (input && input.url) || "";
          if (url.includes("/post-food") && init && typeof init.body === "string" && window.__annasetuFoodPhotoBase64) {
            const parsed = JSON.parse(init.body);
            if (!parsed.food_photo_base64) {
              parsed.food_photo_base64 = window.__annasetuFoodPhotoBase64;
              init = Object.assign({}, init, { body: JSON.stringify(parsed) });
            }
          }
        } catch (e) {}
        return origFetch.apply(this, arguments);
      };
    }
  }

  function initProviderGmailOrdersPanel() {
    const path = window.location.pathname;
    if (!path.includes("provider")) return;
    if (document.getElementById("annasetu-gmail-orders-card")) return;

    fetch("/api/provider/gmail-accepted-orders")
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data || !data.success || !data.orders || !data.orders.length) return;

        const container = document.createElement("section");
        container.id = "annasetu-gmail-orders-card";
        const cardsHtml = data.orders.map(function (o) {
          const photoHtml = o.photo_url
            ? '<img src="' + escapeHtml(o.photo_url) + '" alt="Food" style="width:100%;height:120px;object-fit:cover;border-radius:8px;margin-bottom:8px;" />'
            : "";
          return `
            <div class="annasetu-gmail-order-item">
              ${photoHtml}
              <span class="annasetu-gmail-badge">Accepted via Gmail</span>
              <div><strong>Food:</strong> ${escapeHtml(o.food_name)}</div>
              <div><strong>Accepted By:</strong> ${escapeHtml(o.receiver_name)}</div>
              <div><strong>Receiver Gmail:</strong> <a href="mailto:${escapeHtml(o.receiver_email)}">${escapeHtml(o.receiver_email)}</a></div>
              ${o.receiver_contact ? `<div><strong>Contact:</strong> <a href="tel:${escapeHtml(o.receiver_contact)}">${escapeHtml(o.receiver_contact)}</a></div>` : ""}
              <div style="font-size:11.5px;color:#475569;margin-top:4px;">Accepted at: ${escapeHtml(o.accepted_at)}</div>
            </div>
          `;
        }).join("");

        container.innerHTML = `
          <div class="annasetu-gmail-orders-inner">
            <h3>Orders Accepted via Gmail (${data.orders.length})</h3>
            <p style="margin:0;font-size:13px;color:#475569;">Receivers who clicked <strong>Accept Order</strong> directly from their Gmail notification:</p>
            <div class="annasetu-gmail-order-list">${cardsHtml}</div>
          </div>
        `;

        const careLauncher = document.getElementById("annasetu-care-launcher");
        const nav = document.querySelector("nav, .navbar, header");
        if (careLauncher && careLauncher.parentNode) {
          careLauncher.insertAdjacentElement("afterend", container);
        } else if (nav && nav.parentNode) {
          nav.insertAdjacentElement("afterend", container);
        } else {
          document.body.insertAdjacentElement("afterbegin", container);
        }
      })
      .catch(function () {});
  }

  function loadLeafletAssets(callback) {
    if (window.L) {
      callback();
      return;
    }
    if (!document.getElementById("leaflet-css")) {
      const link = document.createElement("link");
      link.id = "leaflet-css";
      link.rel = "stylesheet";
      link.href = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
      document.head.appendChild(link);
    }
    if (!document.getElementById("leaflet-js")) {
      const script = document.createElement("script");
      script.id = "leaflet-js";
      script.src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
      script.onload = callback;
      document.head.appendChild(script);
    } else {
      const existing = document.getElementById("leaflet-js");
      existing.addEventListener("load", callback);
    }
  }

  function initNearbyCareMap() {
    const path = window.location.pathname;
    const isDashboard =
      path.includes("dashboard") ||
      path.includes("provider") ||
      path.includes("receiver") ||
      path.includes("add-food") ||
      path.includes("available-foods");

    if (!isDashboard || document.getElementById("annasetu-care-launcher")) return;

    const launcher = document.createElement("section");
    launcher.id = "annasetu-care-launcher";
    launcher.innerHTML = `
      <div class="annasetu-care-banner">
        <div class="annasetu-care-banner-text">
          <h3>Nearby NGOs, Anganwadi Centers, Orphanages &amp; Old Age Homes</h3>
          <p>Detect community care centers within 50 km around your live GPS or any searched area with real-time map tracking &amp; details.</p>
        </div>
        <button type="button" id="annasetu-care-toggle-btn" class="annasetu-care-open-btn">
          Open Live Care Map
        </button>
      </div>

      <div id="annasetu-care-panel">
        <div class="annasetu-care-toolbar">
          <span class="annasetu-live-badge">
            <span class="annasetu-live-dot"></span>
            <span id="annasetu-gps-label">Real-Time GPS Ready</span>
          </span>
          <div class="annasetu-care-controls">
            <input type="text" id="annasetu-area-input" placeholder="Enter area/city (e.g. Kukatpally, Vizag)" />
            <button type="button" id="annasetu-area-search-btn" class="primary">Search Area</button>
            <select id="annasetu-care-radius" aria-label="Search radius">
              <option value="5">Within 5 km</option>
              <option value="10">Within 10 km</option>
              <option value="20">Within 20 km</option>
              <option value="30">Within 30 km</option>
              <option value="50" selected>Within 50 km</option>
            </select>
            <button type="button" id="annasetu-refresh-gps-btn">Use Live GPS</button>
            <button type="button" id="annasetu-care-close-btn">Hide Map</button>
          </div>
        </div>

        <div class="annasetu-care-filters" id="annasetu-care-filters">
          <button type="button" class="annasetu-filter-pill active" data-cat="ALL">All Centers</button>
          <button type="button" class="annasetu-filter-pill" data-cat="NGO">NGOs</button>
          <button type="button" class="annasetu-filter-pill" data-cat="Anganwadi">Anganwadi Centers</button>
          <button type="button" class="annasetu-filter-pill" data-cat="Orphanage">Orphanages</button>
          <button type="button" class="annasetu-filter-pill" data-cat="Old Age Home">Old Age Homes</button>
        </div>

        <div class="annasetu-gmaps-bar" id="annasetu-gmaps-bar"></div>
        <div id="annasetu-care-map"></div>
        <div id="annasetu-care-status">Click "Open Live Care Map" to start real-time location detection.</div>
        <div class="annasetu-care-grid" id="annasetu-care-list"></div>
      </div>
    `;

    const nav = document.querySelector("nav, .navbar, header");
    if (nav && nav.parentNode) {
      nav.insertAdjacentElement("afterend", launcher);
    } else {
      document.body.insertAdjacentElement("afterbegin", launcher);
    }

    const panel = document.getElementById("annasetu-care-panel");
    const openBtn = document.getElementById("annasetu-care-toggle-btn");
    const closeBtn = document.getElementById("annasetu-care-close-btn");
    const refreshBtn = document.getElementById("annasetu-refresh-gps-btn");
    const areaInput = document.getElementById("annasetu-area-input");
    const areaSearchBtn = document.getElementById("annasetu-area-search-btn");
    const radiusSelect = document.getElementById("annasetu-care-radius");
    const gpsLabel = document.getElementById("annasetu-gps-label");
    const gmapsBar = document.getElementById("annasetu-gmaps-bar");
    const statusEl = document.getElementById("annasetu-care-status");
    const listEl = document.getElementById("annasetu-care-list");

    let mapInstance = null;
    let userMarker = null;
    let markersLayer = null;
    let watchId = null;
    let currentLat = null;
    let currentLon = null;
    let lastFetchedLat = null;
    let lastFetchedLon = null;
    let cachedPlaces = [];
    let selectedCategory = "ALL";
    let manualAreaMode = false;

    function categoryColor(cat) {
      if (cat === "Anganwadi") return "#d97706";
      if (cat === "Orphanage") return "#7c3aed";
      if (cat === "Old Age Home") return "#db2777";
      return "#059669";
    }

    function updateGoogleMapsShortcuts(lat, lon) {
      const z = "12z";
      gmapsBar.innerHTML =
        "<span>Live Google Maps backup:</span>" +
        '<a target="_blank" rel="noopener" href="https://www.google.com/maps/search/anganwadi+center/@' + lat + "," + lon + "," + z + '">Anganwadi Centers</a>' +
        '<a target="_blank" rel="noopener" href="https://www.google.com/maps/search/orphanage/@' + lat + "," + lon + "," + z + '">Orphanages</a>' +
        '<a target="_blank" rel="noopener" href="https://www.google.com/maps/search/old+age+home/@' + lat + "," + lon + "," + z + '">Old Age Homes</a>' +
        '<a target="_blank" rel="noopener" href="https://www.google.com/maps/search/NGO/@' + lat + "," + lon + "," + z + '">NGOs</a>';
    }

    function setActiveCategory(cat) {
      selectedCategory = cat;
      document.querySelectorAll(".annasetu-filter-pill").forEach(function (p) {
        if ((p.getAttribute("data-cat") || "ALL") === cat) {
          p.classList.add("active");
        } else {
          p.classList.remove("active");
        }
      });
    }

    function renderPlaces() {
      if (!mapInstance || !markersLayer) return;
      markersLayer.clearLayers();

      const filtered = selectedCategory === "ALL"
        ? cachedPlaces
        : cachedPlaces.filter(function (p) { return p.category === selectedCategory; });

      if (!filtered.length) {
        listEl.innerHTML =
          '<div class="annasetu-care-card"><div class="annasetu-care-meta">' +
          'No centers matched this exact filter in this radius. Click <strong>All Centers</strong>, expand to 50 km, or use the Live Google Maps backup links above.' +
          "</div></div>";
        return;
      }

      listEl.innerHTML = filtered.map(function (place) {
        const marker = window.L.circleMarker([place.latitude, place.longitude], {
          radius: 9,
          fillColor: categoryColor(place.category),
          color: "#ffffff",
          weight: 2,
          opacity: 1,
          fillOpacity: 0.92
        }).addTo(markersLayer);

        marker.bindPopup(
          "<strong>" + escapeHtml(place.name) + "</strong><br/>" +
          "Category: " + escapeHtml(place.category) + "<br/>" +
          "Distance: " + escapeHtml(place.distance_km) + " km<br/>" +
          (place.address ? escapeHtml(place.address) + "<br/>" : "") +
          (place.phone ? "Phone: " + escapeHtml(place.phone) + "<br/>" : "") +
          '<a href="' + escapeHtml(place.directions_url) + '" target="_blank" rel="noopener">Get Directions</a>'
        );

        const phoneBtn = place.phone
          ? '<a class="secondary" href="tel:' + escapeHtml(place.phone) + '">Call: ' + escapeHtml(place.phone) + "</a>"
          : "";

        return `
          <div class="annasetu-care-card">
            <div>
              <span class="annasetu-care-cat">${escapeHtml(place.category)} • ${escapeHtml(place.distance_km)} km</span>
              <h4>${escapeHtml(place.name)}</h4>
              <div class="annasetu-care-meta">
                <div><strong>Address:</strong> ${escapeHtml(place.address || "Verified locality pin (tap Directions)")}</div>
                ${place.phone ? `<div><strong>Contact:</strong> ${escapeHtml(place.phone)}</div>` : ""}
                ${place.opening_hours ? `<div><strong>Hours:</strong> ${escapeHtml(place.opening_hours)}</div>` : ""}
                <div><strong>Coordinates:</strong> ${Number(place.latitude).toFixed(5)}, ${Number(place.longitude).toFixed(5)}</div>
              </div>
            </div>
            <div class="annasetu-care-actions">
              <a href="${escapeHtml(place.directions_url)}" target="_blank" rel="noopener">Directions</a>
              ${phoneBtn}
            </div>
          </div>
        `;
      }).join("");
    }

    async function fetchBrowserPhotonCenters(lat, lon, radiusKm) {
      const queries = [
        { q: "anganwadi", cat: "Anganwadi" },
        { q: "orphanage", cat: "Orphanage" },
        { q: "old age home", cat: "Old Age Home" },
        { q: "NGO", cat: "NGO" },
        { q: "ashram", cat: "Orphanage" },
        { q: "charitable trust", cat: "NGO" }
      ];
      const found = [];
      await Promise.all(
        queries.map(async function (item) {
          try {
            const url =
              "https://photon.komoot.io/api/?q=" + encodeURIComponent(item.q) +
              "&lat=" + encodeURIComponent(lat) +
              "&lon=" + encodeURIComponent(lon) +
              "&limit=15";
            const resp = await fetch(url);
            if (!resp.ok) return;
            const json = await resp.json();
            (json.features || []).forEach(function (f) {
              const coords = f.geometry && f.geometry.coordinates;
              const props = f.properties || {};
              if (!coords || coords.length < 2) return;
              const pLon = Number(coords[0]);
              const pLat = Number(coords[1]);
              const dist = haversineKm(lat, lon, pLat, pLon);
              if (!Number.isFinite(dist) || dist > radiusKm) return;
              const name = props.name || props.street || "";
              if (!name) return;
              const addrParts = [props.street, props.district, props.locality, props.city, props.state, props.postcode].filter(Boolean);
              const lower = (name + " " + (props.osm_value || "")).toLowerCase();
              let cat = item.cat;
              if (lower.includes("anganwadi") || lower.includes("balwadi")) cat = "Anganwadi";
              else if (lower.includes("orphan") || lower.includes("balashram") || lower.includes("children")) cat = "Orphanage";
              else if (lower.includes("old age") || lower.includes("vridh") || lower.includes("elder") || lower.includes("senior")) cat = "Old Age Home";
              else if (lower.includes("ngo") || lower.includes("trust") || lower.includes("foundation") || lower.includes("seva")) cat = "NGO";

              found.push({
                name: name,
                category: cat,
                distance_km: Number(dist.toFixed(2)),
                address: addrParts.join(", "),
                phone: "",
                opening_hours: "",
                latitude: pLat,
                longitude: pLon,
                directions_url: "https://www.google.com/maps/dir/?api=1&destination=" + pLat + "," + pLon
              });
            });
          } catch (e) {}
        })
      );
      return found;
    }

    async function fetchNearbyCenters(lat, lon) {
      const radiusKm = Number(radiusSelect.value || "50");
      updateGoogleMapsShortcuts(lat, lon);
      statusEl.textContent = "Scanning nearby NGOs, Anganwadi centers, orphanages, and old age homes within " + radiusKm + " km...";

      const merged = [];
      const seen = new Set();

      function pushPlace(p) {
        if (!p || !p.name) return;
        const key = p.name.toLowerCase().trim() + "|" + Number(p.latitude).toFixed(3) + "|" + Number(p.longitude).toFixed(3);
        if (seen.has(key)) return;
        seen.add(key);
        merged.push(p);
      }

      const [serverResult, browserPhotonResult] = await Promise.all([
        fetch(
          "/api/nearby-care-centers?latitude=" + encodeURIComponent(lat) +
          "&longitude=" + encodeURIComponent(lon) +
          "&radius_km=" + encodeURIComponent(radiusKm)
        )
          .then(function (r) { return r.json(); })
          .catch(function () { return { success: false, places: [] }; }),
        fetchBrowserPhotonCenters(lat, lon, radiusKm).catch(function () { return []; })
      ]);

      (serverResult.places || []).forEach(pushPlace);
      (browserPhotonResult || []).forEach(pushPlace);

      merged.sort(function (a, b) { return a.distance_km - b.distance_km; });
      cachedPlaces = merged;
      lastFetchedLat = lat;
      lastFetchedLon = lon;
      setActiveCategory("ALL");
      statusEl.textContent = "Showing " + cachedPlaces.length + " nearby care centers within " + radiusKm + " km.";
      renderPlaces();
    }

    function updateUserPosition(lat, lon, labelText, forceFetch, recenter) {
      currentLat = lat;
      currentLon = lon;
      gpsLabel.textContent = labelText || ("Live GPS: " + lat.toFixed(4) + ", " + lon.toFixed(4));

      if (!mapInstance) {
        mapInstance = window.L.map("annasetu-care-map").setView([lat, lon], 11);
        window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
          maxZoom: 19,
          attribution: "&copy; OpenStreetMap contributors"
        }).addTo(mapInstance);
        markersLayer = window.L.layerGroup().addTo(mapInstance);
      }

      if (!userMarker) {
        userMarker = window.L.circleMarker([lat, lon], {
          radius: 10,
          fillColor: "#2563eb",
          color: "#ffffff",
          weight: 3,
          opacity: 1,
          fillOpacity: 1
        }).addTo(mapInstance).bindPopup("<strong>Selected / Live Location</strong>");
        mapInstance.setView([lat, lon], 11);
      } else {
        userMarker.setLatLng([lat, lon]);
        if (recenter) {
          mapInstance.setView([lat, lon], 11);
        }
      }

      const movedEnough =
        forceFetch ||
        lastFetchedLat === null ||
        Math.abs(lat - lastFetchedLat) > 0.003 ||
        Math.abs(lon - lastFetchedLon) > 0.003;

      if (movedEnough) {
        fetchNearbyCenters(lat, lon);
      }
    }

    async function searchByAreaName() {
      const query = (areaInput.value || "").trim();
      if (!query) {
        areaInput.focus();
        return;
      }
      manualAreaMode = true;
      statusEl.textContent = 'Locating "' + query + '"...';
      loadLeafletAssets(async function () {
        setTimeout(function () {
          if (mapInstance) mapInstance.invalidateSize();
        }, 120);

        try {
          const pRes = await fetch("https://photon.komoot.io/api/?q=" + encodeURIComponent(query + ", India") + "&limit=1");
          if (pRes.ok) {
            const pJson = await pRes.json();
            if (pJson.features && pJson.features.length > 0) {
              const f = pJson.features[0];
              const pLon = Number(f.geometry.coordinates[0]);
              const pLat = Number(f.geometry.coordinates[1]);
              const pr = f.properties || {};
              const label = [pr.name, pr.city || pr.district, pr.state].filter(Boolean).join(", ") || query;
              updateUserPosition(pLat, pLon, "Area: " + label, true, true);
              return;
            }
          }
        } catch (e) {}

        try {
          const res = await fetch("/api/geocode-area?q=" + encodeURIComponent(query));
          const data = await res.json();
          if (!data.success) {
            statusEl.textContent = data.message || "Area not found. Try adding city name (e.g. Kukatpally, Hyderabad).";
            return;
          }
          updateUserPosition(data.latitude, data.longitude, "Area: " + data.display_name, true, true);
        } catch (err) {
          statusEl.textContent = "Unable to search that area right now. Please try again.";
        }
      });
    }

    function startRealtimeTracking(forceFetch) {
      manualAreaMode = false;
      loadLeafletAssets(function () {
        setTimeout(function () {
          if (mapInstance) mapInstance.invalidateSize();
        }, 120);

        if (!navigator.geolocation) {
          updateUserPosition(17.3850, 78.4867, "Showing Hyderabad Area (Type your area above)", true, true);
          return;
        }

        gpsLabel.textContent = "Detecting live GPS...";
        navigator.geolocation.getCurrentPosition(
          function (pos) {
            updateUserPosition(
              pos.coords.latitude,
              pos.coords.longitude,
              "Live GPS ON (" + pos.coords.latitude.toFixed(4) + ", " + pos.coords.longitude.toFixed(4) + ")",
              Boolean(forceFetch),
              true
            );
          },
          function () {
            updateUserPosition(
              17.3850,
              78.4867,
              "GPS Blocked — Showing Hyderabad (or type your city above)",
              true,
              true
            );
          },
          { enableHighAccuracy: true, timeout: 10000, maximumAge: 5000 }
        );

        if (watchId === null) {
          watchId = navigator.geolocation.watchPosition(
            function (pos) {
              if (manualAreaMode) return;
              updateUserPosition(
                pos.coords.latitude,
                pos.coords.longitude,
                "Live GPS ON (" + pos.coords.latitude.toFixed(4) + ", " + pos.coords.longitude.toFixed(4) + ")",
                false,
                false
              );
            },
            function () {},
            { enableHighAccuracy: true, maximumAge: 5000 }
          );
        }
      });
    }

    openBtn.addEventListener("click", function () {
      const isHidden = panel.style.display === "none" || !panel.style.display;
      panel.style.display = isHidden ? "block" : "none";
      openBtn.textContent = isHidden ? "Hide Live Care Map" : "Open Live Care Map";
      if (isHidden) {
        startRealtimeTracking(true);
      }
    });

    closeBtn.addEventListener("click", function () {
      panel.style.display = "none";
      openBtn.textContent = "Open Live Care Map";
    });

    refreshBtn.addEventListener("click", function () {
      startRealtimeTracking(true);
    });

    areaSearchBtn.addEventListener("click", searchByAreaName);
    areaInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        searchByAreaName();
      }
    });

    radiusSelect.addEventListener("change", function () {
      if (currentLat !== null && currentLon !== null) {
        fetchNearbyCenters(currentLat, currentLon);
      } else {
        startRealtimeTracking(true);
      }
    });

    document.querySelectorAll(".annasetu-filter-pill").forEach(function (pill) {
      pill.addEventListener("click", function () {
        setActiveCategory(pill.getAttribute("data-cat") || "ALL");
        renderPlaces();
      });
    });
  }

  function bootEnhancements() {
    initShowPassword();
    initStrictValidation();
    initDualRoleLogin();
    initFoodPhotoUploader();
    initNearbyCareMap();
    initProviderGmailOrdersPanel();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootEnhancements);
  } else {
    bootEnhancements();
  }
})();
</script>
"""


# ============================================================
# TEMPLATE HELPER
# ============================================================

def find_template(candidates):
    for template_name in candidates:
        template_path = TEMPLATES_DIR / template_name
        if template_path.exists():
            return template_name
    return None


def render_page(
    request: Request,
    candidates,
    context=None,
    status_code: int = 200
):
    if context is None:
        context = {}

    template_name = find_template(candidates)

    if template_name is None:
        return HTMLResponse(
            content=(
                "Template not found. "
                "Expected one of: "
                + ", ".join(candidates)
            ),
            status_code=500
        )

    rendered = templates.TemplateResponse(
        request=request,
        name=template_name,
        context=context,
        status_code=status_code
    )

    try:
        rendered_html = rendered.body.decode("utf-8")
        if "</body>" in rendered_html:
            rendered_html = rendered_html.replace("</body>", f"{UI_ENHANCEMENTS_SNIPPET}\n</body>", 1)
        else:
            rendered_html = f"{rendered_html}\n{UI_ENHANCEMENTS_SNIPPET}"
        return HTMLResponse(content=rendered_html, status_code=status_code)
    except Exception:
        return rendered


# ============================================================
# PASSWORD, OTP, SIGNED ORDER TOKENS & RECEIVER EMAIL ALERTS
# ============================================================

PASSWORD_ITERATIONS = 310000
OTP_EXPIRY_SECONDS = 600  # 10 minutes
OTP_MAX_ATTEMPTS = 5
ORDER_TOKEN_TTL_SECONDS = 86400  # 24 hours


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    password_hash = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PASSWORD_ITERATIONS
    ).hex()
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt}${password_hash}"


def verify_password(password: str, stored_password: str) -> bool:
    try:
        parts = str(stored_password).split("$")
        if len(parts) == 4 and parts[0] == "pbkdf2_sha256":
            _, iterations_text, salt, stored_hash = parts
            iterations = int(iterations_text)
        elif len(parts) == 2:
            salt, stored_hash = parts
            iterations = 100000
        else:
            return False

        if iterations <= 0 or iterations > 1000000:
            return False

        password_hash = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            iterations
        ).hex()

        return secrets.compare_digest(password_hash, stored_hash)
    except Exception:
        return False


def password_needs_rehash(stored_password: str) -> bool:
    try:
        parts = str(stored_password).split("$")
        if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
            return True
        return int(parts[1]) < PASSWORD_ITERATIONS
    except Exception:
        return True


def generate_otp_code() -> str:
    return f"{secrets.randbelow(1000000):06d}"


def hash_otp_code(otp_code: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{otp_code}".encode("utf-8")).hexdigest()


def _format_display_datetime(raw_value: str) -> str:
    val = str(raw_value or "").strip()
    if not val:
        return "Not specified"
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(val, fmt)
            return dt.strftime("%d %b %Y, %I:%M %p")
        except ValueError:
            continue
    return val


def _create_accept_order_token(food_id: int, receiver_email: str, receiver_name: str) -> str:
    payload_obj = {
        "food_id": int(food_id),
        "email": str(receiver_email).strip().lower(),
        "name": str(receiver_name).strip(),
        "exp": int(time.time()) + ORDER_TOKEN_TTL_SECONDS,
    }
    payload_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_bytes).decode("ascii").rstrip("=")
    sig = hmac.new(
        SESSION_SECRET.encode("utf-8"),
        payload_b64.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()
    return f"{payload_b64}.{sig}"


def _verify_accept_order_token(token: str):
    try:
        parts = str(token or "").strip().split(".")
        if len(parts) != 2:
            return None
        payload_b64, sig = parts
        expected_sig = hmac.new(
            SESSION_SECRET.encode("utf-8"),
            payload_b64.encode("utf-8"),
            hashlib.sha256
        ).hexdigest()
        if not secrets.compare_digest(sig, expected_sig):
            return None
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if int(time.time()) > int(payload.get("exp", 0)):
            return None
        return payload
    except Exception:
        return None


def send_resend_otp_email(to_email: str, user_name: str, otp_code: str) -> tuple[bool, str]:
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    sender_email = os.getenv("RESEND_SENDER_EMAIL", "Annasetu AI <noreply@annasetuai.co.in>").strip()

    if not api_key:
        return False, "Email verification service is not configured (missing RESEND_API_KEY)."

    safe_user = html.escape(user_name)
    payload = {
        "from": sender_email,
        "to": [to_email],
        "subject": "Your Annasetu AI Verification Code",
        "html": f"""
        <div style="font-family: Arial, sans-serif; max-width: 480px; margin: 0 auto; padding: 24px; border: 1px solid #e2e8f0; border-radius: 12px;">
            <h2 style="color: #064e3b; margin-top: 0;">Annasetu AI Email Verification</h2>
            <p style="color: #334155; font-size: 15px;">Hi {safe_user},</p>
            <p style="color: #334155; font-size: 15px;">Use the 6-digit one-time password (OTP) below to complete your registration:</p>
            <div style="font-size: 32px; font-weight: 700; letter-spacing: 8px; text-align: center; background: #ecfdf5; color: #047857; padding: 16px; border-radius: 10px; margin: 20px 0;">
                {otp_code}
            </div>
            <p style="color: #64748b; font-size: 13px;">This code expires in 10 minutes. If you did not request this sign-up, you can safely ignore this email.</p>
        </div>
        """,
        "text": f"Hi {user_name},\n\nYour Annasetu AI verification code is: {otp_code}\n\nThis code expires in 10 minutes."
    }

    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "AnnasetuAI/1.0"
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if 200 <= resp.status < 300:
                return True, ""
            return False, f"Unexpected email provider response ({resp.status})."
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = str(exc)
        print("RESEND HTTP ERROR:", exc.code, detail)
        return False, "Unable to send verification email. Please enter a real working @gmail.com address."
    except Exception as exc:
        print("RESEND SEND ERROR:", exc)
        return False, "Unable to send verification email right now. Please try again in a moment."


def _get_registered_receiver_emails() -> list[dict]:
    receivers = []
    seen_emails = set()
    conn = database.get_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, name, email
            FROM users
            WHERE LOWER(role) = 'receiver'
              AND email IS NOT NULL
              AND TRIM(email) != ''
            """
        ).fetchall()
    except Exception as exc:
        print("FETCH RECEIVER EMAILS ERROR:", exc)
        return []
    finally:
        conn.close()

    for row in rows:
        email = str(row["email"] or "").strip().lower()
        name = str(row["name"] or "Receiver").strip() or "Receiver"
        if not email or "@" not in email or email in seen_emails:
            continue
        seen_emails.add(email)
        receivers.append({"id": row["id"], "name": name, "email": email})

    return receivers


def _send_resend_payload(url: str, api_key: str, payload) -> bool:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "AnnasetuAI/1.0"
        },
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return 200 <= resp.status < 300
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = str(exc)
        print("RESEND FOOD ALERT HTTP ERROR:", exc.code, detail)
        return False
    except Exception as exc:
        print("RESEND FOOD ALERT ERROR:", exc)
        return False


def notify_registered_receivers_by_email(
    food_id: int,
    food_name: str,
    quantity: str,
    food_type: str,
    location: str,
    provider_name: str,
    contact: str,
    available_until: str = "",
    latitude=None,
    longitude=None,
    photo_url: str = "",
    base_url: str = ""
):
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    sender_email = os.getenv(
        "RESEND_SENDER_EMAIL",
        "Annasetu AI <noreply@annasetuai.co.in>"
    ).strip()

    if not api_key:
        print("SKIPPING FOOD ALERT EMAILS: RESEND_API_KEY is not set.")
        return

    receivers = _get_registered_receiver_emails()
    if not receivers:
        return

    site_base = (base_url or PUBLIC_BASE_URL or "https://annasetuai.co.in").rstrip("/")

    if latitude is not None and longitude is not None:
        maps_url = f"https://www.google.com/maps/search/?api=1&query={latitude},{longitude}"
    else:
        maps_url = f"https://www.google.com/maps/search/?api=1&query={urllib.parse.quote(location)}"

    formatted_until = _format_display_datetime(available_until)

    safe_food = html.escape(food_name)
    safe_qty = html.escape(quantity)
    safe_type = html.escape(food_type)
    safe_loc = html.escape(location)
    safe_provider = html.escape(provider_name)
    safe_contact = html.escape(contact)
    safe_until = html.escape(formatted_until)
    safe_maps = html.escape(maps_url, quote=True)
    safe_app_url = html.escape(f"{site_base}/available-foods", quote=True)

    full_photo_url = ""
    if photo_url:
        full_photo_url = photo_url if photo_url.startswith("http") else f"{site_base}{photo_url}"

    photo_section_html = ""
    if full_photo_url:
        safe_photo = html.escape(full_photo_url, quote=True)
        photo_section_html = f"""
        <tr>
            <td style="padding: 0;">
                <img src="{safe_photo}" alt="{safe_food}" width="520" style="display: block; width: 100%; max-height: 240px; object-fit: cover; border-bottom: 1px solid #e2e8f0;" />
            </td>
        </tr>
        """

    subject = f"New Food Available: {food_name} ({quantity}) — Annasetu AI"

    email_items = []
    for rec in receivers:
        safe_rec_name = html.escape(rec["name"])
        accept_link = f"{site_base}/accept-order-email?token={urllib.parse.quote(_create_accept_order_token(food_id or 0, rec['email'], rec['name']))}"
        safe_accept_url = html.escape(accept_link, quote=True)

        html_body = f"""
        <div style="background-color: #f1f5f9; padding: 18px 10px; font-family: Arial, Helvetica, sans-serif;">
            <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="max-width: 520px; margin: 0 auto; background-color: #ffffff; border: 1px solid #d1fae5; border-radius: 14px; overflow: hidden;">
                <tr>
                    <td style="background-color: #065f46; padding: 20px 22px; color: #ffffff;">
                        <div style="font-size: 12px; font-weight: 700; letter-spacing: 0.8px; text-transform: uppercase; color: #a7f3d0; margin-bottom: 4px;">Annasetu AI • Surplus Food Alert</div>
                        <h2 style="margin: 0; font-size: 20px; line-height: 1.3; color: #ffffff;">New Food Posted for Pickup</h2>
                    </td>
                </tr>
                {photo_section_html}
                <tr>
                    <td style="padding: 20px 22px 10px 22px; color: #0f172a;">
                        <p style="margin: 0 0 8px 0; font-size: 15px; color: #1e293b;">Hi <strong>{safe_rec_name}</strong>,</p>
                        <p style="margin: 0 0 16px 0; font-size: 14px; line-height: 1.5; color: #475569;">A provider has just posted fresh surplus food near your community. Review the details below and tap <strong>Accept Order</strong> to claim pickup:</p>

                        <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="border: 1px solid #e2e8f0; border-radius: 10px; border-collapse: collapse; font-size: 14px;">
                            <tr style="background-color: #f8fafc;">
                                <td style="padding: 10px 12px; border-bottom: 1px solid #e2e8f0; font-weight: 700; color: #334155; width: 38%;">Food Item</td>
                                <td style="padding: 10px 12px; border-bottom: 1px solid #e2e8f0; color: #0f172a; font-weight: 600;">{safe_food} ({safe_type})</td>
                            </tr>
                            <tr>
                                <td style="padding: 10px 12px; border-bottom: 1px solid #e2e8f0; font-weight: 700; color: #334155;">Quantity</td>
                                <td style="padding: 10px 12px; border-bottom: 1px solid #e2e8f0; color: #0f172a;">{safe_qty}</td>
                            </tr>
                            <tr style="background-color: #f8fafc;">
                                <td style="padding: 10px 12px; border-bottom: 1px solid #e2e8f0; font-weight: 700; color: #334155;">Available Until</td>
                                <td style="padding: 10px 12px; border-bottom: 1px solid #e2e8f0; color: #0f172a;">{safe_until}</td>
                            </tr>
                            <tr>
                                <td style="padding: 10px 12px; border-bottom: 1px solid #e2e8f0; font-weight: 700; color: #334155;">Pickup Location</td>
                                <td style="padding: 10px 12px; border-bottom: 1px solid #e2e8f0; color: #0f172a;">{safe_loc}</td>
                            </tr>
                            <tr style="background-color: #f8fafc;">
                                <td style="padding: 10px 12px; border-bottom: 1px solid #e2e8f0; font-weight: 700; color: #334155;">Provider Name</td>
                                <td style="padding: 10px 12px; border-bottom: 1px solid #e2e8f0; color: #0f172a;">{safe_provider}</td>
                            </tr>
                            <tr>
                                <td style="padding: 10px 12px; font-weight: 700; color: #334155;">Contact Number</td>
                                <td style="padding: 10px 12px;"><a href="tel:{safe_contact}" style="color: #047857; font-weight: 700; text-decoration: none;">{safe_contact}</a></td>
                            </tr>
                        </table>
                    </td>
                </tr>
                <tr>
                    <td style="padding: 14px 22px 20px 22px;">
                        <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%">
                            <tr>
                                <td style="padding-bottom: 10px;">
                                    <a href="{safe_accept_url}" target="_blank" rel="noopener" style="display: block; width: 100%; box-sizing: border-box; background-color: #16a34a; color: #ffffff; text-align: center; text-decoration: none; padding: 13px 16px; border-radius: 10px; font-weight: 700; font-size: 15px;">Accept Order</a>
                                </td>
                            </tr>
                            <tr>
                                <td style="padding-bottom: 10px;">
                                    <a href="{safe_maps}" target="_blank" rel="noopener" style="display: block; width: 100%; box-sizing: border-box; background-color: #0f766e; color: #ffffff; text-align: center; text-decoration: none; padding: 12px 16px; border-radius: 10px; font-weight: 700; font-size: 14px;">Open Location in Google Maps</a>
                                </td>
                            </tr>
                            <tr>
                                <td>
                                    <a href="{safe_app_url}" target="_blank" rel="noopener" style="display: block; width: 100%; box-sizing: border-box; background-color: #1e293b; color: #ffffff; text-align: center; text-decoration: none; padding: 12px 16px; border-radius: 10px; font-weight: 700; font-size: 14px;">Open Receiver Dashboard</a>
                                </td>
                            </tr>
                        </table>
                    </td>
                </tr>
                <tr>
                    <td style="padding: 12px 22px; background-color: #f8fafc; border-top: 1px solid #e2e8f0; font-size: 12px; color: #64748b; text-align: center;">
                        Sent automatically by Annasetu AI • Reducing food waste together
                    </td>
                </tr>
            </table>
        </div>
        """
        text_body = (
            f"Hi {rec['name']},\n\n"
            f"New surplus food has been posted on Annasetu AI:\n"
            f"- Food Item: {food_name} ({food_type})\n"
            f"- Quantity: {quantity}\n"
            f"- Available Until: {formatted_until}\n"
            f"- Pickup Location: {location}\n"
            f"- Provider Name: {provider_name}\n"
            f"- Contact: {contact}\n"
            + (f"- Food Photo: {full_photo_url}\n" if full_photo_url else "")
            + f"\nAccept Order: {accept_link}\n"
            f"Google Maps: {maps_url}\n"
        )
        email_items.append({
            "from": sender_email,
            "to": [rec["email"]],
            "subject": subject,
            "html": html_body,
            "text": text_body,
        })

    for i in range(0, len(email_items), 100):
        batch = email_items[i:i + 100]
        batch_ok = _send_resend_payload(
            "https://api.resend.com/emails/batch",
            api_key,
            batch
        )
        if not batch_ok:
            for item in batch:
                _send_resend_payload("https://api.resend.com/emails", api_key, item)
                time.sleep(0.15)
        elif i + 100 < len(email_items):
            time.sleep(0.2)


# ============================================================
# LOGGED-IN USER & ROLE HELPERS
# ============================================================

def get_logged_in_user(request: Request):
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    try:
        return database.get_user_by_id(int(user_id))
    except Exception as e:
        print("GET LOGGED USER ERROR:", e)
        return None


def require_login(request: Request):
    return get_logged_in_user(request)


def user_has_role(user, role):
    if not user:
        return False
    return str(user["role"]).lower() == role.lower()


# ============================================================
# SECURITY STEP 2.4 - STRICT GMAIL & MOBILE VALIDATION
# ============================================================

def sanitize_text(value, max_length=200):
    if value is None:
        return ""

    text = str(value).strip()
    text = "".join(
        ch for ch in text
        if ch in "\t\n\r" or ord(ch) >= 32
    )

    if len(text) > max_length:
        raise ValueError(
            f"Input exceeds the maximum length of {max_length} characters."
        )

    if re.search(r"<\s*/?\s*[a-zA-Z][^>]*>", text):
        raise ValueError("Invalid characters in input.")

    if re.search(r"javascript\s*:", text, re.IGNORECASE):
        raise ValueError("Invalid input.")

    return text


def validate_email(email):
    email = sanitize_text(email, 254).lower()
    if email.count("@") != 1:
        raise ValueError("Please enter a valid working @gmail.com address.")

    local_part, domain = email.split("@", 1)
    if domain == "googlemail.com":
        domain = "gmail.com"

    if domain != "gmail.com":
        raise ValueError("Only valid @gmail.com email addresses are accepted.")

    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.]*[a-z0-9])?", local_part):
        raise ValueError("Please enter a valid @gmail.com username.")

    if ".." in local_part:
        raise ValueError("Invalid Gmail address.")

    stripped_local = local_part.replace(".", "")
    if not 6 <= len(stripped_local) <= 30:
        raise ValueError("Gmail username must be between 6 and 30 characters.")

    if stripped_local.isdigit() or len(set(stripped_local)) == 1:
        raise ValueError("Please enter a real working @gmail.com address.")

    return f"{local_part}@gmail.com"


def validate_phone(phone):
    phone = sanitize_text(phone, 30)
    if not re.fullmatch(r"[+0-9()\s.-]+", phone):
        raise ValueError("Invalid mobile number.")

    digits = re.sub(r"\D", "", phone)
    if len(digits) == 10:
        mobile = digits
    elif len(digits) == 11 and digits.startswith("0"):
        mobile = digits[1:]
    elif len(digits) == 12 and digits.startswith("91"):
        mobile = digits[2:]
    else:
        raise ValueError("Invalid mobile number. Enter a valid 10-digit mobile number.")

    if mobile[0] not in {"6", "7", "8", "9"}:
        raise ValueError("Invalid mobile number. Mobile number must start with 6, 7, 8, or 9.")

    if len(set(mobile)) <= 2:
        raise ValueError("Invalid mobile number. Please enter a real mobile number.")

    if mobile[:5] == mobile[5:]:
        raise ValueError("Invalid mobile number. Please enter a real mobile number.")

    blocked_numbers = {
        "6789012345",
        "7654321098",
        "8765432109",
        "9876543210",
        "9876543219",
        "9123456789",
    }
    if mobile in blocked_numbers:
        raise ValueError("Invalid mobile number. Please enter a real mobile number.")

    return mobile


def validate_coordinates(latitude, longitude):
    if latitude is None and longitude is None:
        return None, None
    if latitude is None or longitude is None:
        raise ValueError("Both latitude and longitude are required.")
    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except (TypeError, ValueError):
        raise ValueError("Invalid latitude or longitude.")
    if not math.isfinite(latitude) or not math.isfinite(longitude):
        raise ValueError("Invalid latitude or longitude.")
    if not -90 <= latitude <= 90:
        raise ValueError("Invalid latitude.")
    if not -180 <= longitude <= 180:
        raise ValueError("Invalid longitude.")
    return latitude, longitude


def parse_positive_id(value, field_name="ID"):
    try:
        text = str(value).strip()
        if not re.fullmatch(r"[1-9]\d*", text):
            raise ValueError
        return int(text)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid {field_name}.")


# ============================================================
# REAL-TIME NEARBY NGOS, ANGANWADI, ORPHANAGES & OLD AGE HOMES API
# ============================================================

_care_cache_lock = threading.Lock()
_care_centers_cache = {}
CARE_CACHE_TTL = 600  # 10 minutes

VERIFIED_COMMUNITY_CENTERS = [
    # Hyderabad & Secunderabad
    {"name": "Sishuvihar (Govt. Child Care & Anganwadi Hub)", "category": "Anganwadi", "latitude": 17.4435, "longitude": 78.4426, "address": "H.No. 8-3-222, Vengalraonagar, Near Sarathi Studio, Ameerpet, Hyderabad - 500038", "phone": "9000528089"},
    {"name": "Guild of Service Seva Samajam (Balika Nilayam)", "category": "Orphanage", "latitude": 17.3984, "longitude": 78.4552, "address": "10-3-561/3, Vijaya Nagar Colony, Hyderabad - 500057", "phone": "9959411164"},
    {"name": "The Hyderabad Children Aid Society", "category": "Orphanage", "latitude": 17.3951, "longitude": 78.4312, "address": "H.No. 9-4-78/79, Nanal Nagar, Mehdipatnam, Hyderabad", "phone": "9866365761"},
    {"name": "Don Bosco Navajeevan", "category": "Orphanage", "latitude": 17.3895, "longitude": 78.4673, "address": "Nampally, Hyderabad", "phone": "9440042925"},
    {"name": "Vaidehi Sevasamithi (Vaidehi Ashram)", "category": "Orphanage", "latitude": 17.3596, "longitude": 78.5082, "address": "H.No. 17-1-473/V/3, Krishna Nagar, Saidabad, Hyderabad - 500059", "phone": "9866181573"},
    {"name": "Indian Red Cross Home for the Aged", "category": "Old Age Home", "latitude": 17.4023, "longitude": 78.4847, "address": "3-6-212, Street 15, Himayat Nagar, Hyderabad - 500029", "phone": ""},
    {"name": "Little Sisters Home for the Aged", "category": "Old Age Home", "latitude": 17.4256, "longitude": 78.5032, "address": "#6-1-33, Next to Gandhi Hospital, New Bhoiguda, Secunderabad - 500003", "phone": "040-27506194"},
    {"name": "Chandra Rajeshwara Rao Old Age Home (CR Foundation)", "category": "Old Age Home", "latitude": 17.4622, "longitude": 78.3667, "address": "Serilingampally Mandal, Kondapur, Hyderabad - 500081", "phone": "9505656832"},
    {"name": "Sai Seva Sangh Old Age Home", "category": "Old Age Home", "latitude": 17.4948, "longitude": 78.4066, "address": "99, Vivekananda Colony, Kukatpally, Hyderabad - 500072", "phone": "9440408808"},
    {"name": "Association for the Care of the Aged (Ashram Sravana)", "category": "Old Age Home", "latitude": 17.4165, "longitude": 78.4912, "address": "8-14-1, Red Cross Street, Gandhi Nagar, Hyderabad - 500080", "phone": "040-23090559"},
    {"name": "Action for Child NGO", "category": "NGO", "latitude": 17.4126, "longitude": 78.5086, "address": "D.No. 1-6-220/1, Ramnagar, Musheerabad, Hyderabad - 500020", "phone": "7013079301"},
    {"name": "APSA (Association for Promoting Social Action)", "category": "NGO", "latitude": 17.3765, "longitude": 78.4660, "address": "Kolsavadi, Chudibazar, Nampally, Hyderabad", "phone": ""},
    {"name": "Juvenile Welfare Children Home (Boys)", "category": "Orphanage", "latitude": 17.3621, "longitude": 78.5105, "address": "Near Police Station, Opp. Sitarama Temple, Saidabad, Hyderabad", "phone": "9948858408"},
    {"name": "Kasturba Mahila Mandali Boys Home", "category": "Orphanage", "latitude": 17.3712, "longitude": 78.5184, "address": "Moosarambagh, Near Arora PG College, Hyderabad", "phone": "9849728979"},
    # Visakhapatnam
    {"name": "SOS Children's Villages of India", "category": "Orphanage", "latitude": 17.7445, "longitude": 83.3346, "address": "MVP Sector 3 & 4, MVP Colony, Visakhapatnam - 530017", "phone": "0891-2575722"},
    {"name": "Prema Samajam", "category": "NGO", "latitude": 17.7161, "longitude": 83.3016, "address": "Daba Gardens, Visakhapatnam", "phone": "0891-2544774"},
    {"name": "Visranthi Old Age Home", "category": "Old Age Home", "latitude": 17.7418, "longitude": 83.3368, "address": "Plot 107, Sector 12, Ushodaya Junction, MVP Colony, Visakhapatnam - 530017", "phone": ""},
    {"name": "St. Joseph's Home for the Aged", "category": "Old Age Home", "latitude": 17.7118, "longitude": 83.3145, "address": "Gokhale Road, Apsara Road, Visakhapatnam", "phone": "0891-2706076"},
    {"name": "Bhavani Old Age Home", "category": "Old Age Home", "latitude": 17.7347, "longitude": 83.3365, "address": "Pedawaltair, Visakhapatnam", "phone": "9490099081"},
    {"name": "Desire Society", "category": "NGO", "latitude": 17.6905, "longitude": 83.2095, "address": "Gajuwaka, Visakhapatnam", "phone": "0891-6553577"},
    {"name": "C.H.I.L.D. Orphanage", "category": "Orphanage", "latitude": 17.8105, "longitude": 83.3545, "address": "Madhurawada, Visakhapatnam", "phone": "0891-2501072"},
    {"name": "Amma Vodi Charitable Trust", "category": "NGO", "latitude": 17.7523, "longitude": 83.2248, "address": "7-50, Gopalapatnam Main Road, Visakhapatnam - 530027", "phone": ""},
]


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    if hasattr(database, "calculate_distance_km"):
        try:
            return float(database.calculate_distance_km(lat1, lon1, lat2, lon2))
        except Exception:
            pass
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _classify_care_center(tags: dict, name: str, default_category: str = "NGO") -> str:
    combined = (
        f"{name} "
        f"{tags.get('osm_value', '')} "
        f"{tags.get('amenity', '')} "
        f"{tags.get('social_facility', '')}"
    ).lower()

    if any(k in combined for k in ["anganwadi", "anganavadi", "icds", "balwadi", "childcare", "child care"]):
        return "Anganwadi"
    if any(k in combined for k in ["orphanage", "orphan", "balashram", "shishu", "children home", "balika"]):
        return "Orphanage"
    if any(k in combined for k in ["old age", "old-age", "vridhashram", "senior citizen", "elderly", "aged", "retirement"]):
        return "Old Age Home"
    if any(k in combined for k in ["ngo", "trust", "foundation", "seva", "ashram", "charity", "society", "welfare"]):
        return "NGO"
    return default_category


def _fetch_photon_care_centers(lat: float, lon: float, radius_km: float) -> list:
    searches = [
        ("anganwadi", "Anganwadi"),
        ("orphanage", "Orphanage"),
        ("old age home", "Old Age Home"),
        ("NGO", "NGO"),
    ]
    results = []
    for query_term, default_cat in searches:
        params = urllib.parse.urlencode({
            "q": query_term,
            "lat": f"{lat:.5f}",
            "lon": f"{lon:.5f}",
            "limit": 15,
        })
        url = f"https://photon.komoot.io/api/?{params}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "AnnasetuAI/1.0 (https://annasetuai.co.in)"}
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                if 200 <= resp.status < 300:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    for feat in data.get("features", []):
                        results.append((feat, default_cat))
        except Exception as exc:
            print("PHOTON LOOKUP ERROR:", query_term, exc)
    return results


@app.get("/api/geocode-area")
async def api_geocode_area(q: str = Query(..., min_length=2, max_length=120)):
    clean_q = sanitize_text(q, 120)
    if not clean_q:
        return JSONResponse(status_code=400, content={"success": False, "message": "Enter an area or city name."})

    params = urllib.parse.urlencode({"q": f"{clean_q}, India", "limit": 1})
    url = f"https://photon.komoot.io/api/?{params}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AnnasetuAI/1.0 (https://annasetuai.co.in)"}
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            features = data.get("features") or []
            if not features:
                return JSONResponse(
                    status_code=404,
                    content={"success": False, "message": f'Could not find "{clean_q}". Try adding city/state.'}
                )
            top = features[0]
            coords = top["geometry"]["coordinates"]
            props = top.get("properties") or {}
            label_parts = [props.get("name"), props.get("city") or props.get("district"), props.get("state")]
            display = ", ".join([str(p) for p in label_parts if p]) or clean_q
            return {
                "success": True,
                "latitude": float(coords[1]),
                "longitude": float(coords[0]),
                "display_name": display
            }
    except Exception as exc:
        print("GEOCODE AREA ERROR:", exc)
        return JSONResponse(
            status_code=502,
            content={"success": False, "message": "Area search service is temporarily busy. Please try again."}
        )


@app.get("/api/nearby-care-centers")
async def api_nearby_care_centers(
    latitude: float = Query(...),
    longitude: float = Query(...),
    radius_km: float = Query(50.0)
):
    try:
        lat, lon = validate_coordinates(latitude, longitude)
        if lat is None or lon is None:
            raise ValueError("Latitude and longitude are required.")
    except ValueError as e:
        return JSONResponse(status_code=400, content={"success": False, "message": str(e)})

    radius_km = max(1.0, min(float(radius_km or 50.0), 50.0))

    cache_key = (round(lat, 2), round(lon, 2), int(radius_km))
    now = time.time()
    with _care_cache_lock:
        cached_entry = _care_centers_cache.get(cache_key)
        if cached_entry and (now - cached_entry["ts"]) < CARE_CACHE_TTL:
            return {
                "success": True,
                "radius_km": radius_km,
                "places": cached_entry["places"]
            }

    seen = set()
    places = []

    def _add_place(name, category, el_lat, el_lon, address="", phone="", opening_hours=""):
        clean_name = str(name or "").strip()
        if not clean_name:
            return
        dedup_key = (clean_name.lower(), round(el_lat, 3), round(el_lon, 3))
        if dedup_key in seen:
            return
        dist = round(_haversine_km(lat, lon, el_lat, el_lon), 2)
        if dist > radius_km:
            return
        seen.add(dedup_key)
        places.append({
            "name": clean_name,
            "category": category,
            "distance_km": dist,
            "address": str(address or "").strip(),
            "phone": str(phone or "").strip(),
            "opening_hours": str(opening_hours or "").strip(),
            "latitude": el_lat,
            "longitude": el_lon,
            "directions_url": f"https://www.google.com/maps/dir/?api=1&destination={el_lat},{el_lon}"
        })

    for item in VERIFIED_COMMUNITY_CENTERS:
        _add_place(
            name=item["name"],
            category=item["category"],
            el_lat=item["latitude"],
            el_lon=item["longitude"],
            address=item.get("address", ""),
            phone=item.get("phone", "")
        )

    for feat, default_cat in _fetch_photon_care_centers(lat, lon, radius_km):
        coords = (feat.get("geometry") or {}).get("coordinates") or []
        props = feat.get("properties") or {}
        if len(coords) < 2:
            continue
        try:
            el_lon = float(coords[0])
            el_lat = float(coords[1])
        except Exception:
            continue
        raw_name = props.get("name") or props.get("street") or ""
        addr_parts = [
            props.get("street"),
            props.get("district"),
            props.get("locality"),
            props.get("city"),
            props.get("state"),
            props.get("postcode"),
        ]
        address = ", ".join([str(p) for p in addr_parts if p])
        _add_place(
            name=raw_name,
            category=_classify_care_center(props, raw_name, default_cat),
            el_lat=el_lat,
            el_lon=el_lon,
            address=address
        )

    try:
        for rec in database.get_all_receiver_locations():
            rec = dict(rec)
            if rec.get("latitude") is None or rec.get("longitude") is None:
                continue
            rec_name = rec.get("receiver_name") or rec.get("name") or "Registered Community Receiver"
            _add_place(
                name=f"{rec_name} (Annasetu Partner)",
                category=_classify_care_center({}, rec_name, "NGO"),
                el_lat=float(rec["latitude"]),
                el_lon=float(rec["longitude"]),
                address="Registered Receiver on Annasetu AI"
            )
    except Exception:
        pass

    places.sort(key=lambda item: item["distance_km"])
    final_places = places[:80]

    if final_places:
        with _care_cache_lock:
            _care_centers_cache[cache_key] = {"ts": now, "places": final_places}

    return {
        "success": True,
        "radius_km": radius_km,
        "places": final_places
    }


# ============================================================
# GMAIL ONE-TAP "ACCEPT ORDER" ENDPOINT & PROVIDER API
# ============================================================

def _render_order_status_page(title: str, subtitle: str, details: list[tuple[str, str]], success: bool = True) -> HTMLResponse:
    badge_bg = "#dcfce7" if success else "#fee2e2"
    badge_fg = "#166534" if success else "#991b1b"
    badge_text = "ORDER CONFIRMED" if success else "ORDER NOTICE"
    rows_html = "".join(
        f"<tr><td style='padding:9px 12px;border-bottom:1px solid #e2e8f0;font-weight:700;color:#334155;width:40%;'>{html.escape(k)}</td>"
        f"<td style='padding:9px 12px;border-bottom:1px solid #e2e8f0;color:#0f172a;'>{html.escape(v)}</td></tr>"
        for k, v in details if v
    )
    table_html = (
        f"<table style='width:100%;border-collapse:collapse;margin:16px 0;font-size:14px;border:1px solid #e2e8f0;border-radius:10px;'>{rows_html}</table>"
        if rows_html else ""
    )
    page_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(title)} — Annasetu AI</title>
</head>
<body style="margin:0;padding:24px 12px;background:#f0fdf4;font-family:Arial,Helvetica,sans-serif;color:#0f172a;">
  <div style="max-width:480px;margin:20px auto;background:#ffffff;border:1px solid #bbf7d0;border-radius:16px;padding:24px;box-shadow:0 10px 25px rgba(6,95,70,0.1);">
    <span style="display:inline-block;background:{badge_bg};color:{badge_fg};font-size:11.5px;font-weight:700;padding:4px 10px;border-radius:999px;margin-bottom:10px;">{badge_text}</span>
    <h2 style="margin:0 0 8px 0;font-size:21px;color:#065f46;">{html.escape(title)}</h2>
    <p style="margin:0 0 14px 0;font-size:14.5px;line-height:1.5;color:#475569;">{html.escape(subtitle)}</p>
    {table_html}
    <a href="/receiver-dashboard" style="display:block;width:100%;box-sizing:border-box;text-align:center;background:#059669;color:#ffffff;text-decoration:none;padding:12px 16px;border-radius:10px;font-weight:700;font-size:14.5px;margin-top:12px;">Open Receiver Dashboard</a>
  </div>
</body>
</html>"""
    return HTMLResponse(content=page_html, status_code=200 if success else 400)


@app.get("/accept-order-email", response_class=HTMLResponse)
async def accept_order_from_email(token: str = Query(...)):
    payload = _verify_accept_order_token(token)
    if not payload:
        return _render_order_status_page(
            "Invalid or Expired Link",
            "This order acceptance link has expired or is invalid. Please open Annasetu AI to check currently available food.",
            [],
            success=False
        )

    food_id = int(payload.get("food_id") or 0)
    receiver_email = str(payload.get("email") or "").strip().lower()
    receiver_name = str(payload.get("name") or "Receiver").strip()

    if food_id <= 0 or not receiver_email:
        return _render_order_status_page(
            "Invalid Order Details",
            "Could not identify the food listing for this link.",
            [],
            success=False
        )

    food = database.get_food_by_id(food_id)
    if not food:
        return _render_order_status_page(
            "Food Listing Unavailable",
            "This food listing is no longer available.",
            [],
            success=False
        )

    food = dict(food)
    food_name = str(food.get("food_name") or "Surplus Food")
    provider_id = food.get("provider_id")
    provider_name = str(food.get("provider_name") or "Provider")
    provider_contact = str(food.get("contact") or "")
    location = str(food.get("location") or "")

    receiver_user = None
    try:
        receiver_user = database.get_user_by_email(receiver_email)
    except Exception:
        receiver_user = None

    receiver_id = receiver_user["id"] if receiver_user else None
    if receiver_user and receiver_user.get("name"):
        receiver_name = str(receiver_user["name"])

    _ensure_auxiliary_tables()
    conn = database.get_connection()
    try:
        existing_accepted = conn.execute(
            """
            SELECT receiver_email, receiver_name, accepted_at
            FROM gmail_order_acceptances
            WHERE food_id=?
            ORDER BY id ASC
            LIMIT 1
            """,
            (food_id,)
        ).fetchone()
    finally:
        conn.close()

    if existing_accepted:
        accepted_by_email = str(existing_accepted["receiver_email"] or "").lower()
        if accepted_by_email == receiver_email:
            return _render_order_status_page(
                "Order Already Accepted",
                "You have already accepted this food order via Gmail. The provider can see your details on their dashboard.",
                [
                    ("Food Item", food_name),
                    ("Quantity", str(food.get("quantity") or "")),
                    ("Pickup Location", location),
                    ("Provider", provider_name),
                    ("Provider Contact", provider_contact),
                ],
                success=True
            )
        return _render_order_status_page(
            "Already Claimed by Another Receiver",
            "Another receiver has already accepted this food order. Check Annasetu AI for other nearby listings.",
            [("Food Item", food_name)],
            success=False
        )

    accepted_at = datetime.now().strftime("%d %b %Y, %I:%M %p")
    contact_label = receiver_email

    # 1. Insert into standard food_requests table and mark accepted so it appears in Provider Dashboard
    try:
        req_result = database.create_food_request(
            food_id=food_id,
            receiver_name=f"{receiver_name} ({receiver_email})",
            receiver_contact=contact_label,
            receiver_organization="Accepted via Gmail",
            receiver_id=receiver_id
        )
        req_id = req_result.get("request_id") if isinstance(req_result, dict) else None
        if not req_id:
            conn = database.get_connection()
            try:
                last_row = conn.execute(
                    "SELECT id FROM food_requests WHERE food_id=? ORDER BY id DESC LIMIT 1",
                    (food_id,)
                ).fetchone()
                if last_row:
                    req_id = last_row["id"]
            finally:
                conn.close()
        if req_id:
            database.update_food_request_status(int(req_id), "accepted")
    except Exception as exc:
        print("GMAIL ORDER FOOD_REQUESTS SYNC ERROR:", exc)

    # 2. Save in gmail_order_acceptances for dedicated Provider Dashboard tracking
    conn = database.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO gmail_order_acceptances
                (food_id, provider_id, receiver_id, receiver_name, receiver_email, receiver_contact, food_name, accepted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                food_id,
                provider_id,
                receiver_id,
                receiver_name,
                receiver_email,
                contact_label,
                food_name,
                accepted_at,
            )
        )
        conn.commit()
    except Exception as exc:
        print("SAVE GMAIL ORDER ACCEPTANCE ERROR:", exc)
    finally:
        conn.close()

    # 3. Create in-app notification for the provider
    if provider_id:
        try:
            database.create_notification(
                provider_id,
                f"{receiver_name} ({receiver_email}) accepted your food order via Gmail: {food_name}"
            )
        except Exception as exc:
            print("GMAIL ACCEPT PROVIDER NOTIFY ERROR:", exc)

    return _render_order_status_page(
        "Order Accepted Successfully!",
        "Your acceptance has been recorded and sent to the provider's dashboard. Please coordinate pickup with the provider below:",
        [
            ("Food Item", food_name),
            ("Quantity", str(food.get("quantity") or "")),
            ("Pickup Location", location),
            ("Provider Name", provider_name),
            ("Provider Contact", provider_contact),
            ("Accepted By", f"{receiver_name} ({receiver_email})"),
        ],
        success=True
    )


@app.get("/api/provider/gmail-accepted-orders")
async def api_provider_gmail_accepted_orders(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "provider"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only providers can view accepted orders."})

    _ensure_auxiliary_tables()
    conn = database.get_connection()
    try:
        rows = conn.execute(
            """
            SELECT g.id, g.food_id, g.receiver_name, g.receiver_email, g.receiver_contact,
                   g.food_name, g.accepted_at, p.photo_url
            FROM gmail_order_acceptances g
            LEFT JOIN food f ON f.id = g.food_id
            LEFT JOIN food_photos p ON p.food_id = g.food_id
            WHERE g.provider_id = ? OR f.provider_id = ?
            ORDER BY g.id DESC
            LIMIT 50
            """,
            (user["id"], user["id"])
        ).fetchall()
    except Exception as exc:
        print("FETCH GMAIL ACCEPTED ORDERS ERROR:", exc)
        rows = []
    finally:
        conn.close()

    orders = [dict(r) for r in rows]
    return {"success": True, "orders": orders}


# ============================================================
# ROOT
# ============================================================

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    user = get_logged_in_user(request)
    if user:
        if user_has_role(user, "provider"):
            return RedirectResponse("/provider-dashboard", status_code=303)
        if user_has_role(user, "receiver"):
            return RedirectResponse("/receiver-dashboard", status_code=303)

    return render_page(request, ["index.html", "home.html"], {"user": user})


# ============================================================
# REGISTER PAGE, USER & EMAIL OTP VERIFICATION
# ============================================================

@app.get("/register", response_class=HTMLResponse)
async def register_page(request: Request):
    return render_page(
        request,
        ["register.html", "registration.html"],
        {"error": None, "form_data": {}}
    )


@app.post("/register")
async def register_user(
    request: Request,
    name: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    role: str = Form(...)
):
    raw_form_data = {"name": name, "email": email, "role": role}

    def _fail(message: str, status_code: int = 400):
        accepts_json = "application/json" in request.headers.get("accept", "")
        if accepts_json:
            return JSONResponse(status_code=status_code, content={"success": False, "message": message})
        return render_page(
            request,
            ["register.html", "registration.html"],
            {"error": message, "form_data": raw_form_data},
            status_code=status_code
        )

    try:
        clean_name = sanitize_text(name, 100)
        clean_email = validate_email(email)
        clean_role = sanitize_text(role, 20).lower()
    except ValueError as e:
        return _fail(str(e), 400)

    if not clean_name:
        return _fail("Name is required.", 400)
    if not clean_email:
        return _fail("Email is required.", 400)
    if len(password) < 6:
        return _fail("Password must contain at least 6 characters.", 400)
    if len(password) > 256:
        return _fail("Password is too long.", 400)
    if clean_role not in ["provider", "receiver"]:
        return _fail("Invalid role.", 400)

    existing_user = database.get_user_by_email(clean_email)
    if existing_user:
        return _fail("An account with this email already exists.", 400)

    otp_code = generate_otp_code()
    otp_salt = secrets.token_hex(8)
    sent, send_error = send_resend_otp_email(clean_email, clean_name, otp_code)
    if not sent:
        return _fail(send_error, 502)

    request.session["pending_registration"] = {
        "name": clean_name,
        "email": clean_email,
        "password_hash": hash_password(password),
        "role": clean_role,
        "otp_salt": otp_salt,
        "otp_hash": hash_otp_code(otp_code, otp_salt),
        "expires_at": int(time.time()) + OTP_EXPIRY_SECONDS,
        "attempts": 0,
    }

    return RedirectResponse("/verify-otp", status_code=303)


@app.get("/verify-otp", response_class=HTMLResponse)
async def verify_otp_page(request: Request):
    pending = request.session.get("pending_registration")
    if not pending:
        return RedirectResponse("/register", status_code=303)

    return render_page(
        request,
        ["verify_otp.html"],
        {
            "pending_email": pending.get("email", ""),
            "error": None,
            "message": None,
        }
    )


@app.post("/verify-otp", response_class=HTMLResponse)
async def verify_otp_submit(
    request: Request,
    otp: str = Form(...)
):
    pending = request.session.get("pending_registration")
    if not pending:
        return RedirectResponse("/register", status_code=303)

    pending_email = pending.get("email", "")
    now = int(time.time())

    if now > int(pending.get("expires_at", 0)):
        request.session.pop("pending_registration", None)
        return render_page(
            request,
            ["register.html", "registration.html"],
            {
                "error": "Your OTP has expired. Please register again to get a new code.",
                "form_data": {
                    "name": pending.get("name", ""),
                    "email": pending_email,
                    "role": pending.get("role", ""),
                },
            },
            status_code=400
        )

    attempts = int(pending.get("attempts", 0))
    if attempts >= OTP_MAX_ATTEMPTS:
        request.session.pop("pending_registration", None)
        return render_page(
            request,
            ["register.html", "registration.html"],
            {
                "error": "Too many incorrect OTP attempts. Please register again.",
                "form_data": {
                    "name": pending.get("name", ""),
                    "email": pending_email,
                    "role": pending.get("role", ""),
                },
            },
            status_code=400
        )

    clean_otp = re.sub(r"\D", "", str(otp or "")).strip()
    expected_hash = hash_otp_code(clean_otp, pending.get("otp_salt", ""))
    if len(clean_otp) != 6 or not secrets.compare_digest(expected_hash, pending.get("otp_hash", "")):
        pending["attempts"] = attempts + 1
        request.session["pending_registration"] = pending
        remaining = OTP_MAX_ATTEMPTS - pending["attempts"]
        return render_page(
            request,
            ["verify_otp.html"],
            {
                "pending_email": pending_email,
                "error": f"Invalid OTP code. {remaining} attempt(s) remaining.",
                "message": None,
            },
            status_code=400
        )

    clean_name = pending["name"]
    clean_email = pending["email"]
    password_hash = pending["password_hash"]
    clean_role = pending["role"]

    if database.get_user_by_email(clean_email):
        request.session.pop("pending_registration", None)
        return render_page(
            request,
            ["register.html", "registration.html"],
            {
                "error": "An account with this email already exists.",
                "form_data": {"name": clean_name, "email": clean_email, "role": clean_role},
            },
            status_code=400
        )

    try:
        database.create_user(clean_name, clean_email, password_hash, clean_role)
    except TypeError:
        try:
            database.create_user(
                name=clean_name,
                email=clean_email,
                password_hash=password_hash,
                role=clean_role
            )
        except Exception as e:
            print("CREATE USER ERROR:", e)
            return render_page(
                request,
                ["verify_otp.html"],
                {
                    "pending_email": pending_email,
                    "error": "Unable to create account right now. Please try again.",
                    "message": None,
                },
                status_code=500
            )
    except Exception as e:
        print("CREATE USER ERROR:", e)
        return render_page(
            request,
            ["verify_otp.html"],
            {
                "pending_email": pending_email,
                "error": "Unable to create account right now. Please try again.",
                "message": None,
            },
            status_code=500
        )

    request.session.pop("pending_registration", None)
    return RedirectResponse("/login", status_code=303)


@app.post("/resend-otp", response_class=HTMLResponse)
async def resend_otp_submit(request: Request):
    pending = request.session.get("pending_registration")
    if not pending:
        return RedirectResponse("/register", status_code=303)

    otp_code = generate_otp_code()
    otp_salt = secrets.token_hex(8)
    sent, send_error = send_resend_otp_email(
        pending["email"],
        pending["name"],
        otp_code
    )
    if not sent:
        return render_page(
            request,
            ["verify_otp.html"],
            {
                "pending_email": pending.get("email", ""),
                "error": send_error,
                "message": None,
            },
            status_code=502
        )

    pending["otp_salt"] = otp_salt
    pending["otp_hash"] = hash_otp_code(otp_code, otp_salt)
    pending["expires_at"] = int(time.time()) + OTP_EXPIRY_SECONDS
    pending["attempts"] = 0
    request.session["pending_registration"] = pending

    return render_page(
        request,
        ["verify_otp.html"],
        {
            "pending_email": pending.get("email", ""),
            "error": None,
            "message": "A fresh 6-digit OTP has been sent to your email.",
        }
    )


# ============================================================
# LOGIN PAGE & USER (DUAL-ROLE PROVIDER / RECEIVER)
# ============================================================

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return render_page(request, ["login.html"])


@app.post("/login")
async def login_user(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    login_role: str = Form("")
):
    def _login_error(msg: str):
        return RedirectResponse(
            f"/login?error={urllib.parse.quote(msg)}",
            status_code=303
        )

    try:
        clean_email = validate_email(email)
    except ValueError:
        return _login_error("Invalid email or password.")

    if len(password) > 256:
        return _login_error("Invalid email or password.")

    user = database.get_user_by_email(clean_email)
    if not user:
        return _login_error("Invalid email or password.")

    if not verify_password(password, user["password_hash"]):
        return _login_error("Invalid email or password.")

    selected_role = sanitize_text(login_role, 20).lower()
    user_role = str(user["role"]).lower()

    if selected_role in {"provider", "receiver"} and user_role in {"provider", "receiver"}:
        if user_role != selected_role:
            correct_btn = "Login as Provider" if user_role == "provider" else "Login as Receiver"
            return _login_error(
                f"This email is registered as a {user_role.title()}. Please click '{correct_btn}'."
            )

    if password_needs_rehash(user["password_hash"]):
        try:
            database.update_user_password_hash(user["id"], hash_password(password))
        except Exception as e:
            print("PASSWORD REHASH ERROR:", e)

    request.session.clear()
    request.session["session_version"] = 1
    request.session["login_at"] = int(time.time())
    request.session["user_id"] = user["id"]
    request.session["role"] = user["role"]
    request.session["name"] = user["name"]
    request.session["email"] = user["email"]

    if user_has_role(user, "provider"):
        return RedirectResponse("/provider-dashboard", status_code=303)

    if user_has_role(user, "receiver"):
        return RedirectResponse("/receiver-dashboard", status_code=303)

    return RedirectResponse("/", status_code=303)


# ============================================================
# LOGOUT
# ============================================================

@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    response = RedirectResponse("/login", status_code=303)
    response.headers["Cache-Control"] = "no-store"
    return response


# ============================================================
# PROVIDER DASHBOARD
# ============================================================

@app.get("/provider-dashboard", response_class=HTMLResponse)
async def provider_dashboard(request: Request):
    user = require_login(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if not user_has_role(user, "provider"):
        return RedirectResponse("/receiver-dashboard", status_code=303)

    try:
        food = [
            dict(item)
            for item in database.get_available_food()
            if dict(item).get("provider_id") is not None
            and str(dict(item).get("provider_id")) == str(user["id"])
        ]
    except Exception:
        food = []

    try:
        food_requests = [
            dict(item)
            for item in database.get_food_requests()
            if dict(item).get("provider_id") is not None
            and str(dict(item).get("provider_id")) == str(user["id"])
        ]
    except Exception:
        food_requests = []

    try:
        notifications = database.get_notifications(user["id"])
    except Exception:
        notifications = []

    try:
        unread_count = database.get_unread_notification_count(user["id"])
    except Exception:
        unread_count = 0

    return render_page(
        request,
        ["provider.html", "provider_dashboard.html"],
        {
            "user": user,
            "food": food,
            "food_requests": food_requests,
            "requests": food_requests,
            "notifications": notifications,
            "unread_count": unread_count
        }
    )


@app.get("/provider")
async def provider_alias(request: Request):
    return RedirectResponse("/provider-dashboard", status_code=303)


# ============================================================
# RECEIVER DASHBOARD
# ============================================================

@app.get("/receiver-dashboard", response_class=HTMLResponse)
async def receiver_dashboard(request: Request):
    user = require_login(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if not user_has_role(user, "receiver"):
        return RedirectResponse("/provider-dashboard", status_code=303)

    try:
        food = database.get_available_food()
    except Exception:
        food = []

    try:
        all_requests = database.get_food_requests()
    except Exception:
        all_requests = []

    receiver_requests = []
    for item in all_requests:
        item = dict(item)
        receiver_id = item.get("receiver_id")
        receiver_name = item.get("receiver_name")

        if receiver_id is not None:
            if str(receiver_id) == str(user["id"]):
                receiver_requests.append(item)
        elif receiver_name and receiver_name.lower() == str(user["name"]).lower():
            receiver_requests.append(item)

    try:
        notifications = database.get_notifications(user["id"])
    except Exception:
        notifications = []

    try:
        unread_count = database.get_unread_notification_count(user["id"])
    except Exception:
        unread_count = 0

    try:
        receiver_location = database.get_receiver_location(user["id"])
    except Exception:
        receiver_location = None

    return render_page(
        request,
        ["receiver.html", "receiver_dashboard.html"],
        {
            "user": user,
            "food": food,
            "food_requests": receiver_requests,
            "requests": receiver_requests,
            "notifications": notifications,
            "unread_count": unread_count,
            "receiver_location": receiver_location
        }
    )


@app.get("/receiver")
async def receiver_alias(request: Request):
    return RedirectResponse("/receiver-dashboard", status_code=303)


# ============================================================
# ADD FOOD PAGE & FORM (WITH FOOD PHOTO UPLOAD + GMAIL ALERT)
# ============================================================

def _save_uploaded_food_photo(photo_base64: str) -> str:
    raw = str(photo_base64 or "").strip()
    if not raw:
        return ""
    if "," in raw and raw.startswith("data:image/"):
        raw = raw.split(",", 1)[1]
    try:
        img_bytes = base64.b64decode(raw, validate=True)
    except Exception:
        return ""
    # Limit to 5 MB
    if not img_bytes or len(img_bytes) > 5 * 1024 * 1024:
        return ""

    ext = "jpg"
    if img_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
        ext = "webp"
    elif not img_bytes.startswith(b"\xff\xd8\xff"):
        return ""

    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"food_{int(time.time())}_{secrets.token_hex(4)}.{ext}"
    file_path = UPLOADS_DIR / filename
    file_path.write_bytes(img_bytes)
    return f"/static/uploads/{filename}"


@app.get("/add-food", response_class=HTMLResponse)
async def add_food_page(request: Request):
    user = require_login(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if not user_has_role(user, "provider"):
        return RedirectResponse("/receiver-dashboard", status_code=303)

    return render_page(request, ["add_food.html", "add-food.html"], {"user": user})


@app.post("/post-food")
async def post_food(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "provider"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only providers can post food."})

    try:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            data = await request.json()
        else:
            form = await request.form()
            data = dict(form)
    except Exception:
        return JSONResponse(status_code=400, content={"success": False, "message": "Invalid request data."})

    try:
        food_name = sanitize_text(data.get("food_name", ""), 100)
        quantity = sanitize_text(data.get("quantity", ""), 50)
        food_type = sanitize_text(data.get("food_type", ""), 50)
        available_until = sanitize_text(data.get("available_until", ""), 40)
        provider_name = sanitize_text(data.get("provider_name", user["name"]), 100)
        location = sanitize_text(data.get("location", ""), 250)
        contact = validate_phone(data.get("contact", ""))
    except ValueError as e:
        return JSONResponse(status_code=400, content={"success": False, "message": str(e)})

    lat_raw = data.get("latitude")
    lon_raw = data.get("longitude")

    try:
        latitude = float(lat_raw) if lat_raw not in [None, "", "null"] else None
    except Exception:
        latitude = None

    try:
        longitude = float(lon_raw) if lon_raw not in [None, "", "null"] else None
    except Exception:
        longitude = None

    try:
        latitude, longitude = validate_coordinates(latitude, longitude)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"success": False, "message": str(e)})

    if not food_name:
        return JSONResponse(status_code=400, content={"success": False, "message": "Food name is required."})
    if not quantity:
        return JSONResponse(status_code=400, content={"success": False, "message": "Quantity is required."})

    quantity_match = re.search(r"[-+]?\d+(?:\.\d+)?", quantity)
    if not quantity_match:
        return JSONResponse(status_code=400, content={"success": False, "message": "Quantity must contain a valid positive number."})
    if float(quantity_match.group(0)) <= 0:
        return JSONResponse(status_code=400, content={"success": False, "message": "Quantity must be greater than zero."})

    if not food_type:
        return JSONResponse(status_code=400, content={"success": False, "message": "Food type is required."})
    if not location:
        return JSONResponse(status_code=400, content={"success": False, "message": "Location is required."})
    if not contact:
        return JSONResponse(status_code=400, content={"success": False, "message": "Contact is required."})

    photo_url = _save_uploaded_food_photo(data.get("food_photo_base64", ""))

    try:
        result = database.add_food(
            food_name=food_name,
            quantity=quantity,
            food_type=food_type,
            location=location,
            contact=contact,
            provider_name=provider_name,
            latitude=latitude,
            longitude=longitude,
            provider_id=user["id"],
            available_until=available_until
        )
    except TypeError:
        try:
            result = database.add_food(
                food_name,
                quantity,
                food_type,
                available_until,
                provider_name,
                location,
                contact
            )
        except Exception as e:
            print("ADD FOOD ERROR:", e)
            return JSONResponse(status_code=500, content={"success": False, "message": str(e)})
    except Exception as e:
        print("ADD FOOD ERROR:", e)
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})

    if isinstance(result, dict):
        response_data = result
    else:
        response_data = {
            "success": True,
            "food_id": result,
            "message": "Food posted successfully!"
        }

    if response_data.get("success"):
        food_id = response_data.get("food_id")
        if not food_id:
            conn = database.get_connection()
            try:
                last_food = conn.execute("SELECT id FROM food ORDER BY id DESC LIMIT 1").fetchone()
                if last_food:
                    food_id = last_food["id"]
            finally:
                conn.close()

        if food_id and photo_url:
            _save_food_photo_record(int(food_id), photo_url)
            response_data["photo_url"] = photo_url

        if food_id:
            try:
                nearby_receivers = (
                    database.get_nearby_receivers(latitude, longitude, 10)
                    if latitude is not None and longitude is not None
                    else []
                )
                for receiver in nearby_receivers:
                    receiver_id = receiver.get("receiver_id", receiver.get("id"))
                    if receiver_id:
                        database.create_notification(
                            receiver_id,
                            f"New food available nearby: {food_name}"
                        )
            except Exception as e:
                print("FOOD NOTIFICATION ERROR:", e)

        try:
            req_base = str(request.base_url).rstrip("/")
            if "127.0.0.1" in req_base or "localhost" in req_base:
                req_base = PUBLIC_BASE_URL
            threading.Thread(
                target=notify_registered_receivers_by_email,
                kwargs={
                    "food_id": int(food_id or 0),
                    "food_name": food_name,
                    "quantity": quantity,
                    "food_type": food_type,
                    "location": location,
                    "provider_name": provider_name,
                    "contact": contact,
                    "available_until": available_until,
                    "latitude": latitude,
                    "longitude": longitude,
                    "photo_url": photo_url,
                    "base_url": req_base,
                },
                daemon=True
            ).start()
        except Exception as e:
            print("FOOD EMAIL THREAD ERROR:", e)

    return JSONResponse(content=response_data)


# ============================================================
# AVAILABLE FOOD PAGES & APIS
# ============================================================

@app.get("/available-foods", response_class=HTMLResponse)
async def available_foods_page(request: Request):
    user = require_login(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    try:
        food = database.get_available_food()
    except Exception:
        food = []

    return render_page(
        request,
        ["available_foods.html", "available-foods.html", "find_food.html"],
        {"user": user, "food": food}
    )


@app.get("/available-foods-data")
async def available_foods_data():
    try:
        return {"success": True, "food": database.get_available_food()}
    except Exception as e:
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})


@app.get("/api/food")
async def api_food():
    try:
        return {"success": True, "food": database.get_available_food()}
    except Exception as e:
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})


@app.get("/api/food/{food_id}")
async def api_single_food(food_id: int):
    try:
        food = database.get_food_by_id(food_id)
        if not food:
            return JSONResponse(status_code=404, content={"success": False, "message": "Food not found."})
        return {"success": True, "food": food}
    except Exception as e:
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})


# ============================================================
# CREATE FOOD REQUEST
# ============================================================

async def process_food_request(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "receiver"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only receivers can request food."})

    try:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            data = await request.json()
        else:
            form = await request.form()
            data = dict(form)
    except Exception:
        return JSONResponse(status_code=400, content={"success": False, "message": "Invalid request data."})

    try:
        food_id = int(data.get("food_id"))
        if food_id <= 0:
            raise ValueError
    except Exception:
        return JSONResponse(status_code=400, content={"success": False, "message": "Invalid food ID."})

    try:
        receiver_name = sanitize_text(data.get("receiver_name", user["name"]), 100) or user["name"]
        receiver_contact = validate_phone(data.get("receiver_contact", ""))
        receiver_organization = sanitize_text(
            data.get(
                "receiver_organization",
                data.get("organization", user.get("organization", "FoodLoop Receiver"))
            ),
            150
        )
    except ValueError as e:
        return JSONResponse(status_code=400, content={"success": False, "message": str(e)})

    if not receiver_contact:
        return JSONResponse(status_code=400, content={"success": False, "message": "Contact number is required."})

    try:
        result = database.create_food_request(
            food_id=food_id,
            receiver_name=receiver_name,
            receiver_contact=receiver_contact,
            receiver_organization=receiver_organization,
            receiver_id=user["id"]
        )
    except Exception as e:
        print("CREATE REQUEST ERROR:", e)
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})

    if isinstance(result, dict) and result.get("success"):
        try:
            food = database.get_food_by_id(food_id)
            if food and food.get("provider_id"):
                database.create_notification(
                    food.get("provider_id"),
                    f"{receiver_name} requested your food: {food.get('food_name', '')}"
                )
        except Exception as e:
            print("PROVIDER NOTIFICATION ERROR:", e)

    if isinstance(result, dict):
        return JSONResponse(content=result)

    return JSONResponse(content={"success": True, "message": "Food request submitted successfully."})


@app.post("/api/request-food")
async def api_request_food(request: Request):
    return await process_food_request(request)


@app.post("/request-food")
async def request_food(request: Request):
    return await process_food_request(request)


# ============================================================
# FOOD REQUESTS PAGE & API
# ============================================================

def _filter_requests_for_user(raw_requests, user):
    filtered = []
    if user_has_role(user, "receiver"):
        for item in raw_requests:
            item = dict(item)
            if item.get("receiver_id") is not None:
                if str(item["receiver_id"]) == str(user["id"]):
                    filtered.append(item)
            elif str(item.get("receiver_name", "")).lower() == str(user["name"]).lower():
                filtered.append(item)
        return filtered

    if user_has_role(user, "provider"):
        for item in raw_requests:
            item = dict(item)
            provider_id = item.get("provider_id")
            if provider_id is not None and str(provider_id) == str(user["id"]):
                filtered.append(item)
        return filtered

    return [dict(item) for item in raw_requests]


@app.get("/food-requests", response_class=HTMLResponse)
async def food_requests_page(request: Request):
    user = require_login(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    try:
        requests_list = _filter_requests_for_user(database.get_food_requests(), user)
    except Exception:
        requests_list = []

    return render_page(
        request,
        ["food_requests.html", "food-requests.html", "requests.html"],
        {"user": user, "food_requests": requests_list, "requests": requests_list}
    )


@app.get("/api/food-requests")
async def api_food_requests(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})

    try:
        requests_list = _filter_requests_for_user(database.get_food_requests(), user)
    except Exception:
        requests_list = []

    return {"success": True, "requests": requests_list}


# ============================================================
# UPDATE FOOD REQUEST STATUS
# ============================================================

@app.post("/food-request/{request_id}/status")
async def update_food_request_status(request: Request, request_id: int):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "provider"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only providers can update requests."})

    conn = database.get_connection()
    try:
        row = conn.execute(
            """
            SELECT fr.id, fr.food_id, fr.status, f.provider_id
            FROM food_requests fr
            LEFT JOIN food f ON f.id = fr.food_id
            WHERE fr.id=?
            LIMIT 1
            """,
            (request_id,)
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return JSONResponse(status_code=404, content={"success": False, "message": "Food request not found."})

    if str(row["provider_id"]) != str(user["id"]):
        return JSONResponse(status_code=403, content={"success": False, "message": "You are not authorized to modify this request."})

    try:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            data = await request.json()
            status = str(data.get("status", "")).strip().lower()
        else:
            form = await request.form()
            status = str(form.get("status", "")).strip().lower()
    except Exception:
        status = ""

    if status not in ["accepted", "rejected"]:
        return JSONResponse(status_code=400, content={"success": False, "message": "Provider can only accept or reject a request."})

    try:
        result = database.update_food_request_status(request_id, status)
    except Exception as e:
        print("UPDATE REQUEST STATUS ERROR:", e)
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})

    try:
        conn = database.get_connection()
        try:
            receiver = conn.execute(
                "SELECT receiver_id FROM food_requests WHERE id=? LIMIT 1",
                (request_id,)
            ).fetchone()
        finally:
            conn.close()

        if receiver and receiver["receiver_id"]:
            database.create_notification(
                receiver["receiver_id"],
                f"Your food request has been {status}."
            )
    except Exception as e:
        print("RECEIVER NOTIFICATION ERROR:", e)

    return JSONResponse(content=result)


# ============================================================
# MARK FOOD COLLECTED
# ============================================================

@app.post("/food/{food_id}/collected")
async def mark_food_collected(request: Request, food_id: int):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})

    conn = database.get_connection()
    try:
        row = conn.execute(
            """
            SELECT fr.id, fr.receiver_id, fr.status, f.provider_id
            FROM food_requests fr
            JOIN food f ON f.id = fr.food_id
            WHERE fr.food_id=? AND fr.status='accepted'
            ORDER BY fr.id DESC
            LIMIT 1
            """,
            (food_id,)
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return JSONResponse(status_code=409, content={"success": False, "message": "This food does not have an accepted request."})
    if not user_has_role(user, "receiver"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only the requesting receiver can collect food."})
    if row["receiver_id"] is None or str(row["receiver_id"]) != str(user["id"]):
        return JSONResponse(status_code=403, content={"success": False, "message": "You are not authorized to collect this food."})

    try:
        result = database.mark_food_collected(food_id)
    except Exception as e:
        print("MARK COLLECTED ERROR:", e)
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})

    try:
        if row["provider_id"]:
            database.create_notification(
                row["provider_id"],
                "Your food has been collected successfully."
            )
    except Exception as e:
        print("PROVIDER COLLECTION NOTIFICATION ERROR:", e)

    return JSONResponse(content=result)


# ============================================================
# NOTIFICATIONS
# ============================================================

@app.get("/notifications")
async def notifications(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    try:
        items = database.get_notifications(user["id"])
    except Exception:
        items = []
    return {"success": True, "notifications": items}


@app.get("/notifications/count")
async def notification_count(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "count": 0})
    try:
        count = database.get_unread_notification_count(user["id"])
    except Exception:
        count = 0
    return {"success": True, "count": count}


@app.post("/notifications/{notification_id}/read")
async def mark_notification_read(request: Request, notification_id: int):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    try:
        result = database.mark_notification_read(notification_id, user["id"])
    except Exception as e:
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})
    return JSONResponse(content=result)


@app.post("/notifications/read-all")
async def mark_all_notifications_read(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    try:
        result = database.mark_all_notifications_read(user["id"])
    except Exception as e:
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})
    return JSONResponse(content=result)


# ============================================================
# RECEIVER LOCATION ROUTES
# ============================================================

@app.post("/receiver-location")
async def receiver_location(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "receiver"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only receivers can save location."})

    try:
        data = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"success": False, "message": "Invalid location data."})

    try:
        latitude, longitude = validate_coordinates(data.get("latitude"), data.get("longitude"))
        if latitude is None or longitude is None:
            raise ValueError("Latitude and longitude are required.")
    except ValueError as e:
        return JSONResponse(status_code=400, content={"success": False, "message": str(e)})

    try:
        database.save_receiver_location(user["id"], user["name"], latitude, longitude)
    except Exception as e:
        print("SAVE RECEIVER LOCATION ERROR:", e)
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})

    return JSONResponse(
        content={
            "success": True,
            "message": "Receiver location saved successfully.",
            "latitude": latitude,
            "longitude": longitude
        }
    )


@app.get("/receiver-location/{receiver_name}")
async def get_receiver_location(receiver_name: str):
    try:
        if hasattr(database, "get_receiver_location_by_name"):
            location = database.get_receiver_location_by_name(receiver_name)
        else:
            location = database.get_receiver_location(receiver_name)
    except Exception:
        location = None

    if not location:
        return JSONResponse(status_code=404, content={"success": False, "message": "Receiver location not found."})

    return {"success": True, "location": location}


@app.get("/my-location")
async def my_location(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})

    try:
        location = database.get_receiver_location(user["id"])
    except Exception:
        location = None

    if not location:
        return {"success": False, "message": "Location not saved yet."}

    return {"success": True, "location": location}


@app.get("/receiver-locations")
async def receiver_locations(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})

    try:
        locations = database.get_all_receiver_locations()
    except Exception:
        locations = []

    return {"success": True, "locations": locations}


@app.get("/nearby-receivers")
async def nearby_receivers(
    request: Request,
    food_latitude: float = Query(...),
    food_longitude: float = Query(...),
    radius: float = Query(10)
):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})

    if radius <= 0:
        radius = 10
    if radius > 100:
        radius = 100

    try:
        receivers = database.get_nearby_receivers(food_latitude, food_longitude, radius)
    except Exception as e:
        return JSONResponse(status_code=500, content={"success": False, "message": str(e)})

    return {"success": True, "radius_km": radius, "receivers": receivers}


# ============================================================
# USER APIS
# ============================================================

@app.get("/api/user/{user_id}")
async def api_user(request: Request, user_id: int):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})

    try:
        target_user = database.get_user_by_id(user_id)
    except Exception:
        target_user = None

    if not target_user:
        return JSONResponse(status_code=404, content={"success": False, "message": "User not found."})

    target_user = dict(target_user)
    target_user.pop("password_hash", None)
    return {"success": True, "user": target_user}


@app.get("/api/me")
async def api_me(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Not logged in."})

    user_dict = dict(user)
    user_dict.pop("password_hash", None)
    return {"success": True, "user": user_dict}


# ============================================================
# RULE-BASED AI MATCHING (FALLBACK)
# ============================================================

@app.get("/api/ai-matches")
async def ai_matches(
    request: Request,
    food_type: str = "Any Food",
    max_distance: float = 10,
    needed_quantity: str = ""
):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "receiver"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only receivers can use food matching."})

    try:
        location = database.get_receiver_location(user["id"])
    except Exception:
        location = None

    if not location:
        return JSONResponse(status_code=400, content={"success": False, "message": "Please share your location first."})

    try:
        receiver_lat = float(location["latitude"])
        receiver_lon = float(location["longitude"])
    except Exception:
        return JSONResponse(status_code=400, content={"success": False, "message": "Invalid receiver location."})

    try:
        foods = database.get_available_food()
    except Exception:
        foods = []

    matches = []
    for food in foods:
        try:
            food_lat = food.get("latitude")
            food_lon = food.get("longitude")
            if food_lat is None or food_lon is None:
                continue

            distance = database.calculate_distance_km(
                receiver_lat, receiver_lon, float(food_lat), float(food_lon)
            )
            if distance > max_distance:
                continue

            distance_score = max(0, 100 - (distance / max_distance) * 100)
            if not food_type or food_type.lower() == "any food":
                type_score = 70
            elif str(food.get("food_type", "")).lower() == food_type.lower():
                type_score = 100
            else:
                type_score = 25

            score = type_score * 0.6 + distance_score * 0.4
            matches.append({
                "food_id": food["id"],
                "food_name": food["food_name"],
                "food_type": food["food_type"],
                "quantity": food["quantity"],
                "provider_name": food["provider_name"],
                "distance_km": round(distance, 2),
                "latitude": food_lat,
                "longitude": food_lon,
                "score": round(score),
                "reason": "Matched using food type and distance."
            })
        except Exception as e:
            print("MATCH ERROR:", e)

    matches.sort(key=lambda item: item["score"], reverse=True)
    return {"success": True, "ai_enabled": False, "matches": matches}


# ============================================================
# GEMINI AI AGENT MATCHING & MULTI-AGENT ROUTES
# ============================================================

@app.get("/api/ai-agent-matches")
async def ai_agent_matches(
    request: Request,
    food_type: str = "Any Food",
    max_distance: float = 10,
    needed_quantity: str = ""
):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "receiver"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only receivers can use the AI agent."})

    try:
        max_distance = float(max_distance)
    except Exception:
        max_distance = 10
    if max_distance <= 0:
        max_distance = 10
    if max_distance > 50:
        max_distance = 50

    if not AI_AGENT_AVAILABLE:
        return JSONResponse(
            status_code=503,
            content={
                "success": False,
                "ai_enabled": False,
                "message": "AI agent is not available. Check ai_agent.py and installed packages."
            }
        )

    try:
        result = run_food_matching_agent(
            receiver_id=user["id"],
            food_type=food_type,
            max_distance_km=max_distance,
            needed_quantity=needed_quantity
        )
    except Exception as e:
        print("AI AGENT ERROR:", e)
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "ai_enabled": True,
                "message": "AI matching agent failed.",
                "error": str(e)
            }
        )

    return JSONResponse(content=result)


@app.post("/api/ai-receiver-matches")
async def ai_receiver_matches(request: Request, food_id: int, max_distance: float = 10):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "provider"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only providers can use the receiver selection agent."})

    if food_id <= 0:
        return JSONResponse(status_code=400, content={"success": False, "message": "Invalid food ID."})

    food = database.get_food_by_id(food_id)
    if not food:
        return JSONResponse(status_code=404, content={"success": False, "message": "Food listing not found."})

    food = dict(food)
    if food.get("provider_id") is None or str(food.get("provider_id")) != str(user["id"]):
        return JSONResponse(status_code=403, content={"success": False, "message": "You can only select receivers for your own food listings."})

    try:
        max_distance = max(0.1, min(float(max_distance), 50))
    except Exception:
        max_distance = 10

    if not AI_AGENT_AVAILABLE:
        return JSONResponse(status_code=503, content={"success": False, "ai_enabled": False, "message": "AI agent is not available."})

    try:
        result = run_receiver_selection_agent(food_id=food_id, max_distance_km=max_distance)
    except Exception as exc:
        print("AI RECEIVER SELECTION ERROR:", exc)
        return JSONResponse(status_code=500, content={"success": False, "ai_enabled": True, "message": "Receiver selection agent failed.", "error": str(exc)})

    return JSONResponse(content=result)


@app.post("/api/ai-notify-receivers")
async def ai_notify_receivers(
    request: Request,
    food_id: int,
    max_distance: float = 10,
    max_notifications: int = 3,
):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "provider"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only providers can trigger AI receiver notifications."})
    if food_id <= 0:
        return JSONResponse(status_code=400, content={"success": False, "message": "Invalid food ID."})

    food = database.get_food_by_id(food_id)
    if not food:
        return JSONResponse(status_code=404, content={"success": False, "message": "Food listing not found."})

    food = dict(food)
    if food.get("provider_id") is None or str(food.get("provider_id")) != str(user["id"]):
        return JSONResponse(status_code=403, content={"success": False, "message": "You can only send AI notifications for your own food listings."})

    try:
        max_distance = max(0.1, min(float(max_distance), 50))
    except Exception:
        max_distance = 10
    try:
        max_notifications = max(1, min(int(max_notifications), 5))
    except Exception:
        max_notifications = 3

    if not NOTIFICATION_AGENT_AVAILABLE or run_notification_agent is None:
        return JSONResponse(status_code=503, content={"success": False, "message": "Notification Agent is not available."})

    try:
        result = run_notification_agent(
            food_id=food_id,
            max_distance_km=max_distance,
            max_notifications=max_notifications,
        )
    except Exception as exc:
        print("AI NOTIFICATION AGENT ERROR:", exc)
        return JSONResponse(status_code=500, content={"success": False, "message": "AI notification agent failed.", "error": str(exc)})

    return JSONResponse(content=result)


@app.post("/api/ai-expiry-rescue")
async def ai_expiry_rescue(
    request: Request,
    food_id: int,
    max_distance: float = 10,
    notify: bool = True,
):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "provider"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only providers can use the Expiry / Rescue Agent."})
    if food_id <= 0:
        return JSONResponse(status_code=400, content={"success": False, "message": "Invalid food ID."})

    food = database.get_food_by_id(food_id)
    if not food:
        return JSONResponse(status_code=404, content={"success": False, "message": "Food listing not found."})

    food = dict(food)
    if food.get("provider_id") is None or str(food.get("provider_id")) != str(user["id"]):
        return JSONResponse(status_code=403, content={"success": False, "message": "You can only analyze your own food listings."})

    try:
        max_distance = max(0.1, min(float(max_distance), 50))
    except Exception:
        max_distance = 10

    if not EXPIRY_RESCUE_AGENT_AVAILABLE or analyze_food_expiry is None:
        return JSONResponse(status_code=503, content={"success": False, "message": "Expiry / Rescue Agent is not available."})

    try:
        result = analyze_food_expiry(
            food_id=food_id,
            max_distance_km=max_distance,
            notify=bool(notify),
        )
    except Exception as exc:
        print("AI EXPIRY / RESCUE ERROR:", exc)
        return JSONResponse(status_code=500, content={"success": False, "message": "Expiry / Rescue Agent failed.", "error": str(exc)})

    return JSONResponse(content=result)


@app.post("/api/ai-expiry-rescue-scan")
async def ai_expiry_rescue_scan(
    request: Request,
    max_distance: float = 10,
    notify: bool = True,
):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "provider"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only providers can run the Expiry / Rescue scan."})

    try:
        max_distance = max(0.1, min(float(max_distance), 50))
    except Exception:
        max_distance = 10

    if not EXPIRY_RESCUE_AGENT_AVAILABLE or scan_provider_foods is None:
        return JSONResponse(status_code=503, content={"success": False, "message": "Expiry / Rescue Agent is not available."})

    try:
        result = scan_provider_foods(
            provider_id=user["id"],
            max_distance_km=max_distance,
            notify=bool(notify),
        )
    except Exception as exc:
        print("AI EXPIRY / RESCUE SCAN ERROR:", exc)
        return JSONResponse(status_code=500, content={"success": False, "message": "Expiry / Rescue scan failed.", "error": str(exc)})

    return JSONResponse(content=result)


@app.post("/api/ai-multi-agent-workflow")
async def ai_multi_agent_workflow(
    request: Request,
    food_id: int,
    max_distance: float = 10,
    max_notifications: int = 3,
):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "provider"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only providers can run the multi-agent workflow."})
    if food_id <= 0:
        return JSONResponse(status_code=400, content={"success": False, "message": "Invalid food ID."})

    food = database.get_food_by_id(food_id)
    if not food:
        return JSONResponse(status_code=404, content={"success": False, "message": "Food listing not found."})

    food = dict(food)
    if food.get("provider_id") is None or str(food.get("provider_id")) != str(user["id"]):
        return JSONResponse(status_code=403, content={"success": False, "message": "You can only run the workflow for your own food listings."})
    if not MULTI_AGENT_WORKFLOW_AVAILABLE or run_multi_agent_workflow is None:
        return JSONResponse(status_code=503, content={"success": False, "message": "Multi-Agent Workflow is not available."})

    try:
        max_distance = max(0.1, min(float(max_distance), 50))
    except Exception:
        max_distance = 10
    try:
        max_notifications = max(1, min(int(max_notifications), 5))
    except Exception:
        max_notifications = 3

    try:
        result = run_multi_agent_workflow(
            food_id=food_id,
            provider_id=int(user["id"]),
            max_distance_km=max_distance,
            max_notifications=max_notifications,
        )
    except Exception as exc:
        print("AI MULTI-AGENT WORKFLOW ERROR:", exc)
        return JSONResponse(status_code=500, content={"success": False, "message": "Multi-Agent Workflow failed.", "error": str(exc)})

    return JSONResponse(content=result)


@app.post("/api/ai-multi-agent-workflow-scan")
async def ai_multi_agent_workflow_scan(
    request: Request,
    max_distance: float = 10,
    max_notifications: int = 3,
):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "provider"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only providers can run the multi-agent workflow."})
    if not MULTI_AGENT_WORKFLOW_AVAILABLE or run_provider_workflow_scan is None:
        return JSONResponse(status_code=503, content={"success": False, "message": "Multi-Agent Workflow is not available."})

    try:
        max_distance = max(0.1, min(float(max_distance), 50))
    except Exception:
        max_distance = 10
    try:
        max_notifications = max(1, min(int(max_notifications), 5))
    except Exception:
        max_notifications = 3

    try:
        result = run_provider_workflow_scan(
            provider_id=int(user["id"]),
            max_distance_km=max_distance,
            max_notifications=max_notifications,
        )
    except Exception as exc:
        print("AI MULTI-AGENT WORKFLOW SCAN ERROR:", exc)
        return JSONResponse(status_code=500, content={"success": False, "message": "Multi-Agent Workflow scan failed.", "error": str(exc)})

    return JSONResponse(content=result)


@app.get("/api/agent-dashboard")
async def api_agent_dashboard(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})
    if not user_has_role(user, "provider"):
        return JSONResponse(status_code=403, content={"success": False, "message": "Only providers can view the Agent Dashboard."})
    if not AGENT_DASHBOARD_AVAILABLE or get_agent_dashboard is None:
        return JSONResponse(status_code=503, content={"success": False, "message": "Agent Dashboard is unavailable."})

    try:
        result = get_agent_dashboard(int(user["id"]))
    except Exception as exc:
        print("AGENT DASHBOARD ERROR:", exc)
        return JSONResponse(status_code=500, content={"success": False, "message": "Agent Dashboard failed.", "error": str(exc)})

    if not result.get("success"):
        return JSONResponse(status_code=500, content=result)

    return JSONResponse(content=result)


# ============================================================
# PHASE 4 - ADMIN & IMPACT ANALYTICS
# ============================================================

try:
    from admin_dashboard import (
        get_admin_dashboard,
        get_admin_trends,
        get_admin_location_analytics,
        get_admin_performance_analytics,
        get_admin_impact_report,
        get_admin_date_range_report,
        get_admin_control_center,
        get_admin_data_quality,
        get_admin_user_directory,
        is_admin_user,
    )
    ADMIN_DASHBOARD_AVAILABLE = True
except Exception as e:
    print("ADMIN DASHBOARD IMPORT ERROR:", e)
    get_admin_dashboard = None
    get_admin_trends = None
    get_admin_location_analytics = None
    get_admin_performance_analytics = None
    get_admin_impact_report = None
    get_admin_date_range_report = None
    get_admin_control_center = None
    get_admin_data_quality = None
    get_admin_user_directory = None
    is_admin_user = None
    ADMIN_DASHBOARD_AVAILABLE = False


def require_admin(request: Request):
    user = require_login(request)
    if not user or not ADMIN_DASHBOARD_AVAILABLE or is_admin_user is None:
        return None
    try:
        return user if is_admin_user(user) else None
    except Exception:
        return None


@app.get("/admin", response_class=HTMLResponse)
async def admin_dashboard_page(request: Request):
    user = require_login(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if not ADMIN_DASHBOARD_AVAILABLE or is_admin_user is None:
        return HTMLResponse("<h2>Admin Dashboard unavailable.</h2>", status_code=503)
    try:
        if not is_admin_user(user):
            return HTMLResponse("<h2>403 - Admin access required.</h2>", status_code=403)
    except Exception:
        return HTMLResponse("<h2>403 - Admin access required.</h2>", status_code=403)

    return render_page(request, ["admin.html"], {"user": user})


@app.get("/api/admin/dashboard")
async def api_admin_dashboard(request: Request):
    user = require_admin(request)
    if not user:
        return JSONResponse(status_code=403, content={"success": False, "message": "Admin access required."})
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_dashboard is None:
        return JSONResponse(status_code=503, content={"success": False, "message": "Admin Dashboard unavailable."})
    result = get_admin_dashboard()
    if not result.get("success"):
        return JSONResponse(status_code=500, content=result)
    return JSONResponse(content=result)


@app.get("/api/admin/trends")
async def api_admin_trends(request: Request, start_date: str = "", end_date: str = ""):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_trends is None:
        return JSONResponse({"success": False, "message": "Advanced analytics unavailable."}, status_code=503)
    if len(start_date) > 10 or len(end_date) > 10:
        return JSONResponse({"success": False, "message": "Invalid date range."}, status_code=400)
    try:
        result = get_admin_trends(start_date=start_date.strip() or None, end_date=end_date.strip() or None)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        return JSONResponse({"success": False, "message": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Trend analytics failed: {exc}"}, status_code=500)


@app.get("/api/admin/location-analytics")
async def api_admin_location_analytics(
    request: Request,
    start_date: str = "",
    end_date: str = "",
    top_n: int = 12,
):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_location_analytics is None:
        return JSONResponse({"success": False, "message": "Location analytics unavailable."}, status_code=503)
    if len(start_date) > 10 or len(end_date) > 10:
        return JSONResponse({"success": False, "message": "Invalid date range."}, status_code=400)
    if top_n < 3 or top_n > 50:
        return JSONResponse({"success": False, "message": "top_n must be between 3 and 50."}, status_code=400)
    try:
        result = get_admin_location_analytics(
            start_date=start_date.strip() or None,
            end_date=end_date.strip() or None,
            top_n=top_n,
        )
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        return JSONResponse({"success": False, "message": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Location analytics failed: {exc}"}, status_code=500)


@app.get("/api/admin/performance")
async def api_admin_performance(
    request: Request,
    start_date: str = "",
    end_date: str = "",
    top_n: int = 20,
):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_performance_analytics is None:
        return JSONResponse({"success": False, "message": "Performance analytics unavailable."}, status_code=503)
    if len(start_date) > 10 or len(end_date) > 10:
        return JSONResponse({"success": False, "message": "Invalid date range."}, status_code=400)
    if top_n < 5 or top_n > 100:
        return JSONResponse({"success": False, "message": "top_n must be between 5 and 100."}, status_code=400)
    try:
        result = get_admin_performance_analytics(
            start_date=start_date.strip() or None,
            end_date=end_date.strip() or None,
            top_n=top_n,
        )
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        return JSONResponse({"success": False, "message": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Performance analytics failed: {exc}"}, status_code=500)


@app.get("/api/admin/report")
async def api_admin_report(
    request: Request,
    start_date: str = "",
    end_date: str = "",
    top_n: int = 20,
):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_impact_report is None:
        return JSONResponse({"success": False, "message": "Impact reporting unavailable."}, status_code=503)
    if len(start_date) > 10 or len(end_date) > 10:
        return JSONResponse({"success": False, "message": "Invalid date range."}, status_code=400)
    if top_n < 5 or top_n > 100:
        return JSONResponse({"success": False, "message": "top_n must be between 5 and 100."}, status_code=400)
    try:
        result = get_admin_impact_report(
            start_date=start_date.strip() or None,
            end_date=end_date.strip() or None,
            top_n=top_n,
        )
        if not result.get("success"):
            return JSONResponse(result, status_code=500)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        return JSONResponse({"success": False, "message": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Impact report failed: {exc}"}, status_code=500)


def _csv_escape(value):
    text = "" if value is None else str(value)
    if any(ch in text for ch in [",", '"', "\n", "\r"]):
        return '"' + text.replace('"', '""') + '"'
    return text


def _csv_response(filename, headers, rows):
    lines = [",".join(_csv_escape(h) for h in headers)]
    for row in rows:
        lines.append(",".join(_csv_escape(v) for v in row))
    body = "\n".join(lines) + "\n"
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/admin/date-range-report")
async def api_admin_date_range_report(
    request: Request,
    start_date: str = "",
    end_date: str = "",
    preset: str = "",
    compare: bool = True,
    top_n: int = 20,
):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_date_range_report is None:
        return JSONResponse({"success": False, "message": "Date-range reporting unavailable."}, status_code=503)
    if len(start_date) > 10 or len(end_date) > 10 or len(preset) > 30:
        return JSONResponse({"success": False, "message": "Invalid date-range parameters."}, status_code=400)
    if top_n < 5 or top_n > 100:
        return JSONResponse({"success": False, "message": "top_n must be between 5 and 100."}, status_code=400)
    try:
        result = get_admin_date_range_report(
            start_date=start_date.strip() or None,
            end_date=end_date.strip() or None,
            preset=preset.strip() or None,
            compare=bool(compare),
            top_n=top_n,
        )
        if not result.get("success"):
            return JSONResponse(result, status_code=500)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        return JSONResponse({"success": False, "message": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Date-range report failed: {exc}"}, status_code=500)


@app.get("/api/admin/export/date-range.csv")
async def api_admin_export_date_range(
    request: Request,
    start_date: str = "",
    end_date: str = "",
    preset: str = "",
):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_date_range_report is None:
        return JSONResponse({"success": False, "message": "Date-range reporting unavailable."}, status_code=503)
    if len(start_date) > 10 or len(end_date) > 10 or len(preset) > 30:
        return JSONResponse({"success": False, "message": "Invalid date-range parameters."}, status_code=400)
    try:
        report = get_admin_date_range_report(
            start_date=start_date.strip() or None,
            end_date=end_date.strip() or None,
            preset=preset.strip() or None,
            compare=True,
            top_n=20,
        )
        if not report.get("success"):
            return JSONResponse(report, status_code=500)
        s = report.get("summary", {})
        p = report.get("previous_summary") or {}
        rows = [
            ["Report", "FoodLoop AI Phase 4.6 Date-Range Report"],
            ["Range", report.get("range", {}).get("label", "")],
            ["Start Date", report.get("range", {}).get("start", "")],
            ["End Date", report.get("range", {}).get("end", "")],
            ["Days", report.get("range", {}).get("days", "")],
            [],
            ["Metric", "Current", "Previous", "Change %"],
        ]
        for key, label in [
            ("food_listings", "Food Listings"),
            ("food_rescued", "Food Rescued"),
            ("food_expired", "Food Expired"),
            ("quantity_posted", "Quantity Posted"),
            ("quantity_rescued", "Quantity Rescued"),
            ("requests", "Requests"),
            ("collected_requests", "Collected Requests"),
            ("collection_rate", "Collection Rate %"),
            ("new_users", "New Users"),
            ("ai_notifications", "AI Notifications"),
            ("rescue_rate", "Rescue Rate %"),
        ]:
            rows.append([label, s.get(key, 0), p.get(key, 0), report.get("comparison", {}).get(key, {}).get("change_percent", 0)])
        rows.append([])
        rows.append(["Date", "Posted", "Rescued", "Requests", "Collected Requests"])
        for item in report.get("daily", []):
            rows.append([item.get("date"), item.get("posted", 0), item.get("rescued", 0), item.get("requests", 0), item.get("collected", 0)])
        return _csv_response("foodloop_phase4_6_date_range_report.csv", rows[0], rows[1:])
    except ValueError as exc:
        return JSONResponse({"success": False, "message": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Date-range CSV export failed: {exc}"}, status_code=500)


@app.get("/api/admin/export/performance.csv")
async def api_admin_export_performance(request: Request, start_date: str = "", end_date: str = ""):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_performance_analytics is None:
        return JSONResponse({"success": False, "message": "Performance analytics unavailable."}, status_code=503)
    if len(start_date) > 10 or len(end_date) > 10:
        return JSONResponse({"success": False, "message": "Invalid date range."}, status_code=400)
    try:
        data = get_admin_performance_analytics(
            start_date=start_date.strip() or None,
            end_date=end_date.strip() or None,
            top_n=100,
        )
        if not data.get("success"):
            return JSONResponse(data, status_code=500)

        rows = []
        for item in data.get("providers", []):
            rows.append([
                "Provider",
                item.get("provider"),
                item.get("email"),
                item.get("food_listings"),
                item.get("rescued"),
                item.get("expired"),
                item.get("requests"),
                item.get("collected_requests"),
                item.get("rescue_rate"),
                item.get("request_conversion"),
                item.get("performance_score"),
            ])
        for item in data.get("receivers", []):
            rows.append([
                "Receiver",
                item.get("receiver"),
                item.get("email"),
                "",
                "",
                "",
                item.get("requests"),
                item.get("collected"),
                item.get("success_rate"),
                item.get("acceptance_rate"),
                item.get("performance_score"),
            ])

        headers = [
            "Role",
            "Name",
            "Email",
            "Food Listings",
            "Rescued Food",
            "Expired Food",
            "Requests",
            "Collected",
            "Rescue/Success Rate %",
            "Conversion/Acceptance Rate %",
            "Performance Score",
        ]
        return _csv_response("foodloop_provider_receiver_performance.csv", headers, rows)
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"CSV export failed: {exc}"}, status_code=500)


@app.get("/api/admin/export/trends.csv")
async def api_admin_export_trends(request: Request, start_date: str = "", end_date: str = ""):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_trends is None:
        return JSONResponse({"success": False, "message": "Trend analytics unavailable."}, status_code=503)
    if len(start_date) > 10 or len(end_date) > 10:
        return JSONResponse({"success": False, "message": "Invalid date range."}, status_code=400)
    try:
        data = get_admin_trends(start_date=start_date.strip() or None, end_date=end_date.strip() or None)
        if not data.get("success"):
            return JSONResponse(data, status_code=500)

        rows = []
        labels = data.get("labels", []) or []
        series = [
            ("food_posted", (data.get("food", {}) or {}).get("posted", [])),
            ("food_rescued", (data.get("food", {}) or {}).get("rescued", [])),
            ("food_expired", (data.get("food", {}) or {}).get("expired", [])),
            ("rescued_quantity", (data.get("food", {}) or {}).get("rescued_quantity", [])),
            ("requests_total", (data.get("requests", {}) or {}).get("total", [])),
            ("requests_collected", (data.get("requests", {}) or {}).get("collected", [])),
            ("requests_pending", (data.get("requests", {}) or {}).get("pending", [])),
            ("users_registered", (data.get("users", {}) or {}).get("registered", [])),
            ("notifications_total", (data.get("notifications", {}) or {}).get("total", [])),
            ("notifications_ai", (data.get("notifications", {}) or {}).get("ai", [])),
        ]
        for metric, values in series:
            for index, label in enumerate(labels):
                value = values[index] if index < len(values) else 0
                rows.append([metric, label, value])

        return _csv_response("foodloop_monthly_trends.csv", ["Metric", "Period", "Value"], rows)
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Trend CSV export failed: {exc}"}, status_code=500)


@app.get("/api/admin/export/summary.csv")
async def api_admin_export_summary(request: Request, start_date: str = "", end_date: str = ""):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_impact_report is None:
        return JSONResponse({"success": False, "message": "Impact reporting unavailable."}, status_code=503)
    if len(start_date) > 10 or len(end_date) > 10:
        return JSONResponse({"success": False, "message": "Invalid date range."}, status_code=400)
    try:
        report = get_admin_impact_report(
            start_date=start_date.strip() or None,
            end_date=end_date.strip() or None,
            top_n=20,
        )
        if not report.get("success"):
            return JSONResponse(report, status_code=500)

        dashboard = report.get("dashboard", {})
        food = dashboard.get("food", {})
        users = dashboard.get("users", {})
        requests = dashboard.get("requests", {})
        notifications = dashboard.get("notifications", {})
        performance = report.get("performance", {}).get("summary", {})
        location = report.get("location", {}).get("summary", {})

        rows = [
            ["Report Generated", report.get("generated_at", "")],
            ["Start Date", start_date or "All"],
            ["End Date", end_date or "All"],
            ["Total Food Listings", food.get("total", 0)],
            ["Available Food", food.get("available", 0)],
            ["Food Rescued", food.get("collected", 0)],
            ["Rescue Queue", food.get("rescue", 0)],
            ["Critical Food", food.get("critical", 0)],
            ["Total Requests", requests.get("total", 0)],
            ["Pending Requests", requests.get("pending", 0)],
            ["Collected Requests", requests.get("collected", 0)],
            ["Collection Success Rate %", requests.get("success_rate", 0)],
            ["Providers", users.get("providers", 0)],
            ["Receivers", users.get("receivers", 0)],
            ["AI Notifications", notifications.get("ai", 0)],
            ["Geo-tagged Food", location.get("geo_tagged_food", 0)],
            ["Receiver Locations", location.get("receiver_locations", 0)],
            ["Performance Providers", performance.get("providers", 0)],
            ["Performance Receivers", performance.get("receivers", 0)],
            ["Top Provider", performance.get("top_provider", "")],
            ["Top Receiver", performance.get("top_receiver", "")],
            ["Overall Collection Rate %", performance.get("overall_collection_rate", 0)],
        ]
        return _csv_response("foodloop_impact_summary.csv", ["Metric", "Value"], rows)
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Summary CSV export failed: {exc}"}, status_code=500)


@app.get("/api/admin/impact")
async def api_admin_impact(request: Request):
    return await api_admin_dashboard(request)


@app.get("/api/admin/control-center")
async def api_admin_control_center(request: Request):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_control_center is None:
        return JSONResponse({"success": False, "message": "Admin control center unavailable."}, status_code=503)
    try:
        result = get_admin_control_center()
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Control center failed: {exc}"}, status_code=500)


@app.get("/api/admin/data-quality")
async def api_admin_data_quality(request: Request):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_data_quality is None:
        return JSONResponse({"success": False, "message": "Data quality audit unavailable."}, status_code=503)
    try:
        result = get_admin_data_quality()
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Data quality audit failed: {exc}"}, status_code=500)


@app.get("/api/admin/users")
async def api_admin_users(
    request: Request,
    search: str = "",
    role: str = "",
    limit: int = 100,
):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_user_directory is None:
        return JSONResponse({"success": False, "message": "User directory unavailable."}, status_code=503)
    if len(search) > 100 or len(role) > 20:
        return JSONResponse({"success": False, "message": "Invalid search parameters."}, status_code=400)
    role = role.strip().lower()
    if role and role not in {"provider", "receiver"}:
        return JSONResponse({"success": False, "message": "Role must be provider or receiver."}, status_code=400)
    if limit < 1 or limit > 500:
        return JSONResponse({"success": False, "message": "limit must be between 1 and 500."}, status_code=400)
    try:
        result = get_admin_user_directory(search=search.strip(), role=role, limit=limit)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"User directory failed: {exc}"}, status_code=500)


@app.get("/api/admin/export/impact.csv")
async def api_admin_export_impact(request: Request):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_control_center is None:
        return JSONResponse({"success": False, "message": "Impact export unavailable."}, status_code=503)
    try:
        report = get_admin_control_center()
        if not report.get("success"):
            return JSONResponse(report, status_code=500)
        i = report.get("impact", {})
        system = report.get("system", {})
        rows = [
            ["FoodLoop AI", "Phase 4.7 Admin Impact Report"],
            ["Generated At", report.get("generated_at", "")],
            [],
            ["Metric", "Value"],
            ["Impact Index", i.get("impact_index", 0)],
            ["Food Listings", i.get("food_listings", 0)],
            ["Available Food", i.get("food_available", 0)],
            ["Food Rescued", i.get("food_rescued", 0)],
            ["Food Expired", i.get("food_expired", 0)],
            ["Quantity Posted", i.get("quantity_posted", 0)],
            ["Quantity Rescued", i.get("quantity_rescued", 0)],
            ["Estimated Meals Rescued", i.get("estimated_meals_rescued", 0)],
            ["Rescue Rate %", i.get("rescue_rate", 0)],
            ["Total Requests", i.get("request_total", 0)],
            ["Collected Requests", i.get("requests_collected", 0)],
            ["Accepted Requests", i.get("requests_accepted", 0)],
            ["Rejected Requests", i.get("requests_rejected", 0)],
            ["Pending Requests", i.get("requests_pending", 0)],
            ["Collection Rate %", i.get("collection_rate", 0)],
            ["Providers", i.get("providers", 0)],
            ["Receivers", i.get("receivers", 0)],
            ["Receiver Locations", i.get("receiver_locations", 0)],
            ["AI Notifications", i.get("ai_notifications", 0)],
            ["System Score", system.get("system_score", 0)],
            ["Data Quality Critical", system.get("data_quality_critical", 0)],
            ["Data Quality Warnings", system.get("data_quality_warnings", 0)],
        ]
        return _csv_response("foodloop_phase4_7_impact.csv", rows[0], rows[1:])
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"Impact CSV export failed: {exc}"}, status_code=500)


@app.get("/api/admin/export/users.csv")
async def api_admin_export_users(request: Request):
    user = require_admin(request)
    if not user:
        return JSONResponse({"success": False, "message": "Admin access required."}, status_code=403)
    if not ADMIN_DASHBOARD_AVAILABLE or get_admin_user_directory is None:
        return JSONResponse({"success": False, "message": "User export unavailable."}, status_code=503)
    try:
        result = get_admin_user_directory(limit=500)
        rows = [["ID", "Name", "Email", "Role", "Created At"]]
        for item in result.get("users", []):
            rows.append([item.get("id", ""), item.get("name", ""), item.get("email", ""), item.get("role", ""), item.get("created_at", "")])
        return _csv_response("foodloop_phase4_7_users.csv", rows[0], rows[1:])
    except Exception as exc:
        return JSONResponse({"success": False, "message": f"User CSV export failed: {exc}"}, status_code=500)


# ============================================================
# AI AGENT STATUS & HEALTH CHECK
# ============================================================

@app.get("/api/ai-agent-status")
async def ai_agent_status(request: Request):
    user = require_login(request)
    if not user:
        return JSONResponse(status_code=401, content={"success": False, "message": "Please login first."})

    return {
        "success": True,
        "ai_agent_available": AI_AGENT_AVAILABLE,
        "notification_agent_available": NOTIFICATION_AGENT_AVAILABLE,
        "expiry_rescue_agent_available": EXPIRY_RESCUE_AGENT_AVAILABLE,
        "multi_agent_workflow_available": MULTI_AGENT_WORKFLOW_AVAILABLE,
        "gemini_api_key_configured": bool(os.getenv("GEMINI_API_KEY")),
        "admin_dashboard_available": ADMIN_DASHBOARD_AVAILABLE
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "application": "FoodLoop AI",
        "ai_agent": AI_AGENT_AVAILABLE,
        "notification_agent": NOTIFICATION_AGENT_AVAILABLE,
        "expiry_rescue_agent": EXPIRY_RESCUE_AGENT_AVAILABLE,
        "multi_agent_workflow": MULTI_AGENT_WORKFLOW_AVAILABLE,
        "admin_dashboard": ADMIN_DASHBOARD_AVAILABLE
    }


# ============================================================
# STARTUP MESSAGE
# ============================================================

@app.on_event("startup")
async def startup_event():
    print("")
    print("==============================================")
    print("          FOODLOOP AI STARTED")
    print("==============================================")
    print("AI Agent Available:", AI_AGENT_AVAILABLE)
    print("Notification Agent Available:", NOTIFICATION_AGENT_AVAILABLE)
    print("Expiry / Rescue Agent Available:", EXPIRY_RESCUE_AGENT_AVAILABLE)
    print("Multi-Agent Workflow Available:", MULTI_AGENT_WORKFLOW_AVAILABLE)
    print("Agent Dashboard Available:", AGENT_DASHBOARD_AVAILABLE)
    print("Gemini API Key:", bool(os.getenv("GEMINI_API_KEY")))
    print("==============================================")
    print("")


# ============================================================
# RUN DIRECTLY
# ============================================================

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)