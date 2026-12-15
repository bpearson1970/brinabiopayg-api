# main.py
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from core.config import UNDER_MAINTENANCE, SHOW_DOCS
from core.lifespan import lifespan

from routers.general import router as general_router
from routers.onboard import router as onboard_router
from routers.email import router as email_router
from routers.comm import router as comm_router
from routers.portal_auth import router as portal_auth_router

from apscheduler.schedulers.background import BackgroundScheduler
from jobs.submission_daily_digest import run_daily_digest_job

# --------------------------------------------------
# APP INITIALIZATION
# --------------------------------------------------
app = FastAPI(
    lifespan=lifespan,
    docs_url="/docs" if SHOW_DOCS else None,
    redoc_url="/redoc" if SHOW_DOCS else None,
    openapi_url="/openapi.json" if SHOW_DOCS else None,
)

app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

# --------------------------------------------------
# MAINTENANCE MIDDLEWARE
# --------------------------------------------------
@app.middleware("http")
async def maintenance_middleware(request: Request, call_next):
    if UNDER_MAINTENANCE and request.url.path != "/version.json":
        # Check if the client expects HTML (browser) or JSON (API call)
        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            return templates.TemplateResponse(
                request=request,
                name="maintenance.html", # or your maintenance template filename
                status_code=503,
                context={"request": request}
            )
        return JSONResponse(
            status_code=503,
            content={"message": "System under maintenance. Please try again shortly."},
        )
    return await call_next(request)


# --------------------------------------------------
# ROUTER REGISTRATIONS
# --------------------------------------------------
app.include_router(general_router)
app.include_router(onboard_router)
app.include_router(email_router)
app.include_router(comm_router)
app.include_router(portal_auth_router)

# --------------------------------------------------
# ROUTING CODE
# --------------------------------------------------

@app.get("/portal/dashboard", include_in_schema=False)
def portal_dashboard_alias(request: Request):
    from routers.portal_auth import show_dashboard
    return show_dashboard(request)

# --------------------------------------------------
# SCHEDULING FOR PAYG SUBMISSIONS DAILY DIGEST
# --------------------------------------------------
@app.on_event("startup")
def start_scheduler():
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        run_daily_digest_job,
        "cron",
        hour=7,
        minute=0,
        misfire_grace_time=3600
    )
    scheduler.start()
    print("[SCHEDULER] Daily digest scheduled for 07:00 GMT (UTC)", flush=True)
