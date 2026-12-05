"""Owner consent and token storage. The MCP SDK implements the OAuth routes and PKCE."""
from contextlib import closing, contextmanager
from hashlib import sha256
from hmac import compare_digest
from html import escape
from urllib.parse import parse_qs, urlsplit
import json
import re
import secrets
import sqlite3
import time

from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError, RefreshToken,
    RegistrationError, TokenError, construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.responses import HTMLResponse, RedirectResponse


SCOPE = "figcraft"
SUBJECT = "frai-owner"
ACCESS_TTL = 3600
REFRESH_TTL = 30 * 86400
REPLAY_TTL = 120
CHATGPT_CALLBACK = re.compile(r"/(?:connector_platform_oauth_redirect|connector/oauth/[\w-]+)")


def digest(value):
    return sha256(value.encode()).hexdigest()


def now():
    return int(time.time())


class OwnerOAuth:
    def __init__(self, issuer, state, login_key, callbacks, *, allow_chatgpt=True):
        self.issuer = issuer
        self.resource = issuer + "/mcp"
        self.login_key = login_key
        self.callbacks = frozenset(callbacks)
        self.allow_chatgpt = allow_chatgpt
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if state.stat().st_mode & 0o077:
            raise ValueError("El estado OAuth requiere permisos 0700")
        self.db_file = state / "oauth.sqlite"
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS clients (id TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS pending
                    (id TEXT PRIMARY KEY, client TEXT NOT NULL, value TEXT NOT NULL,
                     expires INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS codes
                    (id TEXT PRIMARY KEY, client TEXT NOT NULL, value TEXT NOT NULL, expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS tokens
                    (id TEXT PRIMARY KEY, client TEXT NOT NULL, grant_id TEXT NOT NULL,
                     kind TEXT NOT NULL, expires INTEGER NOT NULL, resource TEXT NOT NULL);
            """)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.db_file, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def permitted_callback(self, callback):
        if callback in self.callbacks:
            return True
        url = urlsplit(callback)
        return bool(self.allow_chatgpt and url.scheme == "https" and url.netloc == "chatgpt.com"
                    and CHATGPT_CALLBACK.fullmatch(url.path) and not (url.query or url.fragment))

    async def register_client(self, client_info):
        if not all(self.permitted_callback(str(uri)) for uri in client_info.redirect_uris):
            raise RegistrationError("invalid_redirect_uri", "Callback fuera de los clientes autorizados")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM clients").fetchone()[0] >= 128:
                raise RegistrationError("invalid_client_metadata", "Límite de clientes registrado")
            db.execute("INSERT INTO clients VALUES(?,?)", (client_info.client_id, client_info.model_dump_json()))

    async def get_client(self, client_id):
        with self.db() as db:
            row = db.execute("SELECT value FROM clients WHERE id=?", (client_id,)).fetchone()
        return OAuthClientInformationFull.model_validate_json(row["value"]) if row else None

    async def authorize(self, client, params):
        if not self.permitted_callback(str(params.redirect_uri)):
            raise AuthorizeError("invalid_request", "Callback no autorizado")
        if params.resource not in {None, self.resource}:
            raise AuthorizeError("invalid_target", "Recurso distinto al MCP FigCraft")
        if not params.code_challenge:
            raise AuthorizeError("invalid_request", "PKCE es obligatorio")
        request = secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM pending WHERE expires<=?", (now(),))
            if db.execute("SELECT count(*) FROM pending").fetchone()[0] >= 256:
                raise AuthorizeError("temporarily_unavailable", "Hay demasiadas solicitudes pendientes")
            db.execute("INSERT INTO pending(id,client,value,expires) VALUES(?,?,?,?)",
                       (digest(request), client.client_id, params.model_dump_json(), now() + 600))
        return f"{self.issuer}/oauth/login?request={request}"

    def page(self, body, status=200, redirect_origin=None):
        # Chrome applies form-action to the redirect that follows the POST, so the
        # client callback origin must be allowed or the browser never returns to it.
        targets = "'self'" + (f" {redirect_origin}" if redirect_origin else "")
        return HTMLResponse(
            '<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width, initial-scale=1"><title>Frai FigCraft</title>'
            '<h1>Conectar Frai FigCraft</h1>' + body + '</html>', status_code=status,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                     "Content-Security-Policy": f"default-src 'none'; frame-ancestors 'none'; form-action {targets}",
                     "X-Frame-Options": "DENY"},
        )

    async def login(self, request):
        submitted = request.method == "POST"
        if submitted:
            raw = await request.body()
            if len(raw) > 4096:
                return self.page("<p>Solicitud demasiado grande.</p>", 413)
            try:
                form = parse_qs(raw.decode(), max_num_fields=3)
            except ValueError:
                return self.page("<p>Solicitud inválida.</p>", 400)
            request_id = form.get("request", [""])[0]
            key = form.get("key", [""])[0]
        else:
            request_id = request.query_params.get("request", "")
        with self.db() as db:
            if submitted:
                db.execute("BEGIN IMMEDIATE")
            pending = db.execute("SELECT * FROM pending WHERE id=? AND expires>?",
                                 (digest(request_id), now())).fetchone()
            if not pending or pending["attempts"] >= 5:
                return self.page("<p>La solicitud venció. Vuelve a conectar desde el cliente.</p>", 400)
            params = AuthorizationParams.model_validate_json(pending["value"])
            if not submitted:
                client = db.execute("SELECT value FROM clients WHERE id=?", (pending["client"],)).fetchone()
                if client is None:
                    return self.page("<p>El cliente ya no está registrado.</p>", 400)
                name = OAuthClientInformationFull.model_validate_json(client["value"]).client_name or "Cliente MCP"
                redirect = urlsplit(str(params.redirect_uri))
                redirect_host = redirect.netloc
                redirect_origin = f"{redirect.scheme}://{redirect.netloc}"
                return self.page(
                    f"<p><strong>{escape(name)}</strong> pide acceso al espacio de diseño de Frai. "
                    f"La autorización volverá a <strong>{escape(redirect_host)}</strong>.</p>"
                    f'<form method="post" action="{escape(urlsplit(self.issuer).path)}/oauth/login">'
                    f'<input type="hidden" name="request" value="{escape(request_id)}">'
                    '<label>Llave de acceso de Frai FigCraft '
                    '<input name="key" type="password" autocomplete="off" required></label>'
                    '<button type="submit">Autorizar</button></form>',
                    redirect_origin=redirect_origin,
                )
            if not compare_digest(key.encode(), self.login_key):
                db.execute("UPDATE pending SET attempts=attempts+1 WHERE id=?", (digest(request_id),))
                return self.page("<p>Llave incorrecta. Usa Atrás y vuelve a intentar.</p>", 401)
            # A password manager may submit the form and the person may click too. Keep the
            # request for a short replay window so the last response still redirects back.
            db.execute("UPDATE pending SET expires=MIN(expires, ?) WHERE id=?",
                       (now() + REPLAY_TTL, digest(request_id)))
            db.execute("DELETE FROM codes WHERE expires<=?", (now(),))
            code = secrets.token_urlsafe(32)
            grant = AuthorizationCode(
                code=digest(code), scopes=[SCOPE], expires_at=now() + 180, client_id=pending["client"],
                code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=self.resource, subject=SUBJECT,
            )
            db.execute("INSERT INTO codes VALUES(?,?,?,?)",
                       (digest(code), pending["client"], grant.model_dump_json(), int(grant.expires_at)))
        url = construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)
        return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})

    async def load_authorization_code(self, client, authorization_code):
        with self.db() as db:
            row = db.execute("SELECT value FROM codes WHERE id=? AND client=? AND expires>?",
                             (digest(authorization_code), client.client_id, now())).fetchone()
        if row is None:
            return None
        return AuthorizationCode.model_validate_json(row["value"]).model_copy(update={"code": authorization_code})

    def issue(self, db, client_id):
        grant = secrets.token_urlsafe(24)
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        db.execute("DELETE FROM tokens WHERE expires<=?", (now(),))
        db.executemany("INSERT INTO tokens VALUES(?,?,?,?,?,?)", [
            (digest(access), client_id, grant, "access", now() + ACCESS_TTL, self.resource),
            (digest(refresh), client_id, grant, "refresh", now() + REFRESH_TTL, self.resource),
        ])
        return OAuthToken(access_token=access, refresh_token=refresh, expires_in=ACCESS_TTL,
                          token_type="Bearer", scope=SCOPE)

    async def exchange_authorization_code(self, client, authorization_code):
        with self.db() as db:
            consumed = db.execute("DELETE FROM codes WHERE id=? AND client=? AND expires>?",
                                  (digest(authorization_code.code), client.client_id, now()))
            if consumed.rowcount != 1 or authorization_code.resource != self.resource:
                raise TokenError("invalid_grant", "Código vencido o consumido")
            return self.issue(db, client.client_id)

    def lookup(self, token, kind):
        with self.db() as db:
            return db.execute("SELECT * FROM tokens WHERE id=? AND kind=? AND resource=? AND expires>?",
                              (digest(token), kind, self.resource, now())).fetchone()

    async def load_access_token(self, token):
        row = self.lookup(token, "access")
        if row:
            return AccessToken(token=token, client_id=row["client"], scopes=[SCOPE],
                               expires_at=row["expires"], resource=self.resource, subject=SUBJECT)
        return None

    async def load_refresh_token(self, client, refresh_token):
        row = self.lookup(refresh_token, "refresh")
        if row and row["client"] == client.client_id:
            return RefreshToken(token=refresh_token, client_id=row["client"], scopes=[SCOPE],
                                expires_at=row["expires"], resource=self.resource, subject=SUBJECT)
        return None

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT grant_id FROM tokens WHERE id=? AND kind='refresh' AND client=? AND resource=? AND expires>?",
                (digest(refresh_token.token), client.client_id, self.resource, now()),
            ).fetchone()
            if not row or set(scopes) - {SCOPE}:
                raise TokenError("invalid_grant", "Refresh inválido o consumido")
            db.execute("DELETE FROM tokens WHERE grant_id=?", (row["grant_id"],))
            return self.issue(db, client.client_id)

    async def revoke_token(self, token):
        with self.db() as db:
            db.execute("DELETE FROM tokens WHERE grant_id=(SELECT grant_id FROM tokens WHERE id=?)",
                       (digest(token.token),))
