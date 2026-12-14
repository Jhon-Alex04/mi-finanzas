#!/usr/bin/env python3
"""Cuentas claras: finanzas personales y de negocio con base de datos SQLite.

Solo usa la biblioteca estándar de Python (3.9 o superior). Para arrancar:

    python3 app.py

y abre http://127.0.0.1:8000 en el navegador.

Variables de entorno opcionales:
    PORT           puerto (por defecto 8000)
    HOST           dirección (por defecto 127.0.0.1; usa 0.0.0.0 para servir en una red o en un hosting)
    DB_PATH        archivo de la base de datos (por defecto cuentas.db junto a este archivo)
    APP_PASSWORD   si la defines, el navegador pedirá esa contraseña (el usuario puede ser cualquiera).
                   Es obligatoria cuando HOST no es local, para no dejar tus finanzas abiertas en internet.
"""
import base64
import contextlib
import hmac
import json
import math
import os
import re
import sqlite3
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BASE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("DB_PATH", str(BASE / "cuentas.db"))
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
PASSWORD = os.environ.get("APP_PASSWORD", "")

# Columnas de cada tabla (además de la clave "id"). "JSON" se guarda como texto.
TABLES = {
    "tx": {  # movimientos: ingresos, gastos y ventas, personales o del negocio
        "scope": "TEXT", "type": "TEXT", "cat": "TEXT", "desc": "TEXT",
        "amount": "REAL", "date": "TEXT", "ts": "INTEGER", "ex": "INTEGER",
    },
    "debts": {
        "name": "TEXT", "creditor": "TEXT", "total": "REAL", "balance": "REAL",
        "ea": "REAL", "min": "REAL", "due": "INTEGER", "ex": "INTEGER",
    },
    "goals": {  # fondo de emergencia y metas de ahorro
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
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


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


def init_db():
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        for table, cols in TABLES.items():
            defs = ", ".join(f'"{n}" {"TEXT" if k == "JSON" else k}' for n, k in cols.items())
            c.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, {defs})")
        c.execute("CREATE INDEX IF NOT EXISTS tx_date ON tx(date)")
        c.execute("CREATE TABLE IF NOT EXISTS cfg (key TEXT PRIMARY KEY, value TEXT NOT NULL)")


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


def save_row(table, row_id, body):
    cols = TABLES[table]
    row = {name: coerce(kind, body.get(name)) for name, kind in cols.items()}
    validate(table, row)
    names = ", ".join(f'"{n}"' for n in cols)
    marks = ", ".join("?" * (len(cols) + 1))
    with db() as c:
        c.execute(f"INSERT OR REPLACE INTO {table} (id, {names}) VALUES ({marks})",
                  [row_id] + [row[n] for n in cols])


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


def load_all():
    with db() as c:
        data = {
            "tx": [row_out("tx", r) for r in c.execute("SELECT * FROM tx ORDER BY date DESC, ts DESC")],
            "debts": [row_out("debts", r) for r in c.execute("SELECT * FROM debts ORDER BY rowid")],
            "goals": [row_out("goals", r) for r in c.execute("SELECT * FROM goals ORDER BY rowid")],
            "cfg": {r["key"]: json.loads(r["value"]) for r in c.execute("SELECT key, value FROM cfg")},
        }
    return data


def save_cfg(body):
    with db() as c:
        for key, ok in CFG_RULES.items():
            if key in body:
                if not ok(body[key]):
                    raise ValueError(f"Valor no válido para {key}")
                c.execute("INSERT OR REPLACE INTO cfg (key, value) VALUES (?, ?)", (key, json.dumps(body[key])))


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

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _authorized(self):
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
        if not self._authorized():
            return
        path = urlparse(self.path).path
        try:
            if method in ("GET", "HEAD") and path in ("/", "/index.html"):
                return self._send(200, (BASE / "index.html").read_bytes(), "text/html; charset=utf-8")
            if method == "GET" and path == "/api/data":
                return self._json(200, load_all())
            if method == "PUT" and path == "/api/cfg":
                save_cfg(self._body())
                return self._json(200, {"ok": True})
            match = re.fullmatch(r"/api/(tx|debts|goals)/([A-Za-z0-9_-]{1,64})", path)
            if match and method == "PUT":
                save_row(match.group(1), match.group(2), self._body())
                return self._json(200, {"ok": True})
            if match and method == "DELETE":
                with db() as c:
                    c.execute(f"DELETE FROM {match.group(1)} WHERE id = ?", (match.group(2),))
                return self._json(200, {"ok": True})
            return self._json(404, {"error": "No encontrado"})
        except ValueError as error:
            return self._json(400, {"error": str(error)})
        except Exception:
            traceback.print_exc()
            return self._json(500, {"error": "Error interno del servidor"})

    def do_GET(self):
        self._route("GET")

    def do_HEAD(self):
        self._route("HEAD")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")


def main():
    if HOST not in ("127.0.0.1", "localhost") and not PASSWORD and not os.environ.get("ALLOW_NO_PASSWORD"):
        sys.exit("Por seguridad, define APP_PASSWORD antes de servir la app fuera de tu computador "
                 f"(HOST={HOST}). Sin contraseña, cualquiera con la dirección vería tus finanzas.")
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
