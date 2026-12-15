# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha

import hashlib
import json
import re
import threading
from datetime import datetime, timedelta

try:
    import psycopg2
    import psycopg2.extras
    import psycopg2.extensions
    PSYCOPG2_OK = True
except ImportError:
    PSYCOPG2_OK = False

from qgis.core import QgsVectorLayer, QgsDataSourceUri

from .olofsson import pick_fields
from .db_config import (
    DB_HOST, DB_PORT, DB_NAME,
    DB_ADMIN_USER, DB_ADMIN_PASS,
    DB_USER_USER, DB_USER_PASS,
    BIOMAS, CLASSES_POR_BIOMA,
    DATABASE_CONFIG, VALIDACAO_CAMADAS,
)


# classes_custom.analyst value of the project-wide class list
PROJECT_CLASSES_OWNER = '__projeto__'
# the schema "prodes" holds the lists of every biome, so the project list is marked with the
# biome and the project; the old unmarked list was saved by the Amazônia Prodes and is still
# read (only) there, until the next save replaces it
LEGACY_CLASSES_OWNER = {('Amazônia', 'Prodes'): PROJECT_CLASSES_OWNER}


def project_classes_owner(biome, project_type):
    """classes_custom.analyst value of the class list of one biome and project."""
    return f'{PROJECT_CLASSES_OWNER}{biome}|{project_type}'


def _hash_password(password: str) -> str:
    return hashlib.sha256(password.encode('utf-8')).hexdigest()


def sanitize_text(text: str) -> str:
    replacements = {
        'á':'a','à':'a','ã':'a','â':'a','ä':'a',
        'é':'e','ê':'e','ë':'e','è':'e',
        'í':'i','î':'i','ï':'i','ì':'i',
        'ó':'o','ô':'o','õ':'o','ö':'o','ò':'o',
        'ú':'u','û':'u','ü':'u','ù':'u',
        'ç':'c','ñ':'n',
        'Á':'A','À':'A','Ã':'A','Â':'A',
        'É':'E','Ê':'E','Í':'I','Ó':'O',
        'Ô':'O','Õ':'O','Ú':'U','Ç':'C',
    }
    r = text
    for k, v in replacements.items():
        r = r.replace(k, v)
    r = re.sub(r'[^A-Za-z0-9]', '_', r)
    r = re.sub(r'_+', '_', r).strip('_')
    return r


class ValidationTable:
    """One validation table of the database. Its methods are called from a worker thread."""

    def __init__(self, conn_args, schema, table, geom, pk, cols):
        self._args, self._conn, self._lock = conn_args, None, threading.Lock()
        self.schema, self.table, self.geom, self.pk = schema, table, geom, pk
        self.f_original, self.f_label = pick_fields(cols)
        self.f_tile = 'tile' if 'tile' in cols else None
        write, options = cols.get(self.f_label, (False, None))
        self.writable = bool(write and pk and self.f_label)
        self.options = list(options or [])      # values accepted by the column ([] = any text)
        self.total = self.done = 0
        self.task = {}      # row of public.validation_tasks: who has the layer and its stage

    @property
    def key(self):
        return f'{self.schema}.{self.table}'

    @staticmethod
    def _q(name):
        return '"' + name.replace('"', '""') + '"'

    def _from(self):
        return f'{self._q(self.schema)}.{self._q(self.table)}'

    def _label(self):
        """SQL of the label ('' = pending)."""
        if not self.f_label:
            return "''"
        return f"coalesce(nullif(btrim({self._q(self.f_label)}::text), 'NA'), '')"

    def count(self, cur):
        cur.execute(f"SELECT count(*), count(*) FILTER (WHERE {self._label()} <> '') FROM {self._from()}")
        self.total, self.done = cur.fetchone()

    def _run(self, fn):
        """fn(cursor) in the connection kept for this table; opened again if it was dropped."""
        with self._lock:
            for attempt in (0, 1):
                try:
                    if self._conn is None or self._conn.closed:
                        self._conn = DBManager._connect(*self._args)
                        with self._conn.cursor() as cur:
                            cur.execute("SET statement_timeout = 20000")
                        self._conn.commit()
                    with self._conn.cursor() as cur:
                        out = fn(cur)
                    self._conn.commit()
                    return out
                except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
                    timeout = isinstance(e, psycopg2.extensions.QueryCanceledError)
                    self._close()
                    if attempt or timeout:
                        raise
                except Exception:
                    self._conn.rollback()
                    raise

    def load(self):
        """[(id, map class, label, tile, lon, lat)]"""
        pk = self._q(self.pk) if self.pk else 'row_number() OVER ()'
        tile = f'{self._q(self.f_tile)}::text' if self.f_tile else "''"
        g = f'ST_Transform(ST_GeometryN({self._q(self.geom)}, 1), 4326)'

        def run(cur):
            cur.execute(f"""SELECT {pk}, {self._q(self.f_original)}::text, {self._label()}, {tile},
                                   ST_X({g}), ST_Y({g})
                              FROM {self._from()} WHERE NOT ST_IsEmpty({self._q(self.geom)}) ORDER BY 1""")
            return cur.fetchall()
        return self._run(run)

    def save(self, ident, old, new):
        """
        Writes the label if it is still `old` in the table. Returns the label now stored: another
        value than `new` means that someone else changed this point meanwhile (nothing is written).
        """
        def run(cur):
            cur.execute(f"UPDATE {self._from()} SET {self._q(self.f_label)} = %s "
                        f"WHERE {self._q(self.pk)} = %s AND {self._label()} = %s", (new or None, ident, old))
            if cur.rowcount:
                return new
            cur.execute(f"SELECT {self._label()} FROM {self._from()} WHERE {self._q(self.pk)} = %s", (ident,))
            row = cur.fetchone()
            if row is None:
                raise RuntimeError('o ponto não existe mais no banco')
            return row[0]
        return self._run(run)

    def _close(self):
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = None

    def close(self):
        with self._lock:
            self._close()


class DBManager:

    SCHEMA_MAP = {
        ('Amazônia', 'Prodes'): {
            'schema': 'prodes',
            'table': 'prodes_amz_2026',
            'tiles': ('public', 'tiles_amz'),
            'subregioes': None,
        },
        # disabled project, kept for when it is enabled again
        # ('Amazônia', 'Vegetação Secundária'): {
        #     'schema': 'veg_sec',
        #     'table': 'vs_amz_2026',
        #     'tiles': ('public', 'tiles_amz'),
        #     'subregioes': None,
        # },
        ('Pantanal', 'Prodes'): {
            'schema': 'prodes',
            'table': 'prodes_ptn_2026',
            'tiles': ('public', 'tiles_ptn'),
            'subregioes': ('public', 'subregioes_ptn'),
        },
        ('Pantanal', 'Vegetação Secundária'): {
            'schema': 'vs_2024',
            'table': 'output',
            'tiles': ('public', 'tiles_ptn'),
            'subregioes': None,
        },
    }

    def __init__(self):
        self._conn = None

    @staticmethod
    def _connect(host, port, dbname, user, password):
        if not PSYCOPG2_OK:
            raise RuntimeError(
                'A biblioteca psycopg2 não está instalada.\n'
                'No OSGeo4W Shell execute:\n'
                '  pip install psycopg2-binary'
            )
        if not host:
            raise RuntimeError('Banco de dados não configurado (db_secrets.py ausente).')
        # Without these limits a dropped network (VPN, Wi-Fi) holds the query for about 15 min on
        # Linux, whose TCP retries far longer than on Windows, and QGIS freezes meanwhile
        opts = {'connect_timeout': 8, 'keepalives': 1, 'keepalives_idle': 10,
                'keepalives_interval': 5, 'keepalives_count': 3}
        if psycopg2.extensions.libpq_version() >= 120000:
            opts['tcp_user_timeout'] = 20000
        conn = psycopg2.connect(host=host, port=port, dbname=dbname,
                                user=user, password=password, **opts)
        conn.autocommit = False
        return conn

    def _admin_conn(self):
        return self._connect(DB_HOST, DB_PORT, DB_NAME, DB_ADMIN_USER, DB_ADMIN_PASS)

    def _get_project_conn_params(self, biome, project_type):
        return DATABASE_CONFIG.get((biome, project_type),
                                   {'host': DB_HOST, 'port': DB_PORT,
                                    'dbname': DB_NAME,
                                    'admin_user': DB_ADMIN_USER,
                                    'admin_pass': DB_ADMIN_PASS,
                                    'user_user': DB_USER_USER,
                                    'user_pass': DB_USER_PASS})

    def _project_admin_conn(self, biome, project_type):
        p = self._get_project_conn_params(biome, project_type)
        return self._connect(p['host'], p['port'], p['dbname'], p['admin_user'], p['admin_pass'])

    def _project_user_conn(self, biome, project_type):
        p = self._get_project_conn_params(biome, project_type)
        return self._connect(p['host'], p['port'], p['dbname'], p['user_user'], p['user_pass'])

    # ------------------------------------------------------------------ validation
    _TASK_COLS = ('analyst_1', 'start_date_1', 'finished_1', 'end_date_1',
                  'analyst_2', 'start_date_2', 'finished_2', 'end_date_2')

    def validation_tables(self, biome, project_type, admin=False):
        """
        Validation point tables of the project (VALIDACAO_CAMADAS) that the account may read:
        [ValidationTable], each with its task. The account of the analysts sees and writes only
        where the database allows it; administrators use their own account.
        """
        where, params = [], []
        for item in VALIDACAO_CAMADAS.get((biome, project_type), ()):
            schema, _, prefix = item.partition('.')
            where.append('(g.f_table_schema = %s AND g.f_table_name LIKE %s)')
            params += [schema, prefix.replace('_', r'\_') + '%']
        if not where:
            return []
        p = self._get_project_conn_params(biome, project_type)
        acc = 'admin' if admin else 'user'
        args = (p['host'], p['port'], p['dbname'], p[f'{acc}_user'], p[f'{acc}_pass'])
        conn = self._connect(*args)
        out = []
        try:
            cur = conn.cursor()
            cur.execute("SET statement_timeout = 30000")
            cur.execute(f"""
                SELECT g.f_table_schema, g.f_table_name, g.f_geometry_column, c.oid,
                       (SELECT a.attname FROM pg_index i JOIN pg_attribute a
                          ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
                         WHERE i.indrelid = c.oid AND i.indisprimary AND i.indnatts = 1)
                  FROM geometry_columns g
                  JOIN pg_namespace n ON n.nspname = g.f_table_schema
                  JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = g.f_table_name
                 WHERE g.type IN ('POINT', 'MULTIPOINT', 'GEOMETRY')
                   AND g.f_table_name ILIKE '%%valida%%' AND has_table_privilege(c.oid, 'SELECT')
                   AND ({' OR '.join(where)})
                 ORDER BY 1, 2""", params)
            for schema, table, geom, oid, pk in cur.fetchall():
                cur.execute("""
                    SELECT a.attname, has_column_privilege(a.attrelid, a.attnum, 'UPDATE'),
                           (SELECT array_agg(e.enumlabel::text ORDER BY e.enumsortorder)
                              FROM pg_enum e WHERE e.enumtypid = a.atttypid)
                      FROM pg_attribute a WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped
                     ORDER BY a.attnum""", (oid,))
                cols = {name: (write, options) for name, write, options in cur.fetchall()}
                t = ValidationTable(args, schema, table, geom, pk, cols)
                if t.f_original:
                    t.count(cur)
                    out.append(t)
        finally:
            conn.close()
        if out:
            tasks = self.validation_task(biome, project_type, None, None, 'list')
            for t in out:
                t.task = tasks.get(t.key, {})
        return out

    def validation_task(self, biome, project_type, layer, user, action):
        """
        Who has each validation layer and its stage, in public.validation_tasks (one analyst per
        layer, then one auditor). action:
          'list'         {layer: task} of every layer with a task
          'lock'         takes the free layer for `user`
          'lock_audit'   takes the audit of the finished layer for `user`
          'finish'       ends the interpretation of `user`
          'finish_audit' ends the audit of `user`
          'release'      frees the layer (administrators); the labels stay
        Returns the task of the layer ({} = free) or, for 'list', the dict of all of them.
        """
        conn = self._project_admin_conn(biome, project_type)
        try:
            cur = conn.cursor()
            cur.execute("SET statement_timeout = 20000")
            cur.execute("SELECT to_regclass('public.validation_tasks') IS NOT NULL")
            if not cur.fetchone()[0]:
                if action == 'list':
                    return {}      # nobody took a layer yet: listing never writes to the database
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS public.validation_tasks (
                        layer        VARCHAR(200) PRIMARY KEY,
                        analyst_1    VARCHAR(100),
                        start_date_1 TIMESTAMP,
                        finished_1   BOOLEAN NOT NULL DEFAULT FALSE,
                        end_date_1   TIMESTAMP,
                        analyst_2    VARCHAR(100),
                        start_date_2 TIMESTAMP,
                        finished_2   BOOLEAN NOT NULL DEFAULT FALSE,
                        end_date_2   TIMESTAMP)""")
            if action == 'lock':
                cur.execute("""
                    INSERT INTO public.validation_tasks (layer, analyst_1, start_date_1) VALUES (%s, %s, now())
                    ON CONFLICT (layer) DO UPDATE SET analyst_1 = EXCLUDED.analyst_1,
                                                      start_date_1 = EXCLUDED.start_date_1
                     WHERE validation_tasks.analyst_1 IS NULL""", (layer, user))
            elif action == 'lock_audit':
                cur.execute("""
                    UPDATE public.validation_tasks SET analyst_2 = %s, start_date_2 = now()
                     WHERE layer = %s AND finished_1 AND analyst_2 IS NULL""", (user, layer))
            elif action == 'finish':
                cur.execute("""
                    UPDATE public.validation_tasks SET finished_1 = TRUE, end_date_1 = now()
                     WHERE layer = %s AND analyst_1 = %s AND NOT finished_1""", (layer, user))
            elif action == 'finish_audit':
                cur.execute("""
                    UPDATE public.validation_tasks SET finished_2 = TRUE, end_date_2 = now()
                     WHERE layer = %s AND analyst_2 = %s AND NOT finished_2""", (layer, user))
            elif action == 'release':
                cur.execute("DELETE FROM public.validation_tasks WHERE layer = %s", (layer,))
            elif action != 'list':
                raise ValueError(action)
            conn.commit()
            cols = ', '.join(self._TASK_COLS)
            if action == 'list':
                cur.execute(f"SELECT layer, {cols} FROM public.validation_tasks")
                return {r[0]: dict(zip(self._TASK_COLS, r[1:])) for r in cur.fetchall()}
            cur.execute(f"SELECT {cols} FROM public.validation_tasks WHERE layer = %s", (layer,))
            row = cur.fetchone()
            return dict(zip(self._TASK_COLS, row)) if row else {}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def test_connection(self):
        if not PSYCOPG2_OK:
            return False, 'psycopg2 não instalado.'
        try:
            conn = self._admin_conn()
            conn.close()
            return True, ''
        except Exception as e:
            return False, str(e)

    def bootstrap(self):
        conn = self._admin_conn()
        cur  = conn.cursor()
        try:
            cur.execute("CREATE EXTENSION IF NOT EXISTS postgis;")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS public.biome_config (
                    bioma     VARCHAR(80) PRIMARY KEY,
                    max_scale INTEGER DEFAULT 10000
                );
            """)
            for bioma in BIOMAS.keys():
                cur.execute("""
                    INSERT INTO public.biome_config (bioma, max_scale)
                    VALUES (%s, 10000)
                    ON CONFLICT (bioma) DO NOTHING;
                """, (bioma,))

            cur.execute("""
                CREATE TABLE IF NOT EXISTS public.user_biomes (
                    username   VARCHAR(80) NOT NULL,
                    biome      VARCHAR(80) NOT NULL,
                    PRIMARY KEY (username, biome)
                );
            """)
            cur.execute("""
                INSERT INTO public.user_biomes (username, biome)
                SELECT username, bioma_padrao
                FROM public.interpreters
                WHERE bioma_padrao IS NOT NULL
                ON CONFLICT (username, biome) DO NOTHING;
            """)

            for (biome, project), config in self.SCHEMA_MAP.items():
                if (biome, project) in DATABASE_CONFIG:
                    continue

                schema = config['schema']
                table = config['table']
                tiles_schema, tiles_table = config['tiles']
                sub_info = config.get('subregioes')

                cur.execute(f"""
                    CREATE TABLE IF NOT EXISTS {schema}.{table} (
                        fid         SERIAL PRIMARY KEY,
                        label       VARCHAR(150),
                        analyst     VARCHAR(100),
                        biome       VARCHAR(50),
                        date        DATE DEFAULT CURRENT_DATE,
                        prodes      VARCHAR(10),
                        area_m2     DOUBLE PRECISION,
                        px_size     INTEGER,
                        window_px   INTEGER,
                        ecoregion   VARCHAR(150),
                        tile        VARCHAR(150),
                        audit       VARCHAR(100),
                        label_audit VARCHAR(150),
                        geom        GEOMETRY(Polygon, 4674)
                    );
                """)

                cur.execute(f"""
                    CREATE INDEX IF NOT EXISTS idx_{table}_geom
                    ON {schema}.{table} USING GIST(geom);
                """)
                cur.execute(f"""
                    CREATE INDEX IF NOT EXISTS idx_{table}_analyst
                    ON {schema}.{table}(analyst);
                """)
                cur.execute(f"""
                    CREATE INDEX IF NOT EXISTS idx_{table}_biome
                    ON {schema}.{table}(biome);
                """)

                if biome == 'Amazônia' and project == 'Prodes':
                    cur.execute(f"""
                        CREATE OR REPLACE FUNCTION {schema}.fill_tile_{table}()
                        RETURNS TRIGGER AS $$
                        BEGIN
                            SELECT t.tile INTO NEW.tile
                            FROM {tiles_schema}.{tiles_table} t
                            WHERE ST_Intersects(NEW.geom, t.geom)
                            LIMIT 1;
                            RETURN NEW;
                        END;
                        $$ LANGUAGE plpgsql;
                    """)
                    cur.execute(f"DROP TRIGGER IF EXISTS trg_tile ON {schema}.{table};")
                    cur.execute(f"""
                        CREATE TRIGGER trg_tile
                        BEFORE INSERT OR UPDATE ON {schema}.{table}
                        FOR EACH ROW EXECUTE FUNCTION {schema}.fill_tile_{table}();
                    """)
                else:
                    sub_schema, sub_table = sub_info if sub_info else (None, None)
                    if sub_info:
                        cur.execute(f"""
                            CREATE OR REPLACE FUNCTION {schema}.fill_info_{table}()
                            RETURNS TRIGGER AS $$
                            BEGIN
                                SELECT t.tile INTO NEW.tile
                                FROM {tiles_schema}.{tiles_table} t
                                WHERE ST_Intersects(NEW.geom, t.geom)
                                LIMIT 1;

                                SELECT public.sanitize_text(s.eco) INTO NEW.ecoregion
                                FROM {sub_schema}.{sub_table} s
                                WHERE ST_Intersects(NEW.geom, s.geom)
                                LIMIT 1;

                                RETURN NEW;
                            END;
                            $$ LANGUAGE plpgsql;
                        """)
                    else:
                        cur.execute(f"""
                            CREATE OR REPLACE FUNCTION {schema}.fill_info_{table}()
                            RETURNS TRIGGER AS $$
                            BEGIN
                                SELECT t.tile INTO NEW.tile
                                FROM {tiles_schema}.{tiles_table} t
                                WHERE ST_Intersects(NEW.geom, t.geom)
                                LIMIT 1;
                                RETURN NEW;
                            END;
                            $$ LANGUAGE plpgsql;
                        """)
                    cur.execute(f"DROP TRIGGER IF EXISTS trg_info ON {schema}.{table};")
                    cur.execute(f"""
                        CREATE TRIGGER trg_info
                        BEFORE INSERT OR UPDATE ON {schema}.{table}
                        FOR EACH ROW EXECUTE FUNCTION {schema}.fill_info_{table}();
                    """)

                cur.execute(f"""
                    CREATE OR REPLACE VIEW {schema}.vw_contagem_{table} AS
                    SELECT analyst, tile, ecoregion, label, COUNT(*) as total
                    FROM {schema}.{table}
                    GROUP BY analyst, tile, ecoregion, label;
                """)

            cur.execute("""
                CREATE TABLE IF NOT EXISTS public.interpreters (
                    id           SERIAL PRIMARY KEY,
                    username     VARCHAR(80)  UNIQUE NOT NULL,
                    nome_completo VARCHAR(150),
                    senha_hash   VARCHAR(64)  NOT NULL,
                    bioma_padrao VARCHAR(80),
                    criado_em    TIMESTAMP DEFAULT NOW(),
                    is_admin     BOOLEAN DEFAULT FALSE,
                    is_auditor   BOOLEAN DEFAULT FALSE,
                    ativo        BOOLEAN   DEFAULT TRUE
                );
            """)

            conn.commit()
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            cur.close()
            conn.close()

    def ensure_pantanal_vs_tables(self):
        """Creates ptn_tasks if needed and adds missing columns."""
        conn = self._project_admin_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS public.ptn_tasks (
                    cell_oid      VARCHAR(150) PRIMARY KEY,
                    tile_2        VARCHAR(150),
                    analyst_1     VARCHAR(100),
                    start_date_1  DATE,
                    finished_1    BOOLEAN DEFAULT FALSE,
                    end_date_1    DATE,
                    analyst_2     VARCHAR(100),
                    start_date_2  DATE,
                    finished_2    BOOLEAN DEFAULT FALSE,
                    end_date_2    DATE,
                    new_col       TEXT
                );
            """)
            # older tables may lack some columns
            colunas = {
                'tile_2': 'VARCHAR(150)',
                'analyst_1': 'VARCHAR(100)', 'start_date_1': 'DATE',
                'finished_1': 'BOOLEAN DEFAULT FALSE', 'end_date_1': 'DATE',
                'analyst_2': 'VARCHAR(100)', 'start_date_2': 'DATE',
                'finished_2': 'BOOLEAN DEFAULT FALSE', 'end_date_2': 'DATE',
            }
            for col, col_type in colunas.items():
                cur.execute(f"ALTER TABLE public.ptn_tasks ADD COLUMN IF NOT EXISTS {col} {col_type};")

            cur.execute("CREATE INDEX IF NOT EXISTS idx_ptn_tasks_tile2 ON public.ptn_tasks(tile_2);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_ptn_tasks_analyst1 ON public.ptn_tasks(analyst_1);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_ptn_tasks_finished1 ON public.ptn_tasks(finished_1);")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS vs_2024.output_backup (LIKE vs_2024.output INCLUDING ALL);
            """)

            conn.commit()
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            cur.close()
            conn.close()

    def get_pantanal_vs_tiles(self):
        """Tile names available in ptn_tasks."""
        conn = self._project_admin_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("SELECT DISTINCT tile_2 FROM public.ptn_tasks WHERE tile_2 IS NOT NULL ORDER BY tile_2")
            return [r[0] for r in cur.fetchall()]
        except Exception:
            return []
        finally:
            cur.close()
            conn.close()

    def get_pantanal_vs_tiles_with_status(self):
        """Tiles with aggregated status and dates."""
        conn = self._project_admin_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("""
                SELECT
                    tile_2,
                    COUNT(*) AS total_cells,
                    COUNT(*) FILTER (WHERE analyst_1 IS NOT NULL AND finished_1 = FALSE) AS locked,
                    COUNT(*) FILTER (WHERE finished_1 = TRUE) AS finished,
                    MIN(start_date_1) AS min_start1,
                    MAX(end_date_1) AS max_end1,
                    MIN(start_date_2) AS min_start2,
                    MAX(end_date_2) AS max_end2,
                    MAX(analyst_2) AS any_analyst2,
                    BOOL_OR(finished_2) AS any_finished2,
                    MIN(analyst_1) FILTER (WHERE analyst_1 IS NOT NULL AND finished_1 = FALSE) AS locked_analyst,
                    MIN(analyst_1) FILTER (WHERE finished_1 = TRUE) AS finished_analyst
                FROM public.ptn_tasks
                WHERE tile_2 IS NOT NULL
                GROUP BY tile_2
                ORDER BY tile_2
            """)
            rows = cur.fetchall()
            results = []
            for r in rows:
                tile = r[0]
                locked = r[2] if r[2] else 0
                finished = r[3] if r[3] else 0
                if locked == 0 and finished == 0:
                    status = 'free'
                    analyst = ''
                elif locked > 0:
                    status = 'locked'
                    analyst = r[10] or ''
                else:
                    status = 'finished'
                    analyst = r[11] or ''
                start1 = r[4].strftime('%Y-%m-%d %H:%M') if r[4] else ''
                end1 = r[5].strftime('%Y-%m-%d %H:%M') if r[5] else ''
                start2 = r[6].strftime('%Y-%m-%d %H:%M') if r[6] else ''
                end2 = r[7].strftime('%Y-%m-%d %H:%M') if r[7] else ''
                auditor = r[8] or ''
                finished2 = r[9] if r[9] else False

                results.append({
                    'tile': tile,
                    'status': status,
                    'analyst': analyst,
                    'start_date_1': start1,
                    'end_date_1': end1,
                    'start_date_2': start2,
                    'end_date_2': end2,
                    'analyst_2': auditor,
                    'finished_2': finished2,
                })
            return results
        except Exception as e:
            print(f'Erro em get_pantanal_vs_tiles_with_status: {e}')
            return []
        finally:
            cur.close()
            conn.close()

    def get_grids_for_tile_with_status(self, tile_name):
        """Cells of a tile with interpretation and audit status."""
        conn = self._project_user_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("""
                SELECT cell_oid,
                    analyst_1, start_date_1, finished_1, end_date_1,
                    analyst_2, start_date_2, finished_2, end_date_2
                FROM public.ptn_tasks
                WHERE tile_2 = %s
                ORDER BY cell_oid
            """, (tile_name,))
            rows = cur.fetchall()
        finally:
            cur.close()
            conn.close()
        return [
            {
                'cell_oid': r[0],
                'analyst_1': r[1],
                'start_date_1': r[2],
                'finished_1': r[3],
                'end_date_1': r[4],
                'analyst_2': r[5],
                'start_date_2': r[6],
                'finished_2': r[7],
                'end_date_2': r[8],
            }
            for r in rows
        ]

    def get_cell_analyst(self, cell_oid):
        """Interpreter (analyst_1) of the cell."""
        conn = self._project_user_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("SELECT analyst_1 FROM public.ptn_tasks WHERE cell_oid = %s", (cell_oid,))
            row = cur.fetchone()
        finally:
            cur.close()
            conn.close()
        return row[0] if row else None

    def lock_cell(self, cell_oid, username):
        """Locks a cell for interpretation (analyst_1, start_date_1)."""
        conn = self._project_user_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("""
                UPDATE public.ptn_tasks
                SET analyst_1 = %s,
                    start_date_1 = CURRENT_TIMESTAMP,
                    finished_1 = FALSE,
                    end_date_1 = NULL
                WHERE cell_oid = %s
                AND (analyst_1 IS NULL OR analyst_1 = %s)
                AND finished_1 IS NOT TRUE
                RETURNING cell_oid
            """, (username, cell_oid, username))
            if cur.fetchone() is None:
                conn.rollback()
                return False, "Célula já ocupada ou não disponível."
            conn.commit()
            return True, None
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            cur.close()
            conn.close()

    def unlock_cell(self, cell_oid, username):
        """Finishes interpretation (finished_1, end_date_1)."""
        conn = self._project_user_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("""
                UPDATE public.ptn_tasks
                SET finished_1 = TRUE,
                    end_date_1 = CURRENT_TIMESTAMP
                WHERE cell_oid = %s
                AND analyst_1 = %s
                AND finished_1 IS NOT TRUE
            """, (cell_oid, username))
            conn.commit()
            return True, None
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            cur.close()
            conn.close()

    def lock_cell_for_audit(self, cell_oid, auditor_username):
        """Locks an interpreted cell (finished_1 = TRUE) for audit."""
        conn = self._project_user_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("""
                UPDATE public.ptn_tasks
                SET analyst_2 = %s,
                    start_date_2 = CURRENT_TIMESTAMP,
                    finished_2 = FALSE,
                    end_date_2 = NULL
                WHERE cell_oid = %s
                AND finished_1 = TRUE
                AND (finished_2 IS FALSE OR finished_2 IS NULL)
                AND (analyst_2 IS NULL OR analyst_2 = %s)
                RETURNING cell_oid
            """, (auditor_username, cell_oid, auditor_username))
            if cur.fetchone() is None:
                conn.rollback()
                return False, "Célula não disponível para auditoria."
            conn.commit()
            return True, None
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            cur.close()
            conn.close()

    def finish_audit(self, cell_oid, auditor_username, interpreter_username):
        """
        Finishes the cell audit: copies label to label_audit where empty (implicit
        agreement) and sets finished_2/end_date_2.
        """
        config = self._get_config('Pantanal', 'Vegetação Secundária')
        schema = config['schema']
        table  = config['table']

        conn_admin = self._project_admin_conn('Pantanal', 'Vegetação Secundária')
        cur = conn_admin.cursor()
        try:
            # implicit agreement: label_audit = label
            cur.execute(f"""
                UPDATE {schema}.{table} AS a
                SET label_audit = a.label
                FROM public.ptn_tasks AS g
                WHERE g.cell_oid = %s
                AND ST_Intersects(a.geom, g.geom)
                AND a.analyst = %s
                AND a.audit = %s
                AND a.label_audit IS NULL
            """, (cell_oid, interpreter_username, auditor_username))

            cur.execute("""
                UPDATE public.ptn_tasks
                SET finished_2 = TRUE,
                    end_date_2 = CURRENT_TIMESTAMP
                WHERE cell_oid = %s
                AND analyst_2 = %s
                AND finished_1 = TRUE
                AND finished_2 IS NOT TRUE
            """, (cell_oid, auditor_username))

            conn_admin.commit()
            return True, None
        except Exception as e:
            conn_admin.rollback()
            return False, str(e)
        finally:
            cur.close()
            conn_admin.close()

    def fill_audit_for_cell(self, cell_oid, auditor_username, interpreter_username):
        """
        Sets 'audit' to the auditor on the interpreter's samples in the cell that
        have no auditor yet.
        """
        config = self._get_config('Pantanal', 'Vegetação Secundária')
        schema = config['schema']
        table  = config['table']
        conn = self._project_admin_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute(f"""
                UPDATE {schema}.{table} AS a
                SET audit = %s
                FROM public.ptn_tasks AS g
                WHERE g.cell_oid = %s
                AND ST_Intersects(a.geom, g.geom)
                AND a.analyst = %s
                AND a.audit IS NULL
            """, (auditor_username, cell_oid, interpreter_username))
            conn.commit()
            return True
        except Exception as e:
            conn.rollback()
            return False
        finally:
            cur.close()
            conn.close()

    def admin_reset_cell(self, cell_oid):
        """Admin: fully resets a cell (analysts, dates, flags)."""
        conn = self._project_admin_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("""
                UPDATE public.ptn_tasks
                SET analyst_1 = NULL, start_date_1 = NULL, finished_1 = FALSE, end_date_1 = NULL,
                    analyst_2 = NULL, start_date_2 = NULL, finished_2 = FALSE, end_date_2 = NULL
                WHERE cell_oid = %s
            """, (cell_oid,))
            conn.commit()
            return True
        except Exception as e:
            conn.rollback()
            return False
        finally:
            cur.close()
            conn.close()

    def get_cell_geom(self, cell_oid):
        """Cell geometry as WKT (or None)."""
        conn = self._project_admin_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("SELECT ST_AsText(geom) FROM public.ptn_tasks WHERE cell_oid = %s", (cell_oid,))
            row = cur.fetchone()
            return row[0] if row else None
        except Exception:
            return None
        finally:
            cur.close()
            conn.close()

    def get_cell_bounds_for_tile(self, tile_name):
        """
        Bounding box and outer ring of each cell of a tile (only for the selection
        preview, which draws the ring in the grid projection so cells stay square).
        """
        conn = self._project_user_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("""
                SELECT cell_oid, ST_XMin(geom), ST_YMin(geom), ST_XMax(geom), ST_YMax(geom),
                       ST_AsGeoJSON(ST_ExteriorRing(ST_GeometryN(geom, 1)))
                FROM public.ptn_tasks
                WHERE tile_2 = %s AND geom IS NOT NULL
                ORDER BY cell_oid
            """, (tile_name,))
            rows = cur.fetchall()
            out = []
            for r in rows:
                try:
                    ring = json.loads(r[5])['coordinates'] if r[5] else None
                except (ValueError, KeyError, TypeError):
                    ring = None
                out.append({'cell_oid': r[0], 'xmin': r[1], 'ymin': r[2], 'xmax': r[3],
                            'ymax': r[4], 'ring': ring})
            return out
        except Exception:
            return []
        finally:
            cur.close()
            conn.close()

    def get_tile_boundary(self, tile_name):
        """Tile geometry as WKT (only for the selection preview)."""
        conn = self._project_user_conn('Pantanal', 'Vegetação Secundária')
        cur = conn.cursor()
        try:
            cur.execute("SELECT ST_AsText(geom) FROM public.tiles_ptn WHERE tile = %s", (tile_name,))
            row = cur.fetchone()
            return row[0] if row else None
        except Exception:
            return None
        finally:
            cur.close()
            conn.close()

    def _get_config(self, biome, project_type):
        key = (biome, project_type)
        config = self.SCHEMA_MAP.get(key)
        if not config:
            raise ValueError(f'Bioma/projeto desconhecido: {biome} / {project_type}')
        return config

    def get_biome_config(self, biome: str):
        conn = self._admin_conn()
        cur = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        try:
            cur.execute("SELECT max_scale FROM public.biome_config WHERE bioma = %s", (biome,))
            row = cur.fetchone()
            return {'max_scale': row['max_scale']} if row else {'max_scale': 10000}
        except Exception:
            return {'max_scale': 10000}
        finally:
            cur.close()
            conn.close()

    def set_biome_config(self, biome: str, max_scale: int):
        conn = self._admin_conn()
        cur = conn.cursor()
        try:
            cur.execute("""
                INSERT INTO public.biome_config (bioma, max_scale)
                VALUES (%s, %s)
                ON CONFLICT (bioma) DO UPDATE SET max_scale = EXCLUDED.max_scale;
            """, (biome, max_scale))
            conn.commit()
        except Exception:
            conn.rollback()
        finally:
            cur.close()
            conn.close()

    def authenticate(self, username: str, password: str):
        conn = self._admin_conn()
        cur  = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        try:
            cur.execute(
                "SELECT * FROM public.interpreters WHERE username=%s AND ativo=TRUE",
                (username.strip(),)
            )
            row = cur.fetchone()
            if row is None:
                return False, 'Usuário não encontrado.'
            if row['senha_hash'] != _hash_password(password):
                return False, 'Senha incorreta.'
            return True, dict(row)
        except Exception as e:
            return False, str(e)
        finally:
            cur.close()
            conn.close()

    def register_user(self, username, nome_completo, password, bioma_padrao):
        if len(username.strip()) < 3:
            return False, 'Nome de usuário deve ter ao menos 3 caracteres.'
        if len(password) < 6:
            return False, 'Senha deve ter ao menos 6 caracteres.'
        if bioma_padrao not in BIOMAS:
            return False, f'Bioma inválido: {bioma_padrao}'
        conn = self._admin_conn()
        cur = conn.cursor()
        try:
            cur.execute(
                """INSERT INTO public.interpreters
                   (username, nome_completo, senha_hash, bioma_padrao, is_auditor)
                   VALUES (%s, %s, %s, %s, FALSE)""",
                (username.strip(), nome_completo.strip(),
                 _hash_password(password), bioma_padrao)
            )
            cur.execute(
                """INSERT INTO public.user_biomes (username, biome)
                   VALUES (%s, %s) ON CONFLICT DO NOTHING""",
                (username.strip(), bioma_padrao)
            )
            conn.commit()
            return True, ''
        except psycopg2.errors.UniqueViolation:
            conn.rollback()
            return False, f'Usuário "{username}" já existe.'
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            cur.close()
            conn.close()

    def set_user_admin(self, username: str, is_admin: bool):
        conn = self._admin_conn()
        cur = conn.cursor()
        try:
            cur.execute("UPDATE public.interpreters SET is_admin = %s WHERE username = %s",
                        (is_admin, username))
            conn.commit()
        except Exception:
            conn.rollback()
        finally:
            cur.close()
            conn.close()

    def set_user_auditor(self, username: str, is_auditor: bool):
        conn = self._admin_conn()
        cur = conn.cursor()
        try:
            cur.execute("UPDATE public.interpreters SET is_auditor = %s WHERE username = %s",
                        (is_auditor, username))
            conn.commit()
        except Exception:
            conn.rollback()
        finally:
            cur.close()
            conn.close()

    def ensure_user_biome(self, username, biome):
        conn = self._admin_conn()
        cur = conn.cursor()
        try:
            cur.execute(
                """INSERT INTO public.user_biomes (username, biome)
                   VALUES (%s, %s) ON CONFLICT DO NOTHING""",
                (username, biome)
            )
            conn.commit()
        except Exception:
            conn.rollback()
        finally:
            cur.close()
            conn.close()

    def delete_user(self, username: str):
        conn = self._admin_conn()
        cur = conn.cursor()
        try:
            cur.execute("DELETE FROM public.user_biomes WHERE username = %s", (username,))
            cur.execute("DELETE FROM public.interpreters WHERE username = %s", (username,))
            conn.commit()
            return True, ''
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            cur.close()
            conn.close()

    def get_active_users(self):
        conn = self._admin_conn()
        cur = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        try:
            cur.execute("""
                SELECT username, nome_completo, bioma_padrao, is_admin, is_auditor
                FROM public.interpreters
                WHERE ativo = TRUE
                ORDER BY username
            """)
            rows = cur.fetchall()
            return [dict(row) for row in rows]
        except Exception as e:
            print(f'Erro ao buscar usuários: {e}')
            return []
        finally:
            cur.close()
            conn.close()

    def get_contagem(self, biome, project_type, username=None, tile=None, ecoregion=None, all_interpreters=False):
        config = self._get_config(biome, project_type)
        schema, table = config['schema'], config['table']
        conn = self._project_admin_conn(biome, project_type)
        cur  = conn.cursor()
        try:
            conditions = ['biome = %s']
            params = [sanitize_text(biome)]
            if not all_interpreters and username:
                conditions.append('analyst = %s')
                params.append(username)
            if tile:
                conditions.append('tile = %s')
                params.append(tile)
            if ecoregion:
                conditions.append('ecoregion = %s')
                params.append(ecoregion)
            where = ' AND '.join(conditions)
            cur.execute(f"""
                SELECT label, COUNT(*)::int as total
                FROM {schema}.{table}
                WHERE {where}
                GROUP BY label
                ORDER BY total DESC
            """, params)
            return cur.fetchall()
        except Exception:
            return []
        finally:
            cur.close()
            conn.close()

    def get_tiles_ecorregioes(self, biome, project_type, username):
        config = self._get_config(biome, project_type)
        schema, table = config['schema'], config['table']
        conn = self._project_admin_conn(biome, project_type)
        cur  = conn.cursor()
        try:
            cur.execute(f"""
                SELECT DISTINCT tile FROM {schema}.{table}
                WHERE analyst = %s AND biome = %s AND tile IS NOT NULL
                ORDER BY tile
            """, (username, sanitize_text(biome)))
            tiles = [r[0] for r in cur.fetchall()]

            cur.execute(f"""
                SELECT DISTINCT ecoregion FROM {schema}.{table}
                WHERE analyst = %s AND biome = %s AND ecoregion IS NOT NULL
                ORDER BY ecoregion
            """, (username, sanitize_text(biome)))
            ecos = [r[0] for r in cur.fetchall()]
            return tiles, ecos
        except Exception:
            return [], []
        finally:
            cur.close()
            conn.close()

    def get_ecoregion_display_map(self, biome, project_type):
        config = self._get_config(biome, project_type)
        sub = config.get('subregioes')
        if not sub:
            return {}
        schema, table = sub
        mapping = {}
        conn = self._project_admin_conn(biome, project_type)
        cur = conn.cursor()
        try:
            cur.execute(f"SELECT DISTINCT eco FROM {schema}.{table}")
            for row in cur.fetchall():
                original = row[0]
                sanitized = sanitize_text(original)
                mapping[sanitized] = original
        except Exception:
            pass
        finally:
            cur.close()
            conn.close()
        return mapping

    def get_custom_classes(self, biome, project_type, username):
        config = self._get_config(biome, project_type)
        classes_schema = config['schema']
        conn = self._project_admin_conn(biome, project_type)
        cur = conn.cursor()
        try:
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS {classes_schema}.classes_custom (
                    id         SERIAL PRIMARY KEY,
                    analyst    VARCHAR(100),
                    code       VARCHAR(150) NOT NULL,
                    label      VARCHAR(150) NOT NULL,
                    color      VARCHAR(10)  DEFAULT '#888888',
                    ordem      INTEGER      DEFAULT 99,
                    ativo      BOOLEAN      DEFAULT TRUE,
                    criado_em  TIMESTAMP    DEFAULT NOW()
                );
            """)
            conn.commit()
            # project-wide list (edited by admins/auditors) wins over a personal one
            owners = [project_classes_owner(biome, project_type)]
            if (biome, project_type) in LEGACY_CLASSES_OWNER:
                owners.append(LEGACY_CLASSES_OWNER[(biome, project_type)])
            for owner in owners + [username]:
                cur.execute(f"""
                    SELECT code, label, color
                    FROM {classes_schema}.classes_custom
                    WHERE analyst=%s AND ativo=TRUE
                    ORDER BY ordem, id
                """, (owner,))
                rows = cur.fetchall()
                if rows:
                    return [(r[0], r[1], r[2]) for r in rows]
            return list(CLASSES_POR_BIOMA.get((biome, project_type), []))
        except Exception:
            return list(CLASSES_POR_BIOMA.get((biome, project_type), []))
        finally:
            cur.close()
            conn.close()

    def save_project_classes(self, biome, project_type, classes):
        """Project-wide class list (admins/auditors). Returns (ok, message)."""
        self.get_custom_classes(biome, project_type, PROJECT_CLASSES_OWNER)  # creates the table
        return self.save_custom_classes(biome, project_type, project_classes_owner(biome, project_type), classes,
                                        replaces=LEGACY_CLASSES_OWNER.get((biome, project_type)))

    def save_custom_classes(self, biome, project_type, username, classes, replaces=None):
        """Replaces the list of `username` (and the old list `replaces`, if any), in one transaction."""
        config = self._get_config(biome, project_type)
        schema = config['schema']
        conn = self._project_admin_conn(biome, project_type)
        cur = conn.cursor()
        try:
            cur.execute(f"DELETE FROM {schema}.classes_custom WHERE analyst = ANY(%s)",
                        ([username] + ([replaces] if replaces else []),))
            for ordem, (code, label, color) in enumerate(classes):
                cur.execute(f"""
                    INSERT INTO {schema}.classes_custom
                    (analyst, code, label, color, ordem)
                    VALUES (%s, %s, %s, %s, %s)
                """, (username, code, label, color, ordem))
            conn.commit()
            return True, ''
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            cur.close()
            conn.close()

    def get_postgis_layer(self, biome, project_type, username, filter_by_user=True):
        config = self._get_config(biome, project_type)
        schema, table = config['schema'], config['table']
        params = self._get_project_conn_params(biome, project_type)
        uri = QgsDataSourceUri()
        uri.setConnection(params['host'], str(params['port']),
                          params['dbname'], params['user_user'], params['user_pass'])

        biome_sql = sanitize_text(biome)
        if filter_by_user:
            user_sql = str(username).replace("'", "''")
            filter_sql = f"analyst = '{user_sql}' AND biome = '{biome_sql}'"
        else:
            filter_sql = f"biome = '{biome_sql}'"

        uri.setDataSource(schema, table, 'geom', filter_sql, 'fid')
        uri.setParam('srid', '4674')
        layer_name = f'Amostras {project_type} {biome} [{username}]'
        layer = QgsVectorLayer(uri.uri(False), layer_name, 'postgres')
        if not layer.isValid():
            return None, 'Não foi possível conectar à tabela.'
        return layer, ''

    def insert_feature(self, biome, project_type, username, geom_wkt, crs_srid, code,
                   area_m2, px_size, window_px, prodes_str, ecoregion_raw=None,
                   audit=None, label_audit=None, date_val=None):
        config = self._get_config(biome, project_type)
        schema, table = config['schema'], config['table']
        conn = self._project_admin_conn(biome, project_type)
        cur  = conn.cursor()
        try:
            date_col   = ', date'    if date_val is not None else ''
            date_ph    = ', %s'      if date_val is not None else ''
            date_param = [date_val]  if date_val is not None else []

            cur.execute(f"""
                INSERT INTO {schema}.{table}
                    (label, analyst, biome, prodes,
                    area_m2, px_size, window_px, geom,
                    audit, label_audit{date_col})
                VALUES (%s, %s, %s, %s,
                        %s, %s, %s,
                        ST_Transform(ST_GeomFromText(%s, %s), 4674),
                        %s, %s{date_ph})
                RETURNING fid
            """, (
                code, username, sanitize_text(biome), prodes_str,
                area_m2, px_size, window_px,
                geom_wkt, crs_srid,
                audit, label_audit,
                *date_param
            ))
            fid = cur.fetchone()[0]

            conn.commit()
            return fid, ''
        except Exception as e:
            conn.rollback()
            return None, str(e)
        finally:
            cur.close()
            conn.close()

    def delete_feature(self, biome, project_type, fid, username, is_admin=False):
        config = self._get_config(biome, project_type)
        schema, table = config['schema'], config['table']
        conn = self._project_admin_conn(biome, project_type)
        cur  = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        try:
            cur.execute(f"""
                SELECT analyst, date FROM {schema}.{table}
                WHERE fid = %s
            """, (fid,))
            row = cur.fetchone()
            if row is None:
                return False, 'Amostra não encontrada.'

            if biome == 'Pantanal' and project_type == 'Vegetação Secundária':
                cur.execute("""
                    SELECT g.finished_1
                    FROM public.ptn_tasks g, vs_2024.output o
                    WHERE o.fid = %s AND ST_Intersects(o.geom, g.geom)
                    LIMIT 1
                """, (fid,))
                finished_row = cur.fetchone()
                if finished_row and finished_row['finished_1']:
                    if not is_admin:
                        return False, 'O polígono pertence a um trabalho finalizado e não pode ser removido.'
            else:
                owner = row['analyst']
                ts    = row['date']
                if is_admin:
                    pass
                elif owner != username:
                    return False, 'Você só pode apagar suas próprias amostras.'
                elif ts is None or datetime.now().date() - ts > timedelta(days=1):
                    return False, 'A amostra foi criada há mais de 24 horas e não pode ser apagada.'

            cur.execute(f"DELETE FROM {schema}.{table} WHERE fid=%s", (fid,))
            conn.commit()
            return True, ''
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            cur.close()
            conn.close()
