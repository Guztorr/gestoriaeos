from flask import Flask, request, send_file, render_template, redirect, url_for, session, jsonify
from pypdf import PdfReader, PdfWriter, PageObject
from reportlab.pdfgen import canvas
from reportlab.graphics.barcode import code128
from reportlab.lib.units import cm
from reportlab.lib.utils import ImageReader
from werkzeug.security import generate_password_hash, check_password_hash
import qrcode
import io
import zipfile
import os
import random
import sys
import json
import re
import base64
import unicodedata
from datetime import datetime

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "gestoria-yazareth-secret-key-2026")

USERS_FILE = "usuarios.json"
HISTORY_FILE = "historial.json"
CLIENTS_FILE = "clientes.json"
SERVICES_FILE = "servicios.json"
CORTES_FILE = "cortes_actuales.json"
CORTES_HISTORIAL_FILE = "cortes_historial.json"

DEFAULT_USER = {"admin": {"password": generate_password_hash("1234"), "role": "admin"}}
DEFAULT_SERVICES = [
    {"id": "srv-acta", "nombre": "Acta", "costo": 15.0},
    {"id": "srv-rfc", "nombre": "RFC", "costo": 110.0},
    {"id": "srv-curp", "nombre": "CURP", "costo": 15.0},
]

ESTADOS_LISTA = [
    "AGUASCALIENTES", "BAJA CALIFORNIA", "BAJA CALIFORNIA SUR", "CAMPECHE", "CHIAPAS", "CHIHUAHUA",
    "CIUDAD DE MEXICO", "COAHUILA", "COLIMA", "DURANGO", "EXTRANJERO", "GUANAJUATO", "GUERRERO",
    "HIDALGO", "JALISCO", "MEXICO", "MICHOACAN", "MORELOS", "NAYARIT", "NUEVO LEON", "OAXACA",
    "PUEBLA", "QUERETARO", "QUINTANA ROO", "SAN LUIS POTOSI", "SINALOA", "SONORA", "TABASCO",
    "TAMAULIPAS", "TLAXCALA", "VERACRUZ", "YUCATAN", "ZACATECAS"
]

# =====================================================
# CONEXIÓN A SUPABASE / POSTGRESQL (RESPALDO LOCAL JSON)
# =====================================================
DATABASE_URL = (os.environ.get("DATABASE_URL") or "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]

USE_SUPABASE = False
psycopg2 = None
RealDictCursor = None
PgJson = None

if DATABASE_URL:
    try:
        import psycopg2 as _psycopg2
        from psycopg2.extras import RealDictCursor as _RealDictCursor, Json as _PgJson
        psycopg2 = _psycopg2
        RealDictCursor = _RealDictCursor
        PgJson = _PgJson
        USE_SUPABASE = True
    except Exception as _exc:
        print(f"[DB] No se pudo cargar psycopg2 ({_exc}); usando respaldo local JSON.")
        USE_SUPABASE = False


def get_db_conn():
    if not USE_SUPABASE or not DATABASE_URL:
        return None
    if "sslmode=" not in DATABASE_URL and "localhost" not in DATABASE_URL and "127.0.0.1" not in DATABASE_URL:
        return psycopg2.connect(DATABASE_URL, sslmode="require", connect_timeout=10)
    return psycopg2.connect(DATABASE_URL, connect_timeout=10)


def init_db():
    global USE_SUPABASE
    if not USE_SUPABASE:
        print("[DB] Modo local JSON activo (DATABASE_URL no definido).")
        return
    try:
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS usuarios (
                        username TEXT PRIMARY KEY,
                        password TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT 'empleado',
                        updated_at TIMESTAMPTZ DEFAULT NOW()
                    );
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS clientes (
                        id TEXT PRIMARY KEY,
                        nombre TEXT NOT NULL,
                        telefono TEXT DEFAULT '',
                        servicios JSONB NOT NULL DEFAULT '[]'::jsonb,
                        creado TEXT DEFAULT '',
                        created_at TIMESTAMPTZ DEFAULT NOW()
                    );
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS servicios (
                        id TEXT PRIMARY KEY,
                        nombre TEXT NOT NULL,
                        costo DOUBLE PRECISION NOT NULL DEFAULT 0,
                        created_at TIMESTAMPTZ DEFAULT NOW()
                    );
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS historial (
                        id BIGSERIAL PRIMARY KEY,
                        fecha TEXT,
                        usuario TEXT,
                        filename TEXT,
                        tipo TEXT,
                        estado TEXT,
                        identificador TEXT,
                        folio TEXT,
                        created_at TIMESTAMPTZ DEFAULT NOW()
                    );
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS cortes_actuales (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        data JSONB NOT NULL DEFAULT '[]'::jsonb,
                        updated_at TIMESTAMPTZ DEFAULT NOW()
                    );
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS cortes_historial (
                        id TEXT PRIMARY KEY,
                        fecha TEXT,
                        fecha_iso TEXT,
                        usuario TEXT,
                        clientes_count INTEGER DEFAULT 0,
                        total_cobrado DOUBLE PRECISION DEFAULT 0,
                        total_por_cobrar DOUBLE PRECISION DEFAULT 0,
                        total_final DOUBLE PRECISION DEFAULT 0,
                        items JSONB NOT NULL DEFAULT '[]'::jsonb,
                        created_at TIMESTAMPTZ DEFAULT NOW()
                    );
                """)
                cur.execute("INSERT INTO cortes_actuales (id, data) VALUES (1, '[]'::jsonb) ON CONFLICT (id) DO NOTHING;")

                # Si la tabla usuarios está vacía, insertar usuario inicial admin/1234
                cur.execute("SELECT COUNT(*) FROM usuarios;")
                if cur.fetchone()[0] == 0:
                    cur.execute(
                        "INSERT INTO usuarios (username, password, role) VALUES (%s, %s, %s) ON CONFLICT (username) DO NOTHING;",
                        ("admin", generate_password_hash("1234"), "admin")
                    )

                # Si la tabla servicios está vacía, insertar servicios base
                cur.execute("SELECT COUNT(*) FROM servicios;")
                if cur.fetchone()[0] == 0:
                    for srv in DEFAULT_SERVICES:
                        cur.execute(
                            "INSERT INTO servicios (id, nombre, costo) VALUES (%s, %s, %s) ON CONFLICT (id) DO NOTHING;",
                            (srv["id"], srv["nombre"], srv["costo"])
                        )
            conn.commit()
        print("[DB] Conectado correctamente a Supabase/PostgreSQL.")
    except Exception as exc:
        print(f"[DB] Error inicializando Supabase ({exc}). Activando respaldo local JSON.")
        USE_SUPABASE = False


def _ensure_local_files():
    if not os.path.exists(USERS_FILE):
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_USER, f, indent=2, ensure_ascii=False)
    if not os.path.exists(CLIENTS_FILE):
        with open(CLIENTS_FILE, "w", encoding="utf-8") as f:
            json.dump([], f, indent=2, ensure_ascii=False)
    if not os.path.exists(SERVICES_FILE):
        with open(SERVICES_FILE, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_SERVICES, f, indent=2, ensure_ascii=False)
    if not os.path.exists(CORTES_FILE):
        with open(CORTES_FILE, "w", encoding="utf-8") as f:
            json.dump([], f, indent=2, ensure_ascii=False)
    if not os.path.exists(CORTES_HISTORIAL_FILE):
        with open(CORTES_HISTORIAL_FILE, "w", encoding="utf-8") as f:
            json.dump([], f, indent=2, ensure_ascii=False)
    if not os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump([], f, indent=2, ensure_ascii=False)


_ensure_local_files()
init_db()


def is_password_hash(value):
    if not isinstance(value, str):
        return False
    return value.startswith("pbkdf2:") or value.startswith("scrypt:") or value.startswith("argon2:")


# ---------- CLIENTES ----------
def load_clients():
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SELECT id, nombre, telefono, servicios, creado FROM clientes ORDER BY created_at DESC;")
                    rows = cur.fetchall()
                    return [
                        {
                            "id": r["id"],
                            "nombre": r["nombre"],
                            "telefono": r.get("telefono") or "",
                            "servicios": r["servicios"] if isinstance(r.get("servicios"), list) else [],
                            "creado": r.get("creado") or ""
                        }
                        for r in rows
                    ]
        except Exception as exc:
            print(f"[DB] Error load_clients: {exc}")
    try:
        with open(CLIENTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_clients(clients):
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor() as cur:
                    keep_ids = [c.get("id") for c in clients if c.get("id")]
                    if keep_ids:
                        cur.execute("DELETE FROM clientes WHERE id <> ALL(%s);", (keep_ids,))
                    else:
                        cur.execute("DELETE FROM clientes;")
                    for c in clients:
                        cur.execute(
                            """
                            INSERT INTO clientes (id, nombre, telefono, servicios, creado)
                            VALUES (%s, %s, %s, %s, %s)
                            ON CONFLICT (id) DO UPDATE SET
                                nombre = EXCLUDED.nombre,
                                telefono = EXCLUDED.telefono,
                                servicios = EXCLUDED.servicios,
                                creado = EXCLUDED.creado;
                            """,
                            (
                                c.get("id"),
                                c.get("nombre", ""),
                                c.get("telefono", ""),
                                PgJson(c.get("servicios") if isinstance(c.get("servicios"), list) else []),
                                c.get("creado", "")
                            )
                        )
                conn.commit()
            return
        except Exception as exc:
            print(f"[DB] Error save_clients: {exc}")
    with open(CLIENTS_FILE, "w", encoding="utf-8") as f:
        json.dump(clients, f, indent=2, ensure_ascii=False)


# ---------- SERVICIOS ----------
def load_services():
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SELECT id, nombre, costo FROM servicios ORDER BY created_at ASC;")
                    return [
                        {"id": r["id"], "nombre": r["nombre"], "costo": float(r.get("costo") or 0)}
                        for r in cur.fetchall()
                    ]
        except Exception as exc:
            print(f"[DB] Error load_services: {exc}")
    try:
        with open(SERVICES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else list(DEFAULT_SERVICES)
    except Exception:
        return list(DEFAULT_SERVICES)


def save_services(services):
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor() as cur:
                    keep_ids = [s.get("id") for s in services if s.get("id")]
                    if keep_ids:
                        cur.execute("DELETE FROM servicios WHERE id <> ALL(%s);", (keep_ids,))
                    else:
                        cur.execute("DELETE FROM servicios;")
                    for s in services:
                        cur.execute(
                            """
                            INSERT INTO servicios (id, nombre, costo)
                            VALUES (%s, %s, %s)
                            ON CONFLICT (id) DO UPDATE SET
                                nombre = EXCLUDED.nombre,
                                costo = EXCLUDED.costo;
                            """,
                            (s.get("id"), s.get("nombre", ""), float(s.get("costo") or 0))
                        )
                conn.commit()
            return
        except Exception as exc:
            print(f"[DB] Error save_services: {exc}")
    with open(SERVICES_FILE, "w", encoding="utf-8") as f:
        json.dump(services, f, indent=2, ensure_ascii=False)


# ---------- CORTES ACTUALES ----------
def load_active_cortes():
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT data FROM cortes_actuales WHERE id = 1;")
                    row = cur.fetchone()
                    if row and isinstance(row[0], list):
                        return row[0]
                    return []
        except Exception as exc:
            print(f"[DB] Error load_active_cortes: {exc}")
    try:
        with open(CORTES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_active_cortes(cortes):
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO cortes_actuales (id, data, updated_at)
                        VALUES (1, %s, NOW())
                        ON CONFLICT (id) DO UPDATE SET
                            data = EXCLUDED.data,
                            updated_at = NOW();
                        """,
                        (PgJson(cortes if isinstance(cortes, list) else []),)
                    )
                conn.commit()
            return
        except Exception as exc:
            print(f"[DB] Error save_active_cortes: {exc}")
    with open(CORTES_FILE, "w", encoding="utf-8") as f:
        json.dump(cortes, f, indent=2, ensure_ascii=False)


# ---------- HISTORIAL DE CORTES CERRADOS ----------
def load_cortes_historial():
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT id, fecha, fecha_iso, usuario, clientes_count,
                               total_cobrado, total_por_cobrar, total_final, items
                        FROM cortes_historial
                        ORDER BY created_at DESC
                        LIMIT 200;
                        """
                    )
                    return [
                        {
                            "id": r["id"],
                            "fecha": r.get("fecha") or "",
                            "fecha_iso": r.get("fecha_iso") or "",
                            "usuario": r.get("usuario") or "",
                            "clientes_count": int(r.get("clientes_count") or 0),
                            "total_cobrado": float(r.get("total_cobrado") or 0),
                            "total_por_cobrar": float(r.get("total_por_cobrar") or 0),
                            "total_final": float(r.get("total_final") or 0),
                            "items": r["items"] if isinstance(r.get("items"), list) else []
                        }
                        for r in cur.fetchall()
                    ]
        except Exception as exc:
            print(f"[DB] Error load_cortes_historial: {exc}")
    try:
        with open(CORTES_HISTORIAL_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_cortes_historial(items):
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor() as cur:
                    keep_ids = [c.get("id") for c in items if c.get("id")]
                    if keep_ids:
                        cur.execute("DELETE FROM cortes_historial WHERE id <> ALL(%s);", (keep_ids,))
                    else:
                        cur.execute("DELETE FROM cortes_historial;")
                    for c in items[:200]:
                        cur.execute(
                            """
                            INSERT INTO cortes_historial (
                                id, fecha, fecha_iso, usuario, clientes_count,
                                total_cobrado, total_por_cobrar, total_final, items
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (id) DO UPDATE SET
                                fecha = EXCLUDED.fecha,
                                fecha_iso = EXCLUDED.fecha_iso,
                                usuario = EXCLUDED.usuario,
                                clientes_count = EXCLUDED.clientes_count,
                                total_cobrado = EXCLUDED.total_cobrado,
                                total_por_cobrar = EXCLUDED.total_por_cobrar,
                                total_final = EXCLUDED.total_final,
                                items = EXCLUDED.items;
                            """,
                            (
                                c.get("id"),
                                c.get("fecha", ""),
                                c.get("fecha_iso", ""),
                                c.get("usuario", ""),
                                int(c.get("clientes_count") or 0),
                                float(c.get("total_cobrado") or 0),
                                float(c.get("total_por_cobrar") or 0),
                                float(c.get("total_final") or 0),
                                PgJson(c.get("items") if isinstance(c.get("items"), list) else [])
                            )
                        )
                conn.commit()
            return
        except Exception as exc:
            print(f"[DB] Error save_cortes_historial: {exc}")
    with open(CORTES_HISTORIAL_FILE, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2, ensure_ascii=False)


# ---------- USUARIOS ----------
def load_users():
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SELECT username, password, role FROM usuarios;")
                    normalized = {}
                    for r in cur.fetchall():
                        uname = r["username"]
                        role = (r.get("role") or ("admin" if uname == "admin" else "empleado")).strip().lower()
                        if role not in ("admin", "empleado"):
                            role = "empleado"
                        normalized[uname] = {"password": str(r.get("password") or ""), "role": role}
                    return normalized
        except Exception as exc:
            print(f"[DB] Error load_users: {exc}")
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            users = json.load(f)
            if not isinstance(users, dict):
                return {}
            normalized = {}
            for uname, val in users.items():
                if isinstance(val, dict):
                    role = (val.get("role") or ("admin" if uname == "admin" else "empleado")).strip().lower()
                    if role not in ("admin", "empleado"):
                        role = "empleado"
                    normalized[uname] = {"password": str(val.get("password", "")), "role": role}
                else:
                    normalized[uname] = {
                        "password": str(val),
                        "role": "admin" if uname == "admin" else "empleado"
                    }
            return normalized
    except Exception:
        return {}


def save_users(users):
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor() as cur:
                    keep_names = list(users.keys())
                    if keep_names:
                        cur.execute("DELETE FROM usuarios WHERE username <> ALL(%s);", (keep_names,))
                    else:
                        cur.execute("DELETE FROM usuarios;")
                    for uname, info in users.items():
                        pw = info.get("password", "") if isinstance(info, dict) else str(info)
                        role = info.get("role", "empleado") if isinstance(info, dict) else ("admin" if uname == "admin" else "empleado")
                        cur.execute(
                            """
                            INSERT INTO usuarios (username, password, role, updated_at)
                            VALUES (%s, %s, %s, NOW())
                            ON CONFLICT (username) DO UPDATE SET
                                password = EXCLUDED.password,
                                role = EXCLUDED.role,
                                updated_at = NOW();
                            """,
                            (uname, pw, role)
                        )
                conn.commit()
            return
        except Exception as exc:
            print(f"[DB] Error save_users: {exc}")
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, indent=2, ensure_ascii=False)


def get_user_role(username):
    users = load_users()
    info = users.get(username)
    if not info:
        return "empleado"
    return info.get("role", "empleado")


def is_current_admin():
    return session.get('role') == 'admin'


def verify_user_password(username, password):
    users = load_users()
    entry = users.get(username)
    if not entry:
        return False, None
    stored_pw = entry.get("password", "")
    role = entry.get("role", "empleado")
    if is_password_hash(stored_pw):
        if check_password_hash(stored_pw, password):
            return True, role
        return False, None
    if stored_pw == password:
        users[username]["password"] = generate_password_hash(password)
        save_users(users)
        return True, role
    return False, None


# ---------- HISTORIAL DE PDFs ----------
def load_history():
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT fecha, usuario, filename, tipo, estado, identificador, folio
                        FROM historial
                        ORDER BY id DESC
                        LIMIT 1000;
                        """
                    )
                    return [dict(r) for r in cur.fetchall()]
        except Exception as exc:
            print(f"[DB] Error load_history: {exc}")
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def append_history(entry):
    if USE_SUPABASE:
        try:
            with get_db_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO historial (fecha, usuario, filename, tipo, estado, identificador, folio)
                        VALUES (%s, %s, %s, %s, %s, %s, %s);
                        """,
                        (
                            entry.get("fecha", ""),
                            entry.get("usuario", ""),
                            entry.get("filename", ""),
                            entry.get("tipo", ""),
                            entry.get("estado", ""),
                            entry.get("identificador", ""),
                            entry.get("folio", "")
                        )
                    )
                conn.commit()
            return
        except Exception as exc:
            print(f"[DB] Error append_history: {exc}")
    history = load_history()
    history.insert(0, entry)
    history = history[:1000]
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)


def resource_path(relative_path):
    if hasattr(sys, '_MEIPASS'):
        base_path = sys._MEIPASS
    else:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)


def convert_to_pageobject(page):
    if isinstance(page, dict):
        return PageObject(page.pdf, page.indirect_reference)
    return page


def _normalizar_texto_plano(texto):
    plano = unicodedata.normalize("NFD", (texto or "").lower())
    plano = plano.encode("ascii", "ignore").decode("utf-8")
    return re.sub(r'\s+', ' ', plano).strip()


def _seccion_superior_acta(texto):
    if not texto:
        return ""
    for marcador in ["Anotaciones Marginales", "anotaciones marginales", "Certificación", "certificacion"]:
        idx = texto.find(marcador)
        if idx != -1:
            return texto[:idx]
    return texto


def intentar_ocr_pdf(pdf_bytes):
    """Respaldo OCR opcional si el servidor tiene pytesseract y PyMuPDF instalados."""
    try:
        import fitz
        import pytesseract
        from PIL import Image
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        if len(doc) == 0:
            return ""
        page = doc[0]
        pix = page.get_pixmap(dpi=200)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return pytesseract.image_to_string(img, lang="spa+eng") or ""
    except Exception:
        return ""


def _extraer_curp_limpia(texto):
    if not texto:
        return None
    superior = _seccion_superior_acta(texto)
    limpio = unicodedata.normalize("NFD", superior.upper())
    limpio = limpio.encode("ascii", "ignore").decode("utf-8")
    sin_espacios = re.sub(r'[^A-Z0-9]', '', limpio)
    m = re.search(r'[A-Z]{4}\d{6}[HM][A-Z]{5}[A-Z0-9]\d', sin_espacios)
    if m:
        return m.group(0)
    return None


def extraer_cadena_digital(texto):
    if not texto:
        return None
    candidatos = re.findall(r'(?<!\d)\d{20}(?!\d)', texto)
    if candidatos:
        return candidatos[-1]
    candidatos_18_22 = re.findall(r'(?<!\d)\d{18,22}(?!\d)', texto)
    return candidatos_18_22[-1] if candidatos_18_22 else None


def detectar_estado(texto):
    variantes = {
        "MICHOACAN DE OCAMPO": "MICHOACAN",
        "ESTADO DE MEXICO": "MEXICO",
        "QUERETARO DE ARTEAGA": "QUERETARO",
        "VERACRUZ DE IGNACIO DE LA LLAVE": "VERACRUZ",
        "COAHUILA DE ZARAGOZA": "COAHUILA",
        "DISTRITO FEDERAL": "CIUDAD DE MEXICO"
    }

    texto_region = texto.extract_text() if hasattr(texto, 'extract_text') else str(texto)
    texto_region = texto_region.upper()

    m = re.search(r"ENTIDAD\s+DE\s+REGISTRO\s*[:\-]?\s*([A-Z\s]+)", texto_region)
    if m:
        encontrado = m.group(1).strip()
        if encontrado in variantes:
            return variantes[encontrado]
        for estado in ESTADOS_LISTA:
            if estado in encontrado:
                return estado

    for estado in ESTADOS_LISTA:
        if estado in texto_region:
            return estado

    return None


def detectar_tipo_documento(texto):
    superior = _seccion_superior_acta(texto)
    plano = _normalizar_texto_plano(superior)

    if "acta de divorcio" in plano:
        return 'divorcio'
    if "acta de matrimonio" in plano:
        return 'matrimonio'
    if "acta de defuncion" in plano:
        return 'defuncion'
    if "acta de nacimiento" in plano:
        return 'nacimiento'

    if re.search(r'\bdivorcio\b', plano):
        return 'divorcio'
    if re.search(r'\bmatrimonio\b', plano):
        return 'matrimonio'
    if re.search(r'\bdefuncion\b|\bfallecio\b', plano):
        return 'defuncion'
    if re.search(r'\bnacimiento\b', plano):
        return 'nacimiento'

    return 'nacimiento'


def obtener_abreviatura_acta(tipo_doc):
    abreviaturas = {
        'nacimiento': 'NAC',
        'matrimonio': 'MAT',
        'defuncion': 'DEF',
        'divorcio': 'DIV',
    }
    return abreviaturas.get(tipo_doc, 'ACT')


def construir_nombre_descarga(nombre_original, texto_pdf, tipo_doc):
    abreviatura = obtener_abreviatura_acta(tipo_doc)

    # 1) Si el PDF trae CURP, usar la CURP + diminutivo del tipo de acta
    curp_detectada = _extraer_curp_limpia(texto_pdf)
    if curp_detectada:
        return f"{curp_detectada}-{abreviatura}.pdf", curp_detectada

    # 2) Si el PDF no trae CURP, usar la cadena digital + diminutivo del tipo de acta
    cadena = extraer_cadena_digital(texto_pdf)
    if cadena:
        return f"{cadena}-{abreviatura}.pdf", None

    # 3) Respaldo con nombre original del archivo
    base_sin_ext = os.path.splitext(nombre_original or "acta")[0].strip()
    base_limpia = re.sub(r'[^A-Za-z0-9_-]+', '_', base_sin_ext).strip('_') or "ACTA"
    return f"{base_limpia}-{abreviatura}.pdf", None


def extraer_curp(texto):
    curp_estricta = _extraer_curp_limpia(texto)
    if curp_estricta:
        return curp_estricta

    texto_limpio = (texto or "").replace("\n", "").replace("\r", "").replace("\t", "").replace(" ", "").upper()
    texto_limpio = unicodedata.normalize("NFD", texto_limpio).encode("ascii", "ignore").decode("utf-8")
    match = re.search(r'[A-Z]{4}\d{6}[A-Z0-9]{8}', texto_limpio)
    return match.group(0) if match else None


def generar_qr_con_texto(curp, mediabox):
    qr_size = 3 * cm
    margin_left = 0.5 * cm
    margin_top = 0.5 * cm
    margin_text = 0.1 * cm

    qr_img = qrcode.make(curp)
    buffer = io.BytesIO()
    qr_img.save(buffer, format="PNG")
    buffer.seek(0)
    img = ImageReader(buffer)

    packet = io.BytesIO()
    c = canvas.Canvas(packet, pagesize=(mediabox.width, mediabox.height))

    x = margin_left
    y = mediabox.height - qr_size - margin_top

    c.drawImage(img, x, y, width=qr_size, height=qr_size, mask='auto')

    max_width = qr_size
    font_name = "Helvetica"
    font_size = 20

    while True:
        text_width = c.stringWidth(curp, font_name, font_size)
        if text_width <= max_width or font_size <= 1:
            break
        font_size -= 0.5

    text_x = x
    text_y = y - font_size - margin_text
    c.setFont(font_name, font_size)
    c.drawString(text_x, text_y, curp)

    c.save()
    packet.seek(0)

    qr_pdf = PdfReader(packet)
    return qr_pdf.pages[0]


def generar_folio_pdf(mediabox):
    folio_num = ''.join(str(random.randint(0, 9)) for _ in range(8))
    packet = io.BytesIO()
    c = canvas.Canvas(packet, pagesize=(mediabox.width, mediabox.height))

    margin_x = 1 * cm
    margin_y = 2.0 * cm
    block_width = 6 * cm
    y_start = mediabox.height - margin_y

    c.setFont("Helvetica-Bold", 12)
    c.setFillColorRGB(0, 0, 0)
    text_folio = "FOLIO"
    text_folio_width = c.stringWidth(text_folio, "Helvetica-Bold", 12)
    folio_x = margin_x + (block_width - text_folio_width) / 2
    c.drawString(folio_x, y_start, text_folio)

    c.setFont("Helvetica", 13)
    c.setFillColorRGB(0, 0, 0)
    folio_num_width = c.stringWidth(folio_num, "Helvetica", 13)
    folio_num_x = margin_x + (block_width - folio_num_width) / 2
    c.drawString(folio_num_x, y_start - 12, folio_num)

    bar_height = 12.5
    bar_width = 1.2
    barcode = code128.Code128(folio_num, barHeight=bar_height, barWidth=bar_width)
    barcode_x = margin_x + (block_width - barcode.width) / 2
    barcode_y = y_start - 12 - 30 + (25 - bar_height)
    barcode.drawOn(c, barcode_x, barcode_y)

    c.save()
    packet.seek(0)

    overlay_pdf = PdfReader(packet)
    folio_page = overlay_pdf.pages[0]
    folio_page.mediabox = mediabox
    return folio_page, folio_num


@app.before_request
def require_login():
    if request.endpoint not in ('login', 'static', 'manifest_json', 'service_worker', 'offline_page', 'api_bot_procesar_pdf') and not session.get('authenticated'):
        return redirect(url_for('login'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()
        password = request.form.get('password') or ''
        ok, role = verify_user_password(username, password)
        if ok:
            session['authenticated'] = True
            session['username'] = username
            session['role'] = role
            return redirect(url_for('index'))
        return render_template("login.html", error="Credenciales incorrectas")
    return render_template("login.html")


@app.route('/logout', methods=['POST'])
def logout():
    session.pop('authenticated', None)
    session.pop('username', None)
    session.pop('role', None)
    return redirect(url_for('login'))


@app.route('/')
def index():
    username = session.get('username')
    role = session.get('role') or get_user_role(username)
    session['role'] = role
    is_admin = (role == 'admin')
    users_data = load_users() if is_admin else {}
    users_list = [
        {"username": u, "role": info.get("role", "empleado")}
        for u, info in sorted(users_data.items(), key=lambda x: (0 if x[1].get("role") == "admin" else 1, x[0].lower()))
    ]
    history = load_history()[:1000]
    clients = load_clients() if is_admin else []
    services = load_services() if is_admin else []
    active_cortes = load_active_cortes() if is_admin else []
    cortes_historial = load_cortes_historial()[:100] if is_admin else []
    return render_template(
        "index.html",
        username=username,
        user_role=role,
        is_admin=is_admin,
        users_list=users_list,
        estados_lista=ESTADOS_LISTA,
        history=history,
        clients=clients,
        services=services,
        active_cortes=active_cortes,
        cortes_historial=cortes_historial,
        mensaje_admin=request.args.get('msg'),
        tipo_msg=request.args.get('tipo_msg', 'info')
    )


@app.route('/api/cortes_actuales', methods=['GET', 'POST', 'DELETE'])
def api_cortes_actuales():
    if not is_current_admin():
        return jsonify({"error": "No autorizado"}), 403
    if request.method == 'GET':
        return jsonify({"cortes": load_active_cortes()})
    if request.method == 'DELETE':
        save_active_cortes([])
        return jsonify({"cortes": []})
    data = request.get_json(silent=True) or {}
    cortes = data.get('cortes')
    if not isinstance(cortes, list):
        return jsonify({"error": "Formato inválido"}), 400
    save_active_cortes(cortes)
    return jsonify({"cortes": cortes})

@app.route('/api/cortes_historial', methods=['GET', 'POST'])
def api_cortes_historial():
    if not is_current_admin():
        return jsonify({"error": "No autorizado"}), 403
    if request.method == 'GET':
        return jsonify({"cortes_historial": load_cortes_historial()[:100]})

    data = request.get_json(silent=True) or {}
    items = data.get('items')
    if not isinstance(items, list) or len(items) == 0:
        return jsonify({"error": "No hay clientes con servicios para archivar en el corte."}), 400

    total_cobrado = 0.0
    total_por_cobrar = 0.0
    total_final = 0.0
    clean_items = []
    for it in items:
        if not isinstance(it, dict):
            continue
        subtotal = round(max(0.0, float(it.get('subtotal', 0) or 0)), 2)
        estado_pago = (it.get('estado_pago') or 'pendiente').strip().lower()
        if estado_pago not in ('pendiente', 'anticipo', 'pagado'):
            estado_pago = 'pendiente'
        anticipo = round(max(0.0, float(it.get('anticipo', 0) or 0)), 2)
        if estado_pago == 'pagado':
            cobrado_it = subtotal
            pendiente_it = 0.0
        elif estado_pago == 'anticipo':
            cobrado_it = min(subtotal, anticipo)
            pendiente_it = round(max(0.0, subtotal - cobrado_it), 2)
        else:
            cobrado_it = 0.0
            pendiente_it = subtotal

        total_cobrado += cobrado_it
        total_por_cobrar += pendiente_it
        total_final += subtotal

        clean_items.append({
            "cliente": (it.get('cliente') or 'Cliente').strip(),
            "telefono": (it.get('telefono') or '').strip(),
            "servicios": it.get('servicios') if isinstance(it.get('servicios'), list) else [],
            "subtotal": subtotal,
            "estado_pago": estado_pago,
            "anticipo": anticipo,
            "cobrado": round(cobrado_it, 2),
            "por_cobrar": round(pendiente_it, 2)
        })

    ahora = datetime.now()
    registro = {
        "id": f"corte-{ahora.strftime('%Y%m%d%H%M%S')}-{random.randint(100, 999)}",
        "fecha": ahora.strftime("%d/%m/%Y %H:%M"),
        "fecha_iso": ahora.strftime("%Y-%m-%d"),
        "usuario": session.get('username', 'admin'),
        "clientes_count": len(clean_items),
        "total_cobrado": round(total_cobrado, 2),
        "total_por_cobrar": round(total_por_cobrar, 2),
        "total_final": round(total_final, 2),
        "items": clean_items
    }
    hist = load_cortes_historial()
    hist.insert(0, registro)
    hist = hist[:200]
    save_cortes_historial(hist)
    return jsonify({"corte": registro, "cortes_historial": hist[:100]}), 201


@app.route('/api/cortes_historial/<corte_id>', methods=['DELETE'])
def api_eliminar_corte_historial(corte_id):
    if not is_current_admin():
        return jsonify({"error": "No autorizado"}), 403
    hist = [c for c in load_cortes_historial() if c.get('id') != corte_id]
    save_cortes_historial(hist)
    return jsonify({"cortes_historial": hist[:100]})


@app.route('/api/dashboard', methods=['GET'])
def api_dashboard():
    if not is_current_admin():
        return jsonify({"error": "No autorizado"}), 403

    ahora = datetime.now()
    hoy_str = ahora.strftime("%d/%m/%Y")
    mes_str = ahora.strftime("/%m/%Y")
    hoy_iso = ahora.strftime("%Y-%m-%d")
    mes_iso = ahora.strftime("%Y-%m")

    history = load_history()
    cortes_hist = load_cortes_historial()
    active_cortes = load_active_cortes()
    clients_map = {c.get('id'): c for c in load_clients()}

    pdfs_hoy = 0
    pdfs_mes = 0
    pdfs_por_empleado = {}
    for h in history:
        f_txt = str(h.get('fecha') or '')
        if f_txt.startswith(hoy_str):
            pdfs_hoy += 1
        if mes_str in f_txt:
            pdfs_mes += 1
        u = str(h.get('usuario') or 'Desconocido')
        pdfs_por_empleado[u] = pdfs_por_empleado.get(u, 0) + 1

    cobrado_hoy = 0.0
    cobrado_mes = 0.0
    por_cobrar_cerrados = 0.0
    servicios_stats = {}
    clientes_stats = {}

    for c in cortes_hist:
        f_iso = str(c.get('fecha_iso') or '')
        if f_iso == hoy_iso:
            cobrado_hoy += float(c.get('total_cobrado', 0) or 0)
        if f_iso.startswith(mes_iso):
            cobrado_mes += float(c.get('total_cobrado', 0) or 0)
        por_cobrar_cerrados += float(c.get('total_por_cobrar', 0) or 0)

        for it in (c.get('items') or []):
            cli_name = str(it.get('cliente') or 'Cliente')
            sub = float(it.get('subtotal', 0) or 0)
            if cli_name not in clientes_stats:
                clientes_stats[cli_name] = {"nombre": cli_name, "total": 0.0, "operaciones": 0}
            clientes_stats[cli_name]["total"] += sub
            clientes_stats[cli_name]["operaciones"] += 1

            for srv in (it.get('servicios') or []):
                s_name = str(srv.get('nombre') or 'Servicio')
                s_cant = int(srv.get('cantidad', 0) or 0)
                s_tot = float(srv.get('subtotal', 0) or 0)
                if s_name not in servicios_stats:
                    servicios_stats[s_name] = {"nombre": s_name, "cantidad": 0, "total": 0.0}
                servicios_stats[s_name]["cantidad"] += s_cant
                servicios_stats[s_name]["total"] += s_tot

    por_cobrar_actual = 0.0
    for card in active_cortes:
        if not isinstance(card, dict):
            continue
        cli = clients_map.get(card.get('cliId'))
        if not cli:
            continue
        cantidades = card.get('cantidades') or {}
        subtotal = 0.0
        for s in (cli.get('servicios') or []):
            cant = max(0, int(cantidades.get(s.get('nombre'), 0) or 0))
            subtotal += float(s.get('costo', 0) or 0) * cant
        estado = (card.get('estado_pago') or 'pendiente').lower()
        anticipo = max(0.0, float(card.get('anticipo', 0) or 0))
        if estado == 'pagado':
            continue
        elif estado == 'anticipo':
            por_cobrar_actual += max(0.0, subtotal - min(subtotal, anticipo))
        else:
            por_cobrar_actual += subtotal

    emp_list = sorted(
        [{"usuario": k, "cantidad": v} for k, v in pdfs_por_empleado.items()],
        key=lambda x: x["cantidad"], reverse=True
    )
    srv_list = sorted(
        [{"nombre": v["nombre"], "cantidad": v["cantidad"], "total": round(v["total"], 2)} for v in servicios_stats.values()],
        key=lambda x: (x["total"], x["cantidad"]), reverse=True
    )[:8]
    cli_list = sorted(
        [{"nombre": v["nombre"], "total": round(v["total"], 2), "operaciones": v["operaciones"]} for v in clientes_stats.values()],
        key=lambda x: x["total"], reverse=True
    )[:8]

    return jsonify({
        "cobrado_hoy": round(cobrado_hoy, 2),
        "cobrado_mes": round(cobrado_mes, 2),
        "por_cobrar_actual": round(por_cobrar_actual, 2),
        "por_cobrar_cerrados": round(por_cobrar_cerrados, 2),
        "pdfs_hoy": pdfs_hoy,
        "pdfs_mes": pdfs_mes,
        "pdfs_total": len(history),
        "pdfs_por_empleado": emp_list,
        "servicios_top": srv_list,
        "clientes_top": cli_list
    })


@app.route('/api/clientes', methods=['GET', 'POST'])
def api_clientes():
    if not is_current_admin():
        return jsonify({"error": "No autorizado"}), 403
    if request.method == 'GET':
        return jsonify({"clients": load_clients()})
    data = request.get_json(silent=True) or {}
    nombre = (data.get('nombre') or '').strip()
    telefono = re.sub(r'[^0-9+]', '', str(data.get('telefono') or '').strip())
    if not nombre:
        return jsonify({"error": "El nombre del cliente es obligatorio."}), 400

    raw_servicios = data.get('servicios')
    servicios_limpios = []
    if isinstance(raw_servicios, list):
        for item in raw_servicios:
            if not isinstance(item, dict):
                continue
            srv_nombre = (item.get('nombre') or '').strip()
            try:
                srv_costo = float(item.get('costo', 0))
            except (TypeError, ValueError):
                srv_costo = 0.0
            if srv_nombre:
                servicios_limpios.append({
                    "nombre": srv_nombre,
                    "costo": round(max(0.0, srv_costo), 2)
                })

    clients = load_clients()
    cli_id = (data.get('id') or '').strip()
    actualizado = False
    if cli_id:
        for c in clients:
            if c.get('id') == cli_id:
                c['nombre'] = nombre
                c['telefono'] = telefono
                c['servicios'] = servicios_limpios
                actualizado = True
                break

    if not actualizado:
        nuevo = {
            "id": f"cli-{random.randint(100000, 999999)}",
            "nombre": nombre,
            "telefono": telefono,
            "servicios": servicios_limpios,
            "creado": datetime.now().strftime("%d/%m/%Y %H:%M")
        }
        clients.insert(0, nuevo)

    save_clients(clients)
    return jsonify({"clients": clients}), 201


@app.route('/api/clientes/<client_id>', methods=['DELETE'])
def api_eliminar_cliente(client_id):
    if not is_current_admin():
        return jsonify({"error": "No autorizado"}), 403
    clients = [c for c in load_clients() if c.get('id') != client_id]
    save_clients(clients)
    return jsonify({"clients": clients})


@app.route('/api/servicios', methods=['GET', 'POST'])
def api_servicios():
    if not is_current_admin():
        return jsonify({"error": "No autorizado"}), 403
    if request.method == 'GET':
        return jsonify({"services": load_services()})
    data = request.get_json(silent=True) or {}
    nombre = (data.get('nombre') or '').strip()
    try:
        costo = float(data.get('costo', 0))
    except (TypeError, ValueError):
        costo = 0.0
    if not nombre:
        return jsonify({"error": "El nombre del servicio es obligatorio."}), 400
    if costo < 0:
        return jsonify({"error": "El costo no puede ser negativo."}), 400
    services = load_services()
    srv_id = (data.get('id') or '').strip()
    actualizado = False
    if srv_id:
        for s in services:
            if s.get('id') == srv_id:
                s['nombre'] = nombre
                s['costo'] = round(costo, 2)
                actualizado = True
                break
    if not actualizado:
        services.append({
            "id": f"srv-{random.randint(100000, 999999)}",
            "nombre": nombre,
            "costo": round(costo, 2)
        })
    save_services(services)
    return jsonify({"services": services}), 201


@app.route('/api/servicios/<service_id>', methods=['DELETE'])
def api_eliminar_servicio(service_id):
    if not is_current_admin():
        return jsonify({"error": "No autorizado"}), 403
    services = [s for s in load_services() if s.get('id') != service_id]
    save_services(services)
    return jsonify({"services": services})


@app.route('/crear_usuario', methods=['POST'])
def crear_usuario():
    if not is_current_admin():
        return "No autorizado", 403
    nuevo_usuario = (request.form.get('nuevo_usuario') or '').strip()
    nueva_contrasena = (request.form.get('nueva_contraseña') or '').strip()
    rol = (request.form.get('rol') or 'empleado').strip().lower()
    if rol not in ('admin', 'empleado'):
        rol = 'empleado'
    if not nuevo_usuario or not nueva_contrasena:
        return redirect(url_for('index', msg='Debes ingresar usuario y contraseña.', tipo_msg='error'))

    users = load_users()
    if nuevo_usuario in users:
        return redirect(url_for('index', msg=f'El usuario "{nuevo_usuario}" ya existe.', tipo_msg='error'))

    users[nuevo_usuario] = {
        "password": generate_password_hash(nueva_contrasena),
        "role": rol
    }
    save_users(users)
    rol_label = 'Administrador' if rol == 'admin' else 'Empleado'
    return redirect(url_for('index', msg=f'Usuario "{nuevo_usuario}" ({rol_label}) creado correctamente.', tipo_msg='success'))


@app.route('/editar_usuario', methods=['POST'])
def editar_usuario():
    if not is_current_admin():
        return "No autorizado", 403
    usuario_original = (request.form.get('usuario_original') or '').strip()
    nuevo_usuario = (request.form.get('nuevo_usuario') or '').strip()
    nueva_contrasena = (request.form.get('nueva_contraseña') or '').strip()
    nuevo_rol = (request.form.get('rol') or 'empleado').strip().lower()
    if nuevo_rol not in ('admin', 'empleado'):
        nuevo_rol = 'empleado'

    users = load_users()
    if usuario_original not in users:
        return redirect(url_for('index', msg='Usuario no encontrado.', tipo_msg='error'))
    if not nuevo_usuario:
        return redirect(url_for('index', msg='El nombre de usuario no puede estar vacío.', tipo_msg='error'))
    if nuevo_usuario != usuario_original and nuevo_usuario in users:
        return redirect(url_for('index', msg=f'El usuario "{nuevo_usuario}" ya existe.', tipo_msg='error'))

    entry = users.pop(usuario_original)
    if nueva_contrasena:
        entry['password'] = generate_password_hash(nueva_contrasena)
    entry['role'] = nuevo_rol
    users[nuevo_usuario] = entry
    save_users(users)

    # Si se editó el usuario actualmente conectado, actualizar la sesión
    if session.get('username') == usuario_original:
        session['username'] = nuevo_usuario
        session['role'] = nuevo_rol

    return redirect(url_for('index', msg=f'Usuario "{nuevo_usuario}" actualizado correctamente.', tipo_msg='success'))


@app.route('/eliminar_usuario', methods=['POST'])
def eliminar_usuario():
    if not is_current_admin():
        return "No autorizado", 403
    usuario_a_eliminar = (request.form.get('usuario_a_eliminar') or '').strip()
    users = load_users()
    if usuario_a_eliminar in users:
        del users[usuario_a_eliminar]
        save_users(users)
        if session.get('username') == usuario_a_eliminar:
            session.pop('authenticated', None)
            session.pop('username', None)
            session.pop('role', None)
            return redirect(url_for('login'))
        return redirect(url_for('index', msg=f'Usuario "{usuario_a_eliminar}" eliminado.', tipo_msg='success'))
    return redirect(url_for('index', msg='No se encontró el usuario.', tipo_msg='error'))


@app.route('/api/historial', methods=['GET'])
def api_historial():
    return jsonify({"history": load_history()[:1000]})


@app.route('/merge_pdfs', methods=['POST'])
def merge_pdfs():
    original_files = request.files.getlist('original_pdfs')
    agregar_reverso = request.form.get('reverso', 'no').lower() == 'si'
    agregar_folio = request.form.get('folio', 'no').lower() == 'si'
    tipo_manual = (request.form.get('tipo_manual') or 'auto').strip().lower()
    estado_manual = (request.form.get('estado_manual') or 'auto').strip().upper()

    if len(original_files) > 20:
        return "No puedes subir más de 20 archivos.", 400

    processed_files = []
    detalles = []
    usuario_actual = session.get('username', 'sistema')

    for original_file in original_files:
        if not original_file or not original_file.filename:
            continue

        try:
            raw_pdf_bytes = original_file.read()
            original_pdf_reader = PdfReader(io.BytesIO(raw_pdf_bytes))
        except Exception as exc:
            detalles.append({
                "original": original_file.filename,
                "filename": original_file.filename,
                "tipo": "ERROR",
                "estado": None,
                "curp": None,
                "cadena": None,
                "folio": None,
                "warnings": [f"No se pudo leer el PDF: {exc}"],
                "ok": False
            })
            continue

        if not original_pdf_reader.pages:
            continue

        writer = PdfWriter()
        first_page = convert_to_pageobject(original_pdf_reader.pages[0])
        texto_pagina = first_page.extract_text() or ""
        warnings = []

        if len(texto_pagina.strip()) < 20:
            texto_ocr = intentar_ocr_pdf(raw_pdf_bytes)
            if len(texto_ocr.strip()) >= 20:
                texto_pagina = texto_ocr
                warnings.append("Texto extraído mediante OCR automático; verifica el tipo y estado.")
            else:
                warnings.append("El PDF parece escaneado o sin texto seleccionable; se recomienda usar selector manual.")

        if tipo_manual in ('nacimiento', 'matrimonio', 'defuncion', 'divorcio'):
            tipo_doc = tipo_manual
        else:
            tipo_doc = detectar_tipo_documento(texto_pagina)

        estado_detectado = None
        if agregar_reverso:
            if estado_manual != 'AUTO' and estado_manual in ESTADOS_LISTA:
                estado_detectado = estado_manual
            else:
                estado_detectado = detectar_estado(first_page)

        curp_estricta = _extraer_curp_limpia(texto_pagina)
        curp_qr = curp_estricta or extraer_curp(texto_pagina)
        cadena_digital = extraer_cadena_digital(texto_pagina)

        if not curp_estricta and not cadena_digital:
            warnings.append("No se detectó CURP ni cadena digital de 20 dígitos; se usó el nombre original.")
        elif not curp_estricta and cadena_digital:
            warnings.append("Sin CURP en el PDF; se renombró usando la cadena digital.")

        if tipo_doc == 'defuncion' and os.path.exists(resource_path('pdfs/MARCO DEFUNCION ORIGINAL.pdf')):
            marco_file = 'pdfs/MARCO DEFUNCION ORIGINAL.pdf'
        elif tipo_doc == 'matrimonio' and os.path.exists(resource_path('pdfs/MARCO MATRIMONIO ORIGINAL.pdf')):
            marco_file = 'pdfs/MARCO MATRIMONIO ORIGINAL.pdf'
        elif tipo_doc == 'divorcio' and os.path.exists(resource_path('pdfs/MARCO DIVORCIO ORIGINAL.pdf')):
            marco_file = 'pdfs/MARCO DIVORCIO ORIGINAL.pdf'
        else:
            marco_file = 'pdfs/MARCO NACIMIENTO ORIGINAL.pdf'

        with open(resource_path(marco_file), 'rb') as f:
            base_pdf_bytes = f.read()
        base_overlay = PdfReader(io.BytesIO(base_pdf_bytes)).pages[0]
        base_overlay.mediabox = first_page.mediabox
        base_copy = PageObject.create_blank_page(
            width=first_page.mediabox.width,
            height=first_page.mediabox.height
        )
        base_copy.merge_page(base_overlay)
        base_copy.merge_page(first_page)

        folio_num = None
        if agregar_folio:
            folio_overlay, folio_num = generar_folio_pdf(base_copy.mediabox)
            base_copy.merge_page(folio_overlay)

        writer.add_page(base_copy)
        for i in range(1, len(original_pdf_reader.pages)):
            writer.add_page(original_pdf_reader.pages[i])

        reverso_aplicado = None
        if agregar_reverso:
            if estado_detectado:
                reverso_path = resource_path(f'pdfs/reversos/{estado_detectado}.pdf')
                if os.path.exists(reverso_path):
                    with open(reverso_path, 'rb') as f:
                        reverso_reader = PdfReader(io.BytesIO(f.read()))
                    reverso_page = reverso_reader.pages[0]
                    reverso_page.mediabox = base_copy.mediabox
                    if curp_qr:
                        qr_overlay = generar_qr_con_texto(curp_qr, base_copy.mediabox)
                        reverso_page.merge_page(qr_overlay)
                    else:
                        warnings.append("No se agregó QR en el reverso porque no se detectó CURP.")
                    writer.add_page(reverso_page)
                    reverso_aplicado = estado_detectado
                else:
                    warnings.append(f"Estado {estado_detectado} detectado, pero no se encontró su PDF de reverso.")
            else:
                warnings.append("No se detectó el estado para agregar reverso. Puedes elegirlo manualmente.")

        output_pdf = io.BytesIO()
        writer.write(output_pdf)
        output_pdf.seek(0)

        nombre_salida, _ = construir_nombre_descarga(original_file.filename, texto_pagina, tipo_doc)
        abreviatura = obtener_abreviatura_acta(tipo_doc)

        # Control de duplicados del mismo día
        id_check = curp_estricta or cadena_digital
        hoy_prefijo = datetime.now().strftime("%d/%m/%Y")
        if id_check:
            for prev_h in load_history():
                if str(prev_h.get("identificador") or "") == id_check and str(prev_h.get("fecha") or "").startswith(hoy_prefijo):
                    warnings.append(f"Duplicado: {id_check} ya fue procesado hoy ({prev_h.get('fecha')} por {prev_h.get('usuario')}).")
                    break

        detalle = {
            "fecha": datetime.now().strftime("%d/%m/%Y %H:%M"),
            "usuario": usuario_actual,
            "original": original_file.filename,
            "filename": nombre_salida,
            "tipo": abreviatura,
            "estado": reverso_aplicado or "—",
            "curp": curp_estricta or "—",
            "cadena": cadena_digital or "—",
            "folio": folio_num or "—",
            "warnings": warnings,
            "ok": True
        }
        detalles.append(detalle)
        append_history({
            "fecha": detalle["fecha"],
            "usuario": detalle["usuario"],
            "filename": detalle["filename"],
            "tipo": detalle["tipo"],
            "estado": detalle["estado"],
            "identificador": curp_estricta or cadena_digital or original_file.filename,
            "folio": detalle["folio"]
        })

        processed_files.append({
            "filename": nombre_salida,
            "content": output_pdf,
            "meta": detalle
        })

    if not processed_files:
        return "No se procesó ningún archivo válido.", 400

    if request.headers.get('X-Requested-With') == 'fetch':
        payload = []
        for file in processed_files:
            file["content"].seek(0)
            b64_data = base64.b64encode(file["content"].read()).decode('ascii')
            payload.append({
                "filename": file["filename"],
                "data_b64": b64_data,
                "meta": file["meta"]
            })
        return jsonify({
            "files": payload,
            "detalles": detalles,
            "history": load_history()[:1000]
        })

    if len(processed_files) == 1:
        processed_files[0]["content"].seek(0)
        return send_file(
            processed_files[0]["content"],
            mimetype='application/pdf',
            as_attachment=True,
            download_name=processed_files[0]["filename"]
        )

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, 'w') as zipf:
        for file in processed_files:
            file["content"].seek(0)
            zipf.writestr(file["filename"], file["content"].read())
    zip_buffer.seek(0)
    return send_file(
        zip_buffer,
        mimetype='application/zip',
        as_attachment=True,
        download_name='pdf_combinados.zip'
    )



@app.route('/api/db_status', methods=['GET'])
def api_db_status():
    if not is_current_admin():
        return jsonify({"error": "No autorizado"}), 403
    return jsonify({
        "engine": "supabase_postgres" if USE_SUPABASE else "local_json",
        "database_url_configured": bool(DATABASE_URL)
    })



@app.route('/manifest.json')
def manifest_json():
    return send_file(
        os.path.join(app.static_folder, 'manifest.json'),
        mimetype='application/manifest+json'
    )


@app.route('/sw.js')
def service_worker():
    resp = send_file(
        os.path.join(app.static_folder, 'sw.js'),
        mimetype='application/javascript'
    )
    resp.headers['Service-Worker-Allowed'] = '/'
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


@app.route('/offline')
def offline_page():
    return render_template('offline.html')



@app.route('/api/bot/procesar_pdf', methods=['POST'])
def api_bot_procesar_pdf():
    bot_key_expected = (os.environ.get('BOT_API_KEY') or '').strip()
    bot_key_received = (request.headers.get('X-Bot-Key') or '').strip()
    if not bot_key_expected or bot_key_received != bot_key_expected:
        return jsonify({"error": "Llave del bot inválida o no configurada."}), 403

    original_file = request.files.get('file')
    if not original_file or not original_file.filename:
        return jsonify({"error": "No se recibió ningún archivo PDF."}), 400

    agregar_reverso = (request.form.get('reverso') or 'no').strip().lower() == 'si'
    agregar_folio = (request.form.get('folio') or 'no').strip().lower() == 'si'
    tipo_manual = (request.form.get('tipo_manual') or 'auto').strip().lower()
    estado_manual = (request.form.get('estado_manual') or 'AUTO').strip().upper()
    solicitante = (request.form.get('usuario') or 'whatsapp-bot').strip()

    try:
        raw_pdf_bytes = original_file.read()
        original_pdf_reader = PdfReader(io.BytesIO(raw_pdf_bytes))
    except Exception as exc:
        return jsonify({"error": f"No se pudo leer el PDF: {exc}"}), 400

    if not original_pdf_reader.pages:
        return jsonify({"error": "El PDF no contiene páginas."}), 400

    writer = PdfWriter()
    first_page = convert_to_pageobject(original_pdf_reader.pages[0])
    texto_pagina = first_page.extract_text() or ""
    warnings = []

    if len(texto_pagina.strip()) < 20:
        texto_ocr = intentar_ocr_pdf(raw_pdf_bytes)
        if len(texto_ocr.strip()) >= 20:
            texto_pagina = texto_ocr
            warnings.append("Texto extraído con OCR; verifica el tipo y estado.")
        else:
            warnings.append("PDF escaneado sin texto seleccionable.")

    if tipo_manual in ('nacimiento', 'matrimonio', 'defuncion', 'divorcio'):
        tipo_doc = tipo_manual
    else:
        tipo_doc = detectar_tipo_documento(texto_pagina)

    estado_detectado = None
    if agregar_reverso:
        if estado_manual != 'AUTO' and estado_manual in ESTADOS_LISTA:
            estado_detectado = estado_manual
        else:
            estado_detectado = detectar_estado(first_page)

    curp_estricta = _extraer_curp_limpia(texto_pagina)
    curp_qr = curp_estricta or extraer_curp(texto_pagina)
    cadena_digital = extraer_cadena_digital(texto_pagina)

    if tipo_doc == 'defuncion' and os.path.exists(resource_path('pdfs/MARCO DEFUNCION ORIGINAL.pdf')):
        marco_file = 'pdfs/MARCO DEFUNCION ORIGINAL.pdf'
    elif tipo_doc == 'matrimonio' and os.path.exists(resource_path('pdfs/MARCO MATRIMONIO ORIGINAL.pdf')):
        marco_file = 'pdfs/MARCO MATRIMONIO ORIGINAL.pdf'
    elif tipo_doc == 'divorcio' and os.path.exists(resource_path('pdfs/MARCO DIVORCIO ORIGINAL.pdf')):
        marco_file = 'pdfs/MARCO DIVORCIO ORIGINAL.pdf'
    else:
        marco_file = 'pdfs/MARCO NACIMIENTO ORIGINAL.pdf'

    with open(resource_path(marco_file), 'rb') as f:
        base_overlay = PdfReader(io.BytesIO(f.read())).pages[0]
    base_overlay.mediabox = first_page.mediabox
    base_copy = PageObject.create_blank_page(
        width=first_page.mediabox.width,
        height=first_page.mediabox.height
    )
    base_copy.merge_page(base_overlay)
    base_copy.merge_page(first_page)

    folio_num = None
    if agregar_folio:
        folio_overlay, folio_num = generar_folio_pdf(base_copy.mediabox)
        base_copy.merge_page(folio_overlay)

    writer.add_page(base_copy)
    for i in range(1, len(original_pdf_reader.pages)):
        writer.add_page(original_pdf_reader.pages[i])

    reverso_aplicado = None
    if agregar_reverso:
        if estado_detectado:
            reverso_path = resource_path(f'pdfs/reversos/{estado_detectado}.pdf')
            if os.path.exists(reverso_path):
                with open(reverso_path, 'rb') as f:
                    reverso_page = PdfReader(io.BytesIO(f.read())).pages[0]
                reverso_page.mediabox = base_copy.mediabox
                if curp_qr:
                    qr_overlay = generar_qr_con_texto(curp_qr, base_copy.mediabox)
                    reverso_page.merge_page(qr_overlay)
                else:
                    warnings.append("Sin CURP: no se agregó QR en el reverso.")
                writer.add_page(reverso_page)
                reverso_aplicado = estado_detectado
            else:
                warnings.append(f"No se encontró el reverso de {estado_detectado}.")
        else:
            warnings.append("No se detectó el estado para agregar reverso.")

    output_pdf = io.BytesIO()
    writer.write(output_pdf)
    output_pdf.seek(0)

    nombre_salida, _ = construir_nombre_descarga(original_file.filename, texto_pagina, tipo_doc)
    abreviatura = obtener_abreviatura_acta(tipo_doc)

    append_history({
        "fecha": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "usuario": solicitante,
        "filename": nombre_salida,
        "tipo": abreviatura,
        "estado": reverso_aplicado or "—",
        "identificador": curp_estricta or cadena_digital or original_file.filename,
        "folio": folio_num or "—"
    })

    b64_data = base64.b64encode(output_pdf.read()).decode('ascii')
    return jsonify({
        "filename": nombre_salida,
        "data_b64": b64_data,
        "tipo": abreviatura,
        "estado": reverso_aplicado or "—",
        "folio": folio_num or "—",
        "warnings": warnings
    })


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 10000))
    app.run(host='0.0.0.0', port=port)
