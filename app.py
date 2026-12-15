#!/usr/bin/env python3
"""Cuentas claras: finanzas personales y de negocio con base de datos SQLite y multiusuario.

Solo usa la biblioteca estándar de Python (3.9 o superior). Para arrancar:

    python3 app.py

y abre http://127.0.0.1:8000 en el navegador.

Variables de entorno opcionales:
    PORT           puerto (por defecto 8000)
    HOST           dirección (por defecto 127.0.0.1; usa 0.0.0.0 para servir en una red o en un hosting)
    DB_PATH        archivo de la base de datos (por defecto cuentas.db junto a este archivo)
    SESSION_SECRET clave secreta para firmar cookies de sesión (se genera y guarda si no se define)
    APP_PASSWORD   clave opcional de acceso general al servidor antes de ver la pantalla de login
"""
import base64
import contextlib
import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import sys
import time
import traceback
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BASE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("DB_PATH", str(BASE / "cuentas.db"))
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
PASSWORD = os.environ.get("APP_PASSWORD", "")

# Columnas de cada tabla (además de la clave "id" y "user_id"). "JSON" se guarda como texto.
TABLES = {
    "tx": {
        "scope": "TEXT", "type": "TEXT", "cat": "TEXT", "desc": "TEXT",
        "amount": "REAL", "date": "TEXT", "ts": "INTEGER", "ex": "INTEGER",
    },
    "debts": {
        "name": "TEXT", "creditor": "TEXT", "total": "REAL", "balance": "REAL",
        "ea": "REAL", "min": "REAL", "due": "INTEGER", "ex": "INTEGER",
    },
    "goals": {
        "kind": "TEXT", "name": "TEXT", "target": "REAL", "saved": "REAL",
        "hist": "JSON", "ex": "INTEGER",
    },
}
CFG_RULES = {
    "emergencyMonths": lambda v: v in (3, 6, 9, 12),
    "strategy": lambda v: v in ("avalancha", "bola"),
}
CSP = ("default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
USER_RE = re.compile(r"^[A-Za-z0-9_.-]{3,40}$")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
SESSION_COOKIE = "cc_session"
SESSION_TTL = 60 * 60 * 24 * 30  # 30 días


def get_secret():
    env_secret = os.environ.get("SESSION_SECRET", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")
    folder = Path(DB_PATH).resolve().parent
    secret_file = folder / ".cuentas_session_secret"
    try:
        if secret_file.is_file():
            data = secret_file.read_bytes().strip()
            if len(data) >= 16:
                return data
        new_secret = os.urandom(32).hex().encode("utf-8")
        secret_file.write_bytes(new_secret)
        return new_secret
    except Exception:
        fallback = (PASSWORD or "cuentas-claras-local-dev") + str(Path(DB_PATH).resolve())
        return hashlib.sha256(fallback.encode("utf-8")).digest()


SECRET_KEY = b""


@contextlib.contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_column(conn, table, col_sql):
    col_name = col_sql.split()[0]
    existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col_name not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_sql}")


def init_db():
    global SECRET_KEY
    SECRET_KEY = get_secret()
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
        """)
        for table, cols in TABLES.items():
            defs = ", ".join(f'"{n}" {"TEXT" if k == "JSON" else k}' for n, k in cols.items())
            c.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL DEFAULT 1, {defs})")
            ensure_column(c, table, "user_id INTEGER NOT NULL DEFAULT 1")
            c.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_user ON {table}(user_id)")
        c.execute("CREATE INDEX IF NOT EXISTS tx_date ON tx(user_id, date)")

        # Migración de cfg: si tenía estructura antigua (key, value), la pasamos a (user_id, key, value)
        cfg_cols = {r["name"] for r in c.execute("PRAGMA table_info(cfg)").fetchall()}
        if "user_id" not in cfg_cols:
            old_rows = c.execute("SELECT key, value FROM cfg").fetchall()
            c.execute("DROP TABLE cfg")
            c.execute("CREATE TABLE cfg (user_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (user_id, key))")
            for r in old_rows:
                c.execute("INSERT OR REPLACE INTO cfg (user_id, key, value) VALUES (1, ?, ?)", (r["key"], r["value"]))
        else:
            c.execute("CREATE TABLE IF NOT EXISTS cfg (user_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (user_id, key))")


def claim_legacy_data_if_first_user(conn, user_id):
    """Si existían datos previos sin asignar (user_id = 1) y aún no hay usuarios o este es el primero, los vincula."""
    user_count = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"]
    if user_count == 1 and user_id == 1:
        for table in ("tx", "debts", "goals", "cfg"):
            conn.execute(f"UPDATE {table} SET user_id = ? WHERE user_id IS NULL OR user_id = 1", (user_id,))


def hash_password(password):
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"{salt.hex()}${dk.hex()}"


def verify_password(password, stored):
    try:
        salt_hex, hash_hex = stored.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def sign_session(user_id, username):
    exp = int(time.time()) + SESSION_TTL
    payload_obj = {"uid": int(user_id), "usr": username, "exp": exp}
    payload_b64 = base64.urlsafe_b64encode(json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(SECRET_KEY, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def parse_session(cookie_header):
    if not cookie_header:
        return None
    cookie = SimpleCookie()
    try:
        cookie.load(cookie_header)
    except Exception:
        return None
    morsel = cookie.get(SESSION_COOKIE)
    if not morsel or not morsel.value:
        return None
    parts = morsel.value.split(".", 1)
    if len(parts) != 2:
        return None
    payload_b64, sig = parts
    expected_sig = hmac.new(SECRET_KEY, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    uid = payload.get("uid")
    usr = payload.get("usr")
    if not isinstance(uid, int) or not isinstance(usr, str) or not usr:
        return None
    with db() as c:
        row = c.execute("SELECT id, username FROM users WHERE id = ?", (uid,)).fetchone()
        if not row:
            return None
        return {"id": row["id"], "username": row["username"]}


def coerce(kind, value):
    if kind == "TEXT":
        return "" if value is None else str(value)[:200]
    if kind == "REAL":
        number = float(value or 0)
        if not math.isfinite(number):
            raise ValueError("Número no válido")
        return number
    if kind == "INTEGER":
        return int(float(value or 0))
    if kind == "JSON":
        return json.dumps(value if isinstance(value, list) else [], ensure_ascii=False)[:20000]
    raise ValueError("Tipo desconocido")


def validate(table, row):
    if table == "tx":
        if row["scope"] not in ("personal", "negocio"):
            raise ValueError("scope no válido")
        if row["type"] not in ("in", "out"):
            raise ValueError("type no válido")
        if not DATE_RE.fullmatch(row["date"]):
            raise ValueError("Fecha no válida (AAAA-MM-DD)")
        if row["amount"] <= 0:
            raise ValueError("El monto debe ser mayor a cero")
    elif table == "debts":
        if not row["name"].strip():
            raise ValueError("La deuda necesita un nombre")
    elif table == "goals":
        if row["kind"] not in ("emergencia", "ahorro"):
            raise ValueError("kind no válido")
        if not row["name"].strip():
            raise ValueError("La meta necesita un nombre")


def save_row(user_id, table, row_id, body):
    cols = TABLES[table]
    row = {name: coerce(kind, body.get(name)) for name, kind in cols.items()}
    validate(table, row)
    names = ", ".join(f'"{n}"' for n in cols)
    marks = ", ".join("?" * (len(cols) + 2))
    with db() as c:
        existing = c.execute(f"SELECT user_id FROM {table} WHERE id = ?", (row_id,)).fetchone()
        if existing and existing["user_id"] != user_id:
            raise PermissionError("No tienes permiso sobre este registro")
        c.execute(f"INSERT OR REPLACE INTO {table} (id, user_id, {names}) VALUES ({marks})",
                  [row_id, user_id] + [row[n] for n in cols])


def row_out(table, row):
    out = {"id": row["id"]}
    for name, kind in TABLES[table].items():
        value = row[name]
        if kind == "JSON":
            value = json.loads(value or "[]")
        if name == "ex":
            value = bool(value)
        out[name] = value
    return out


def load_all(user_id):
    with db() as c:
        data = {
            "tx": [row_out("tx", r) for r in c.execute("SELECT * FROM tx WHERE user_id = ? ORDER BY date DESC, ts DESC", (user_id,))],
            "debts": [row_out("debts", r) for r in c.execute("SELECT * FROM debts WHERE user_id = ? ORDER BY rowid", (user_id,))],
            "goals": [row_out("goals", r) for r in c.execute("SELECT * FROM goals WHERE user_id = ? ORDER BY rowid", (user_id,))],
            "cfg": {r["key"]: json.loads(r["value"]) for r in c.execute("SELECT key, value FROM cfg WHERE user_id = ?", (user_id,))},
        }
    return data


def save_cfg(user_id, body):
    with db() as c:
        for key, ok in CFG_RULES.items():
            if key in body:
                if not ok(body[key]):
                    raise ValueError(f"Valor no válido para {key}")
                c.execute("INSERT OR REPLACE INTO cfg (user_id, key, value) VALUES (?, ?, ?)",
                          (user_id, key, json.dumps(body[key])))


class Handler(BaseHTTPRequestHandler):
    server_version = "CuentasClaras"

    def _send(self, code, body=b"", ctype="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj, extra=None):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), extra=extra)

    def _is_https(self):
        proto = self.headers.get("X-Forwarded-Proto", "").lower()
        return proto == "https" or HOST not in ("127.0.0.1", "localhost")

    def _session_cookie_header(self, token, max_age=SESSION_TTL):
        parts = [f"{SESSION_COOKIE}={token}", "Path=/", "HttpOnly", "SameSite=Lax", f"Max-Age={max_age}"]
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _clear_cookie_header(self):
        parts = [f"{SESSION_COOKIE}=", "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=0"]
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _server_gate_ok(self):
        if not PASSWORD:
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                _, _, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
                if hmac.compare_digest(given.encode(), PASSWORD.encode()):
                    return True
            except Exception:
                pass
        self._send(401, "Se requiere contraseña".encode("utf-8"), "text/plain; charset=utf-8",
                   {"WWW-Authenticate": 'Basic realm="Cuentas claras", charset="UTF-8"'})
        return False

    def _body(self):
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise ValueError("Se esperaba JSON")
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 65536:
            raise ValueError("Tamaño de solicitud no válido")
        body = json.loads(self.rfile.read(length))
        if not isinstance(body, dict):
            raise ValueError("Se esperaba un objeto JSON")
        return body

    def _route(self, method):
        if not self._server_gate_ok():
            return
        path = urlparse(self.path).path
        try:
            if method in ("GET", "HEAD") and path in ("/", "/index.html"):
                html_path = BASE / "index.html"
                if not html_path.is_file():
                    html_path = BASE / "Cuentas claras.html"
                return self._send(200, html_path.read_bytes(), "text/html; charset=utf-8")

            if method == "GET" and path == "/api/session":
                user = parse_session(self.headers.get("Cookie", ""))
                return self._json(200, {"authenticated": bool(user), "user": user})

            if method == "POST" and path == "/api/register":
                body = self._body()
                username = str(body.get("username", "")).strip()
                password = str(body.get("password", ""))
                if not USER_RE.fullmatch(username):
                    raise ValueError("El usuario debe tener entre 3 y 40 caracteres (letras, números, . _ -)")
                if len(password) < 6:
                    raise ValueError("La contraseña debe tener al menos 6 caracteres")
                norm_user = username.lower()
                pw_hash = hash_password(password)
                with db() as c:
                    exists = c.execute("SELECT id FROM users WHERE lower(username) = ?", (norm_user,)).fetchone()
                    if exists:
                        raise ValueError("Ese nombre de usuario ya está registrado")
                    cur = c.execute(
                        "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
                        (username, pw_hash, int(time.time()))
                    )
                    uid = cur.lastrowid
                    claim_legacy_data_if_first_user(c, uid)
                token = sign_session(uid, username)
                return self._json(201, {"ok": True, "user": {"id": uid, "username": username}},
                                  {"Set-Cookie": self._session_cookie_header(token)})

            if method == "POST" and path == "/api/login":
                body = self._body()
                username = str(body.get("username", "")).strip().lower()
                password = str(body.get("password", ""))
                if not username or not password:
                    raise ValueError("Ingresa tu usuario y contraseña")
                with db() as c:
                    row = c.execute("SELECT id, username, password_hash FROM users WHERE lower(username) = ?", (username,)).fetchone()
                if not row or not verify_password(password, row["password_hash"]):
                    raise ValueError("Usuario o contraseña incorrectos")
                token = sign_session(row["id"], row["username"])
                return self._json(200, {"ok": True, "user": {"id": row["id"], "username": row["username"]}},
                                  {"Set-Cookie": self._session_cookie_header(token)})

            if method == "POST" and path == "/api/logout":
                return self._json(200, {"ok": True}, {"Set-Cookie": self._clear_cookie_header()})

            # A partir de aquí, todas las rutas de datos requieren sesión de usuario
            user = parse_session(self.headers.get("Cookie", ""))
            if not user:
                return self._json(401, {"error": "No has iniciado sesión"})
            uid = user["id"]

            if method == "GET" and path == "/api/data":
                return self._json(200, load_all(uid))
            if method == "PUT" and path == "/api/cfg":
                save_cfg(uid, self._body())
                return self._json(200, {"ok": True})
            match = re.fullmatch(r"/api/(tx|debts|goals)/([A-Za-z0-9_-]{1,64})", path)
            if match and method == "PUT":
                save_row(uid, match.group(1), match.group(2), self._body())
                return self._json(200, {"ok": True})
            if match and method == "DELETE":
                with db() as c:
                    c.execute(f"DELETE FROM {match.group(1)} WHERE id = ? AND user_id = ?", (match.group(2), uid))
                return self._json(200, {"ok": True})

            return self._json(404, {"error": "No encontrado"})
        except PermissionError as err:
            return self._json(403, {"error": str(err)})
        except ValueError as error:
            return self._json(400, {"error": str(error)})
        except Exception:
            traceback.print_exc()
            return self._json(500, {"error": "Error interno del servidor"})

    def do_GET(self):
        self._route("GET")

    def do_HEAD(self):
        self._route("HEAD")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")


def main():
    folder = Path(DB_PATH).parent
    if not folder.is_dir():
        sys.exit(f"La carpeta de la base de datos no existe: {folder}. "
                 "En un hosting, monta un volumen en esa ruta o cambia DB_PATH.")
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Cuentas claras en http://{HOST}:{PORT}  (base de datos: {DB_PATH})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor detenido.")


if __name__ == "__main__":
    main()