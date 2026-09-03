from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse

# Diese Pfade sind bewusst OHNE Login erreichbar:
#  - /healthz: wird vom Install-Script fuer den Verifikations-Check
#    verwendet und liefert keine sensiblen Daten.
#  - /login: sonst koennte man sich nie einloggen.
#  - /static/*: CSS fuer die Login-Seite selbst muss ladbar sein, enthaelt
#    keine Nutzerdaten.
#  - /emergency/*: Bestaetigen-/Abbrechen-Links aus Telegram-Notfall-
#    nachrichten - Sicherheit hier ueber einen unratbaren Token in der
#    URL (siehe EscalationEvent.confirm_token), NICHT ueber Login, damit
#    Angehoerige direkt aus der Nachricht heraus reagieren koennen ohne
#    sich vorher einzuloggen.
PUBLIC_PATHS = {"/login", "/healthz"}
PUBLIC_PREFIXES = ("/static/", "/emergency/")


class AuthMiddleware(BaseHTTPMiddleware):
    """Verlangt fuer alle Routen ausser der obigen Ausnahmeliste eine
    authentifizierte Session. Greift NACH SessionMiddleware in der Kette
    (siehe app/main.py - Reihenfolge der add_middleware()-Aufrufe ist
    dafuer relevant), damit request.session hier bereits befuellt ist."""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES):
            return await call_next(request)

        if not request.session.get("authenticated"):
            return RedirectResponse(url=f"/login?next={path}", status_code=303)

        return await call_next(request)
