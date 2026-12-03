"""Pagina "IP050 y sabanas" (/insordb): herramientas sobre INSORDB, la base
de la IP050 y de las sabanas (no RAWDB, la de los imprimibles).

Primera herramienta: pasar a SUCCESS las corridas de la IP050 de Autos que
quedaron trabadas. QA lo pide cada tanto y se hacia a mano en SQL Developer:

    UPDATE INSOR_DM_IP050.CUST_POL_SIGS_IP050_RUN_CTRL
       SET STATUS = 'SUCCESS'
     WHERE STATUS NOT IN ('SUCCESS','ERROR');
    COMMIT;

Mientras la ultima corrida con datos siga en READY/QUEUED, el freno de la
IP050 no deja avanzar a las siguientes (se apilan en QUEUED).

La pantalla primero muestra las filas que tocaria (`pendientes`) y el usuario
confirma. `pasar_a_success` solo toca las corridas que el usuario vio: bloquea
las pendientes de ese momento y, si no son las mismas (entra una corrida cada
5 min, o una ya termino sola), no toca nada (`Conflicto`). Solo cambia
STATUS, igual que el update a mano (UPDATED_ON/BY quedan como estaban).
Cada intento queda en backups/ip050_run_ctrl.jsonl.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import threading

import oracledb

from config.environments import get_environment
from db import get_connection

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(BASE_DIR, "backups", "ip050_run_ctrl.jsonl")

TABLA = "INSOR_DM_IP050.CUST_POL_SIGS_IP050_RUN_CTRL"
_FILTRO = "STATUS NOT IN ('SUCCESS', 'ERROR')"
# ATTRD1 = fecha desde la que mira el delta; ATTRC1 = cuantas polizas trajo.
_COLUMNAS = ["CTRL_RUN_ID", "STATUS", "START_TIME", "END_TIME", "ATTRD1", "ATTRC1",
             "UPDATED_ON", "UPDATED_BY"]

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class Conflicto(Exception):
    """Las corridas pendientes ya no son las que vio el usuario."""


def _lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _fmt(v):
    if isinstance(v, dt.datetime):
        return v.strftime("%d/%m/%Y") if v.time() == dt.time(0) else v.strftime("%d/%m/%Y %H:%M:%S")
    return v


def _filas(cur) -> list[dict]:
    cols = [d[0] for d in cur.description]
    return [{c: _fmt(v) for c, v in zip(cols, row)} for row in cur.fetchall()]


def _ids_binds(ids: list[int]) -> tuple[str, dict]:
    binds = {f"i{n}": v for n, v in enumerate(ids)}
    return ", ".join(":" + k for k in binds), binds


def sql_update(ids: list[int]) -> str:
    """El update que se ejecuta, para mostrarlo antes de confirmar."""
    return (
        f"UPDATE {TABLA}\n"
        "   SET STATUS = 'SUCCESS'\n"
        f" WHERE {_FILTRO}\n"
        f"   AND CTRL_RUN_ID IN ({', '.join(str(i) for i in ids)});\n"
        "COMMIT;"
    )


def pendientes(env_key: str) -> dict:
    """Corridas que el update tocaria + la ultima terminada, como referencia."""
    with get_connection(env_key) as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT {', '.join(_COLUMNAS)} FROM {TABLA} WHERE {_FILTRO} ORDER BY CTRL_RUN_ID")
        filas = _filas(cur)
        cur.execute(
            f"SELECT * FROM (SELECT {', '.join(_COLUMNAS)} FROM {TABLA} "
            "WHERE STATUS IN ('SUCCESS', 'ERROR') ORDER BY CTRL_RUN_ID DESC) WHERE ROWNUM = 1"
        )
        ultima = _filas(cur)
    ids = [f["CTRL_RUN_ID"] for f in filas]
    return {
        "filas": filas,
        "ultima": ultima[0] if ultima else None,
        "sql": sql_update(ids) if ids else None,
        "sin_id": any(i is None for i in ids),
    }


def _log(entry: dict) -> None:
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    entry = {"fecha": dt.datetime.now().isoformat(timespec="seconds"), **entry}
    with open(LOG_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def pasar_a_success(env_key: str, ids_vistos) -> dict:
    env_key = get_environment(env_key)["key"]
    try:
        vistos = sorted({int(i) for i in ids_vistos or []})
    except (TypeError, ValueError):
        raise ValueError("Lista de corridas invalida.")
    if not vistos:
        raise ValueError("No hay corridas para actualizar.")

    with _lock(env_key), get_connection(env_key) as conn:
        cur = conn.cursor()
        try:
            # Bloquea las pendientes de ahora para que nada cambie entre la
            # comparacion y el update; NOWAIT: si la IP050 las esta tocando,
            # mejor fallar que quedarse esperando.
            cur.execute(f"SELECT CTRL_RUN_ID, STATUS FROM {TABLA} WHERE {_FILTRO} FOR UPDATE NOWAIT")
            antes = {r[0]: r[1] for r in cur.fetchall()}
            if None in antes:
                raise ValueError("Hay corridas pendientes sin CTRL_RUN_ID: esas hay que verlas a mano.")
            if sorted(antes) != vistos:
                nuevas = sorted(set(antes) - set(vistos))
                ya_no = sorted(set(vistos) - set(antes))
                partes = []
                if nuevas:
                    partes.append("entraron " + ", ".join(map(str, nuevas)))
                if ya_no:
                    partes.append("ya no están pendientes " + ", ".join(map(str, ya_no)))
                raise Conflicto(
                    "La lista cambió desde que la miraste (" + "; ".join(partes) + "). "
                    "No se tocó nada: revisá la lista nueva."
                )
            marcas, binds = _ids_binds(vistos)
            cur.execute(
                f"UPDATE {TABLA} SET STATUS = 'SUCCESS' WHERE {_FILTRO} AND CTRL_RUN_ID IN ({marcas})",
                binds,
            )
            if cur.rowcount != len(vistos):  # no deberia pasar: las filas estan bloqueadas
                raise RuntimeError(
                    f"Se iban a actualizar {len(vistos)} filas y el update tocó {cur.rowcount}. "
                    "Se deshizo (rollback), no se cambió nada."
                )
            conn.commit()
        except BaseException as exc:
            try:
                conn.rollback()
            except oracledb.Error:
                pass
            _log({"env": env_key, "ids": vistos, "resultado": type(exc).__name__, "detalle": str(exc)})
            if isinstance(exc, oracledb.DatabaseError) and "ORA-00054" in str(exc):
                raise Conflicto(
                    "Alguna de esas corridas la está usando otro proceso en este momento "
                    "(probablemente la IP050 misma). No se tocó nada: probá de nuevo en un rato."
                ) from exc
            raise

        _log({"env": env_key, "ids": vistos, "antes": {str(k): v for k, v in antes.items()},
              "resultado": "ok", "filas": len(vistos)})
        cur.execute(
            f"SELECT {', '.join(_COLUMNAS)} FROM {TABLA} WHERE CTRL_RUN_ID IN ({marcas}) ORDER BY CTRL_RUN_ID",
            binds,
        )
        despues = _filas(cur)
    for f in despues:
        f["STATUS_ANTES"] = antes.get(f["CTRL_RUN_ID"])
    return {"actualizadas": len(vistos), "filas": despues}
