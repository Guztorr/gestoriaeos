"""Script para migrar tus archivos JSON locales a Supabase/PostgreSQL.

Uso (en tu terminal local, con DATABASE_URL configurado):
    set DATABASE_URL=postgresql://...   (Windows CMD)
    $env:DATABASE_URL="postgresql://..." (PowerShell)
    python migrar_a_supabase.py
"""
import json
import os
import sys

def read_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def main():
    db_url = (os.environ.get("DATABASE_URL") or "").strip()
    if not db_url:
        print("ERROR: Define la variable de entorno DATABASE_URL con la cadena de conexión de Supabase.")
        sys.exit(1)

    import app as gestoria_app
    if not gestoria_app.USE_SUPABASE:
        print("ERROR: No se pudo conectar a Supabase. Revisa DATABASE_URL y que psycopg2-binary esté instalado.")
        sys.exit(1)

    users = read_json("usuarios.json", {})
    if isinstance(users, dict) and users:
        gestoria_app.save_users(users)
        print(f"Usuarios migrados: {len(users)}")

    clients = read_json("clientes.json", [])
    if isinstance(clients, list) and clients:
        gestoria_app.save_clients(clients)
        print(f"Clientes migrados: {len(clients)}")

    services = read_json("servicios.json", [])
    if isinstance(services, list) and services:
        gestoria_app.save_services(services)
        print(f"Servicios migrados: {len(services)}")

    cortes = read_json("cortes_actuales.json", [])
    if isinstance(cortes, list):
        gestoria_app.save_active_cortes(cortes)
        print(f"Cortes actuales migrados: {len(cortes)}")

    cortes_hist = read_json("cortes_historial.json", [])
    if isinstance(cortes_hist, list) and cortes_hist:
        gestoria_app.save_cortes_historial(cortes_hist)
        print(f"Cortes archivados migrados: {len(cortes_hist)}")

    history = read_json("historial.json", [])
    if isinstance(history, list) and history:
        with gestoria_app.get_db_conn() as conn:
            with conn.cursor() as cur:
                for entry in reversed(history):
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
        print(f"Registros de historial migrados: {len(history)}")

    print("Migración completada correctamente.")

if __name__ == "__main__":
    main()
