"""PostgreSQL helpers."""
import struct
from contextlib import contextmanager
from datetime import datetime, timezone

import numpy as np
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

import config

_pool = None
_PG_EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)


def pool():
    global _pool
    if _pool is None:
        _pool = ConnectionPool(config.PG_DSN, min_size=1, max_size=8,
                               kwargs={"row_factory": dict_row}, open=True)
    return _pool


@contextmanager
def conn():
    with pool().connection() as c:
        yield c


def q(sql, params=None):
    with conn() as c:
        return c.execute(sql, params).fetchall()


def q1(sql, params=None):
    with conn() as c:
        return c.execute(sql, params).fetchone()


def ex(sql, params=None):
    with conn() as c:
        c.execute(sql, params)


def ro_connect():
    return psycopg.connect(config.PG_RO_DSN, row_factory=dict_row)


def pg_micros(dt):
    """timestamptz -> microseconds since 2000-01-01 UTC (PostgreSQL binary format)."""
    return int(round((dt - _PG_EPOCH).total_seconds() * 1e6))


_PG_TYPES = {"timestamptz": (">i8", 8), "int4": (">i4", 4), "int2": (">i2", 2),
             "float8": (">f8", 8), "float4": (">f4", 4)}


def copy_binary(cur, table, columns, arrays):
    """Fast COPY of equal-length numpy arrays (no NULLs).
    columns: list of (name, pgtype); arrays: matching list of numpy arrays.
    The rows are laid out in PostgreSQL's binary COPY format with one numpy
    structured array, so millions of rows take seconds, not minutes."""
    n = len(arrays[0])
    fields = [("nf", ">i2")]
    for i, (_, typ) in enumerate(columns):
        fields += [(f"l{i}", ">i4"), (f"v{i}", _PG_TYPES[typ][0])]
    rec = np.empty(n, dtype=np.dtype(fields))      # packed, no padding
    rec["nf"] = len(columns)
    for i, ((_, typ), arr) in enumerate(zip(columns, arrays)):
        rec[f"l{i}"] = _PG_TYPES[typ][1]
        rec[f"v{i}"] = arr
    names = ", ".join(f'"{c}"' for c, _ in columns)
    with cur.copy(f"COPY {table} ({names}) FROM STDIN (FORMAT BINARY)") as cp:
        cp.write(b"PGCOPY\n\xff\r\n\x00" + struct.pack(">ii", 0, 0))
        step = 500_000
        for s in range(0, n, step):
            cp.write(rec[s:s + step].tobytes())
        cp.write(struct.pack(">h", -1))
