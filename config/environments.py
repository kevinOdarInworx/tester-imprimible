"""Topologia de ambientes GDS / RAWDB.

Copia de la de generar-imprimibles/versiones-vistas-imprimibles, con
LOCAL_PORT propios para poder correr las tres apps al mismo tiempo.
"""

# key -> definicion de ambiente
ENVIRONMENTS = {
    "DEV": {
        "label": "GDS DEV (RAWDB)",
        "local_port": 15221,
        "remote_ip": "10.70.47.66",
        "service_name": "rawdb.sngdstools.vcngdsshared.oraclevcn.com",
    },
    "UAT": {
        "label": "GDS UAT (RAWDB)",
        "local_port": 15222,
        "remote_ip": "10.70.47.101",
        "service_name": "rawdb.sngdstools.vcngdsshared.oraclevcn.com",
    },
    "SIT": {
        "label": "GDS SIT / PREPROD (RAWDB)",
        "local_port": 15223,
        "remote_ip": "10.70.36.34",
        "service_name": "RAWDB.sninsordbsit.gdsinsornonprd.oraclevcn.com",
    },
    "STST": {
        "label": "GDS STST (RAWDB)",
        "local_port": 15224,
        "remote_ip": "10.70.36.6",
        "service_name": "RAWDB.sninsordbstst.gdsinsornonprd.oraclevcn.com",
    },
    "PROD": {
        "label": "GDS PROD (RAWDB)",
        "local_port": 15225,
        "remote_ip": "10.70.40.9",
        "service_name": "rawdb.sndbprod.vcngdsinsorprod.oraclevcn.com",
    },
}


# INSORDB: la base de la IP050 (esquema INSOR_DM_IP050) y de las sabanas,
# distinta de RAWDB aunque en UAT y STST este en el mismo host. Solo la usa la
# pagina /insordb (insordb.py); va en un diccionario aparte para que no
# aparezca en el selector de ambiente ni en "Comparar vistas". Puertos 1524x:
# los 1523x los usa el skill sql-gds, con otros destinos, y un puerto que ya
# escucha se reusa sin mirar a donde va.
INSORDB_ENVIRONMENTS = {
    "UAT_INSORDB": {
        "label": "UAT (INSORDB)",
        "local_port": 15241,
        "remote_ip": "10.70.47.101",
        "service_name": "INSORDB.sngdstools.vcngdsshared.oraclevcn.com",
    },
    "STST_INSORDB": {
        "label": "STST (INSORDB)",
        "local_port": 15242,
        "remote_ip": "10.70.36.6",
        "service_name": "INSORDB.sninsordbstst.gdsinsornonprd.oraclevcn.com",
    },
}


def get_environment(key: str) -> dict:
    key = (key or "").upper()
    defs = ENVIRONMENTS.get(key) or INSORDB_ENVIRONMENTS.get(key)
    if defs is None:
        raise KeyError(f"Ambiente desconocido: {key}")
    env = dict(defs)
    env["key"] = key
    return env
