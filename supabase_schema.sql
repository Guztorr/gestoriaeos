-- Esquema PostgreSQL para Supabase - Gestoría Yazareth
-- Puedes ejecutar este script en: Supabase -> SQL Editor -> New query
-- (El archivo app.py también crea estas tablas automáticamente al iniciar si DATABASE_URL está configurado.)

CREATE TABLE IF NOT EXISTS usuarios (
    username TEXT PRIMARY KEY,
    password TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'empleado',
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS clientes (
    id TEXT PRIMARY KEY,
    nombre TEXT NOT NULL,
    telefono TEXT DEFAULT '',
    servicios JSONB NOT NULL DEFAULT '[]'::jsonb,
    creado TEXT DEFAULT '',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS servicios (
    id TEXT PRIMARY KEY,
    nombre TEXT NOT NULL,
    costo DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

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

CREATE TABLE IF NOT EXISTS cortes_actuales (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    data JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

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

INSERT INTO cortes_actuales (id, data)
VALUES (1, '[]'::jsonb)
ON CONFLICT (id) DO NOTHING;
