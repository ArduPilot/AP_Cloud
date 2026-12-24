"""Server-rendered pages (Jinja2 + htmx), one module per page.

``common`` has the shared Jinja setup and helpers, ``rows`` the grid rows and columns that several pages show.
Each page module owns its routes and the details panel below its grid."""
from fastapi import APIRouter

from app.routers.ui import admin, dashboard, files, flights, language, logs, share, upload, vehicles

router = APIRouter()
# the order is the order routes are matched in
for page in (dashboard, flights, files, share, upload, vehicles, admin, logs, language):
    router.include_router(page.router)
