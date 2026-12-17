-- Todos los tiempos son epoch en segundos. Nunca se borra un usuario: se desactiva.
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin', 'viewer')),
  active INTEGER NOT NULL DEFAULT 1,
  must_change_password INTEGER NOT NULL DEFAULT 0,
  totp_secret_enc TEXT,
  totp_enabled INTEGER NOT NULL DEFAULT 0,
  totp_last_counter INTEGER NOT NULL DEFAULT 0,
  failed_count INTEGER NOT NULL DEFAULT 0,
  locked_until INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL,
  last_login_at INTEGER
);

CREATE TABLE IF NOT EXISTS recovery_codes (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users (id),
  code_hash TEXT NOT NULL,
  used_at INTEGER
);
CREATE INDEX IF NOT EXISTS recovery_codes_user ON recovery_codes (user_id);

CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users (id),
  token_hash TEXT NOT NULL UNIQUE,
  csrf_token TEXT NOT NULL,
  mfa_passed INTEGER NOT NULL,
  created_at INTEGER NOT NULL,
  last_seen_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  ip TEXT NOT NULL,
  user_agent TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions (user_id);

CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY,
  at INTEGER NOT NULL,
  actor_email TEXT NOT NULL,
  action TEXT NOT NULL,
  target_email TEXT NOT NULL,
  ip TEXT NOT NULL,
  detail TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ip_attempts (
  ip TEXT PRIMARY KEY,
  window_start INTEGER NOT NULL,
  count INTEGER NOT NULL,
  -- Si ya se registró en la auditoría la transición a bloqueado de esta ventana (M6):
  -- evita una fila de auditoría por cada intento siguiente de una IP ya bloqueada.
  blocked_logged INTEGER NOT NULL DEFAULT 0
);

-- Escucha continua: un programa por sesión de Iniciar/Detener. Una sola fila con
-- ended_at IS NULL a la vez (agent/programs.py lo hace cumplir, no un CHECK: SQLite no
-- tiene índices parciales sobre una condición NULL portables entre versiones viejas).
CREATE TABLE IF NOT EXISTS programas (
  id INTEGER PRIMARY KEY,
  started_at INTEGER NOT NULL,
  ended_at INTEGER,
  operator_email TEXT NOT NULL,
  theme TEXT NOT NULL DEFAULT 'noche',
  audio_seconds INTEGER NOT NULL DEFAULT 0,
  cost_usd TEXT NOT NULL DEFAULT '0',
  -- Tope de reconexiones de /estudio/programas/{id}/clave (minor, ronda 1). Va directo
  -- en el CREATE para una base nueva; db.migrate() también la agrega vía
  -- add_column_if_missing para una base que ya tenía `programas` sin esta columna.
  reconnects INTEGER NOT NULL DEFAULT 0
);

-- Todo lo que se transcribe mientras el programa está activo (regla de retención de
-- CLAUDE.md §11: solo se graba al aire). `triggered` marca la frase que disparó a DORI.
CREATE TABLE IF NOT EXISTS transcripciones (
  id INTEGER PRIMARY KEY,
  programa_id INTEGER NOT NULL REFERENCES programas (id),
  t_s INTEGER NOT NULL,
  text TEXT NOT NULL,
  triggered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS transcripciones_programa ON transcripciones (programa_id, t_s);

CREATE TABLE IF NOT EXISTS turnos (
  id INTEGER PRIMARY KEY,
  created_at INTEGER NOT NULL,
  operator_email TEXT NOT NULL,
  instructions_hash TEXT NOT NULL,
  question TEXT NOT NULL DEFAULT '',
  pass_at INTEGER,
  closed_at INTEGER,
  -- Sin CHECK a propósito (hallazgo importante 1, ronda 1): la validación real vive en
  -- turns.close() contra turns.RESULTS. Un CHECK acá es una segunda fuente de verdad
  -- que se desincroniza — agregar 'silenciado' a RESULTS sin acordarse de este CHECK
  -- (como pasó) deja turns.close() reventando con IntegrityError (500) contra
  -- cualquier base que ya tenga la tabla creada. db.migrate() reconstruye sin CHECK
  -- cualquier `turnos` vieja que todavía lo tenga (_rebuild_turnos_without_check).
  result TEXT,
  answer TEXT NOT NULL DEFAULT '',
  first_audio_ms INTEGER,
  audio_ms INTEGER
);

CREATE TABLE IF NOT EXISTS herramientas (
  id INTEGER PRIMARY KEY,
  turno_id INTEGER NOT NULL REFERENCES turnos (id),
  at INTEGER NOT NULL,
  name TEXT NOT NULL,
  arguments TEXT NOT NULL,
  result_summary TEXT NOT NULL DEFAULT '',
  ms INTEGER NOT NULL,
  cost_usd TEXT NOT NULL DEFAULT '0',
  error TEXT,
  -- Finding 4 de la revisión final: 1 cuando el transporte HTTP respondió 2xx (se
  -- cobró), aunque el contenido no sirviera y `error` quede NOT NULL. Los topes de
  -- DORI_HERRAMIENTAS_MAX_PROGRAMA/DORI_IMAGENES_MAX_PROGRAMA cuentan por esta columna,
  -- no por "error IS NULL". Va directo en el CREATE para una base nueva; hallazgo
  -- importante 1 (ronda 1): sí había una base desplegada de `herramientas` de antes de
  -- esta columna — db.migrate() también la agrega vía add_column_if_missing.
  billed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS herramientas_at ON herramientas (at);

CREATE TABLE IF NOT EXISTS imagenes (
  id INTEGER PRIMARY KEY,
  turno_id INTEGER NOT NULL REFERENCES turnos (id),
  created_at INTEGER NOT NULL,
  file TEXT NOT NULL,
  description TEXT NOT NULL,
  shown_at INTEGER,
  hidden_at INTEGER
);

-- Estado compartido con el overlay: una sola fila por clave.
CREATE TABLE IF NOT EXISTS overlay_estado (
  key TEXT PRIMARY KEY,
  value TEXT,
  updated_at INTEGER NOT NULL
);
