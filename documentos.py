"""Documentos (imprimibles) disponibles por poliza, para la pestaña
"Descargar documentos".

Port de generar-imprimibles/imprimibles.py (compute_imprimibles /
compute_for_engagement; reglas en generar-imprimibles/docs/imprimibles.md),
con estos cambios:
- Endosos desde annex_details_view (list_annexes), con tipificacion, igual
  que la tarjeta "Endosos" de "Buscar polizas".
- SIN_04 se ofrece descargable: su jrxml solo pide claim_id. El resto de los
  SIN_0X pide string_param2/3 que no estan mapeados y sigue sin descarga.
- Cada recibo dice si tiene todas las cuotas pagadas: la version neteada de
  Rec_Pag (CALCULUS_V5_VIEW descarta paid_status 'Y') lo devuelve en blanco.
- 4005 INFONAVIT (daños) se arma como autos, con maestra y dependientes en
  policy_eng_policies: la maestra lleva Car_Mul y cada vivienda (dependiente)
  su Cert_Ind, con los mismos parametros que Car_Ind, que no se ofrece.
"""
from __future__ import annotations

import json
from decimal import Decimal

from db import get_connection
from resolver import list_annexes, lookup_policy, resolve_engagement, resolve_quote

# report -> (label, grupo). Grupos en el orden en que se muestran.
GRUPOS = ["Carátula", "Cotización", "Endosos", "Recibos", "Siniestros"]
REPORTS = {
    "Car_Ind": ("Carátula de póliza", "Carátula"),
    "Car_Mul": ("Carátula Multinciso (Daños)", "Carátula"),
    "Car_Mul_Autos": ("Carátula Multinciso Autos", "Carátula"),
    "Car_Mul_Autos_Maestra": ("Carátula Multinciso Autos (Póliza maestra)", "Carátula"),
    "Cert_Ind": ("Certificado individual (INFONAVIT)", "Carátula"),
    "Cot_Ind": ("Cotización", "Cotización"),
    "Cot_Mul": ("Cotización Multinciso (Daños)", "Cotización"),
    "Cot_Mul_Autos": ("Cotización Multinciso Autos", "Cotización"),
    "End_Ind": ("Carátula de endoso", "Endosos"),
    "Rec_Pag": ("Recibo de Pago / Nota de crédito", "Recibos"),
    "SIN_04": ("Siniestro (SIN_04)", "Siniestros"),
}


def _native(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _rows(cur, sql, binds):
    cur.execute(sql, binds)
    cols = [d[0].lower() for d in cur.description]
    return [{c: _native(v) for c, v in zip(cols, r)} for r in cur.fetchall()]


def _scalar(cur, sql, binds):
    cur.execute(sql, binds)
    row = cur.fetchone()
    return _native(row[0]) if row else None


def _product(insr_type) -> str:
    return "autos" if str(insr_type or "").startswith("1") else "daños"


def _es_infonavit(insr_type) -> bool:
    """4005 INFONAVIT: producto de daños con maestra contenedora y viviendas
    dependientes, como una flotilla de autos (ver _usa_maestra en
    resolver.py). Un engagement puede mezclar maestras 1020/1025/4005 (DEV
    880000000022825)."""
    return str(insr_type or "") == "4005"


def _count_incisos_danios(cur, policy_id) -> int:
    """En daños cada inciso es un objeto asegurado (insured_object) de la
    emision. Es la misma regla con la que INSIS elige Car_Mul/Cot_Mul (mas
    de 1) o Car_Ind/Cot_Ind: coincide en todas las polizas de PROD con el
    documento guardado (7408 caratulas y 15267 cotizaciones, 12/10). No se
    cuentan los endosos: un endoso que agrega objetos no cambia lo que INSIS
    eligio al emitir (~380 polizas). Antes se usaba INSOR_GDS.INCISOS_VIEW,
    que devuelve 0 en Obra Civil (0300209967/0141027/00 en STST: 8 objetos)."""
    n = _scalar(
        cur,
        "SELECT COUNT(DISTINCT object_id) FROM insis_gen_v10.insured_object "
        "WHERE policy_id = :p AND annex_id = 0",
        {"p": policy_id},
    )
    return int(n or 0)


def _engagement_of(cur, policy_id):
    rows = _rows(
        cur,
        "SELECT engagement_id, eng_pol_type, master_policy_id "
        "FROM insis_gen_v10.policy_eng_policies WHERE policy_id = :p "
        "ORDER BY engagement_id DESC FETCH FIRST 1 ROWS ONLY",
        {"p": policy_id},
    )
    return rows[0] if rows else None


def _masters(cur, engagement_id):
    """Polizas MASTER en estado 0 del engagement, con su nro de incisos."""
    return _rows(
        cur,
        "SELECT pep.policy_id, po.policy_no, po.policy_lot, po.insr_type, "
        "  (SELECT COUNT(*) FROM insis_gen_v10.policy_eng_policies d "
        "     WHERE d.engagement_id = pep.engagement_id "
        "       AND d.master_policy_id = pep.policy_id) AS incisos "
        "FROM insis_gen_v10.policy_eng_policies pep "
        "JOIN insis_gen_v10.policy po ON po.policy_id = pep.policy_id "
        "WHERE pep.engagement_id = :e AND pep.eng_pol_type = 'MASTER' "
        "  AND po.policy_state = 0 "
        "ORDER BY pep.policy_id",
        {"e": engagement_id},
    )


def _dependientes(cur, master_policy_id):
    """Viviendas (DEPENDENT) emitidas de una maestra INFONAVIT, en orden de
    inciso (policy.attr5; las que no lo tienen van al final, por policy_id).
    Estado >= 0, como `emitida` en compute_documents: incluye las cerradas
    (30), que igual tuvieron su certificado."""
    deps = _rows(
        cur,
        "SELECT DISTINCT po.policy_id, po.policy_no, po.policy_state, po.attr5 AS inciso "
        "FROM insis_gen_v10.policy_eng_policies pep "
        "JOIN insis_gen_v10.policy po ON po.policy_id = pep.policy_id "
        "WHERE pep.master_policy_id = :m AND pep.eng_pol_type = 'DEPENDENT' "
        "  AND po.policy_state >= 0",
        {"m": master_policy_id},
    )

    def orden(d):
        n = str(d["inciso"] or "")
        return (0, int(n), d["policy_id"]) if n.isdigit() else (1, 0, d["policy_id"])

    return sorted(deps, key=orden)


def _poliza(cur, policy_id):
    rows = _rows(
        cur,
        "SELECT policy_id, policy_no, policy_state FROM insis_gen_v10.policy WHERE policy_id = :p",
        {"p": policy_id},
    )
    return rows[0] if rows else None


def _quote_id(cur, policy_id):
    return _scalar(
        cur,
        "SELECT quote_id FROM insis_gen_v10.policy_eng_policies "
        "WHERE policy_id = :p AND quote_id IS NOT NULL "
        "ORDER BY quote_id DESC FETCH FIRST 1 ROWS ONLY",
        {"p": policy_id},
    )


def _receipts(cur, policy_id, policy_no):
    """Recibos/notas de credito del agreement (= policy_no), con el annex del
    endoso al que corresponden (0/NULL = emision) y si la version neteada de
    Rec_Pag lo devuelve en blanco.

    `en_blanco` replica el filtro de CALCULUS_V5_VIEW: una transaccion entra
    si no esta pagada (paid_status N/P) o si es negativa con saldo 0 y razon
    de endoso distinta de 11 (cambio de forma de pago). Un doc sin ninguna
    transaccion que entre sale en blanco. Antes se miraba solo paid_status =
    'Y' y una nota de credito pagada (PREMIUM-244217 en PROD, -116) se
    avisaba en blanco aunque se genera bien.

    `reemplazo` = 1 si el endoso es de cambio de forma de pago o de agente
    (ver _notas_de_reemplazo)."""
    if not policy_no:
        return []
    return _rows(
        cur,
        "SELECT doc_number, annex, doc_id, amount, created_on, MIN(oculta) AS en_blanco, "
        "  (SELECT MAX(1) FROM insis_gen_v10.gen_annex_reason ar "
        "   WHERE ar.policy_id = :pid AND TO_CHAR(ar.annex_id) = annex "
        "     AND ar.annex_reason IN ('11', 'CHNGAGENT')) AS reemplazo FROM ("
        "  SELECT blc_doc.doc_number, blc_tr.annex, blc_doc.doc_id, blc_doc.amount, blc_doc.created_on, "
        "    CASE WHEN blc_tr.paid_status IN ('N', 'P') THEN 0 "
        "         WHEN blc_tr.open_balance = 0 AND blc_tr.amount < 0 AND EXISTS ("
        "           SELECT 1 FROM insis_gen_v10.gen_annex_reason ar "
        "           WHERE ar.policy_id = :pid AND TO_CHAR(ar.annex_id) = blc_tr.annex "
        "             AND ar.annex_reason != '11') THEN 0 "
        "         ELSE 1 END AS oculta "
        "  FROM insis_gen_blc_v10.blc_items blc_it "
        "  JOIN insis_gen_blc_v10.blc_transactions blc_tr ON blc_tr.item_id = blc_it.item_id "
        "  JOIN insis_gen_blc_v10.blc_documents blc_doc ON blc_tr.doc_id = blc_doc.doc_id "
        "  JOIN insis_gen_blc_v10.blc_installments blc_ins ON blc_ins.transaction_id = blc_tr.transaction_id "
        "  WHERE blc_it.agreement = :ag AND blc_it.item_type = 'POLICY' "
        "    AND blc_doc.doc_number IS NOT NULL"
        ") GROUP BY doc_number, annex, doc_id, amount, created_on "
        "ORDER BY doc_number",
        {"ag": policy_no, "pid": policy_id},
    )


def _notas_de_reemplazo(recibos) -> dict:
    """doc_number del recibo nuevo -> doc_number de la nota de credito que
    INSIS genero justo antes, en el mismo endoso.

    En un cambio de forma de pago (razon 11) o de agente (CHNGAGENT) INSIS
    genera en el mismo segundo dos documentos: una nota de credito que anula
    los recibos anteriores (p.ej. las 2 cuotas semestrales) y el recibo
    nuevo (las 4 trimestrales). Solo corresponde el nuevo. En PROD (07/10):
    1573 endosos 11 y 766 de agente; en otras razones casi no pasa. No se
    toma "el doc_number mas alto" porque un endoso puede tener documentos
    posteriores (dias despues) o revertirse (recibo y despues la nota)."""
    orden = sorted(recibos, key=lambda r: (r["created_on"], r["doc_id"]))
    pares = {}
    for nota, nuevo in zip(orden, orden[1:]):
        if (nota["reemplazo"] and (nota["amount"] or 0) < 0 < (nuevo["amount"] or 0)
                and (nuevo["created_on"] - nota["created_on"]).total_seconds() <= 60):
            pares[nuevo["doc_number"]] = nota["doc_number"]
    return pares


def _claims(cur, policy_id):
    return _rows(
        cur,
        "SELECT claim_id, claim_regid, claim_type FROM insis_gen_v10.claim "
        "WHERE policy_id = :p ORDER BY claim_id",
        {"p": policy_id},
    )


# --- Log de INSIS: con que parametros genero INSIS cada imprimible ---
#
# INSIS guarda cada documento en doc_documents y cada llamada a OIC en
# cust_doc_printout_ctrl (payload_json). Si la llamada no trae "reportParams"
# (o trae otros valores), Jasper genera sin filtro y el PDF que queda en
# Laserfiche sale en blanco aunque result_state diga OK y la pantalla diga
# "Documento listo en Laserfiche". "storageParams" solo dice donde se guarda.

# doc_id (truncado) -> reporte OIC. Los demas doc_id coinciden con el reporte.
_DOC_ID_REPORT = {
    "Car_Mul_Au": "Car_Mul_Autos",
    "Car_Ma_MA": "Car_Mul_Autos_Maestra",
    "Cot_Mul_Au": "Cot_Mul_Autos",
    "Rec_Pag_Ag": "Rec_Pag",
    "Rec_Pag_Ct": "Rec_Pag",
}


def _insis_calls(cur, policy_ids) -> list[dict]:
    policy_ids = sorted({p for p in policy_ids if p is not None})
    calls = []
    # De a 500: una maestra INFONAVIT lista el Cert_Ind de cada vivienda y
    # Oracle no acepta mas de 1000 elementos en un IN.
    for i in range(0, len(policy_ids), 500):
        binds = {f"p{j}": p for j, p in enumerate(policy_ids[i:i + 500])}
        calls += _rows(
            cur,
            "SELECT doc.policy_id, doc.annex_id, doc.doc_id, doc.doc_state, ctrl.process_type, "
            "  ctrl.result_state, DBMS_LOB.SUBSTR(ctrl.result_details, 300, 1) AS result_details, "
            "  ctrl.payload_json, TO_CHAR(ctrl.start_time, 'DD/MM/YYYY HH24:MI') AS fecha, "
            "  ctrl.start_time, ctrl.created_by "
            "FROM insis_gen_v10.doc_documents doc "
            "LEFT JOIN insis_cust_addon.cust_doc_printout_ctrl ctrl ON ctrl.doc_seq = doc.doc_seq "
            f"WHERE doc.policy_id IN ({', '.join(':' + k for k in binds)})",
            binds,
        )
    return calls


def _report_params(payload):
    """Valores de reportParams en orden (string_param1, 2, ...), o None si
    la llamada no los trae. Viene como lista o como un solo objeto."""
    try:
        rp = json.loads(payload or "{}").get("reportParams")
    except ValueError:
        return None
    if not rp:
        return None
    if isinstance(rp, dict):
        rp = [rp]
    by_name = {p.get("paramName"): p.get("paramValue") for p in rp if isinstance(p, dict)}
    n = max((int(k[len("string_param"):]) for k in by_name
             if k and k.startswith("string_param") and k[len("string_param"):].isdigit()), default=0)
    return [by_name.get(f"string_param{i}") for i in range(1, n + 1)]


def _fmt_params(values) -> str:
    return ", ".join("vacío" if v in (None, "") else str(v) for v in values)


def _insis_key(it, policy_id, master_ids):
    """(policy_ids, annex_id) con los que INSIS guarda este imprimible, o
    None si INSIS no lo genera (siniestros)."""
    report, params = it["report"], it["params"]
    if report in ("Car_Ind", "Car_Mul", "Cert_Ind", "End_Ind"):
        return [params[0]], params[1]
    if report == "Car_Mul_Autos_Maestra":
        return [params[1]], 0
    if report == "Car_Mul_Autos":
        return master_ids, 0
    if report.startswith("Cot_"):
        return [policy_id], 0
    if report == "Rec_Pag":
        return [policy_id], it.get("annex_id", 0)
    return None


def _insis_estado(it, calls) -> dict:
    llamadas = sorted((c for c in calls if c["start_time"]), key=lambda c: c["start_time"])
    if not llamadas:
        if any(c["doc_state"] == 2 for c in calls):
            return {"estado": "sin_registro",
                    "mensaje": "INSIS lo tiene guardado pero no hay registro de la llamada: no se pueden revisar los parámetros."}
        if calls:
            return {"estado": "no_generado",
                    "mensaje": "INSIS nunca lo llamó: en INSIS figura NO DISPONIBLE."}
        return {"estado": "sin_registro", "mensaje": "INSIS no tiene registro de este imprimible."}
    esperado = it["params"]
    if it["report"] == "Rec_Pag":
        # Un endoso puede tener varios recibos y cada uno es otra llamada.
        propias = [c for c in llamadas if (_report_params(c["payload_json"]) or [None])[0] == esperado[0]]
        llamadas = propias or llamadas
    c = llamadas[-1]
    base = {"fecha": c["fecha"], "quien": c["created_by"], "proceso": c["process_type"],
            "llamadas": len(llamadas), "payload": c["payload_json"]}
    cuando = f"INSIS ({c['fecha']}, {c['created_by']})"
    if c["result_state"] != "OK":
        return {**base, "estado": "error",
                "mensaje": f"{cuando} dio {c['result_state']}: {c['result_details'] or 'sin detalle'}"}
    enviados = _report_params(c["payload_json"])
    if enviados is None:
        return {**base, "estado": "sin_params",
                "mensaje": f"{cuando} no mandó reportParams: el PDF que guardó está en blanco."}
    if (it["report"] == "Cert_Ind" and len(enviados) == 1 and len(esperado) == 2
            and str(esperado[1]) == "0"):
        # En la emision INSIS manda el Cert_Ind solo con el policy_id, y sale
        # el mismo PDF que con annex 0 (UAT 09/11, 100000237889).
        enviados = enviados + [0]
    if (len(enviados) < len(esperado)
            or any(str(e) != str(s) for e, s in zip(esperado, enviados))):
        return {**base, "estado": "distintos",
                "mensaje": (f"{cuando} mandó {_fmt_params(enviados)} y este botón manda "
                            f"{_fmt_params(esperado)}: lo que guardó no es este documento.")}
    return {**base, "estado": "ok",
            "mensaje": f"{cuando} mandó los mismos parámetros ({_fmt_params(enviados)})."}


def _all_master_ids(cur, engagement_id) -> list:
    """Todas las MASTER del engagement, en cualquier estado: INSIS guarda el
    Car_Mul_Autos bajo la maestra aunque despues cambie de estado."""
    if not engagement_id:
        return []
    return [r["policy_id"] for r in _rows(
        cur,
        "SELECT DISTINCT policy_id FROM insis_gen_v10.policy_eng_policies "
        "WHERE engagement_id = :e AND eng_pol_type = 'MASTER'",
        {"e": engagement_id},
    )]


def _attach_insis(cur, items, policy_id, master_ids) -> None:
    keys = {}
    for i, it in enumerate(items):
        if not it.get("placeholder"):
            key = _insis_key(it, policy_id, master_ids)
            if key:
                keys[i] = key
    calls = _insis_calls(cur, [p for pids, _ in keys.values() for p in pids])
    for i, (pids, annex) in keys.items():
        report = items[i]["report"]
        propias = [c for c in calls
                   if _DOC_ID_REPORT.get(c["doc_id"], c["doc_id"]) == report
                   and c["policy_id"] in pids and int(c["annex_id"] or 0) == int(annex or 0)]
        items[i]["insis"] = _insis_estado(items[i], propias)


def _item(report, params, subtitulo=None, nota=None, downloadable=True, label=None):
    default_label, grupo = REPORTS[report]
    return {
        "report": report,
        "label": label or default_label,
        "grupo": grupo,
        "params": params,
        "subtitulo": subtitulo,
        "nota": nota,
        "downloadable": downloadable,
    }


def _maestra_items(engagement_id, masters):
    return [
        _item("Car_Mul_Autos_Maestra", [engagement_id, m["policy_id"]],
              subtitulo=f"Maestra {m.get('policy_no') or m['policy_id']} ({m.get('incisos', 0)} incisos)")
        for m in masters
    ]


def _cert_items(dependientes):
    """Cert_Ind de la emision de cada vivienda de una maestra INFONAVIT."""
    items = []
    for d in dependientes:
        partes = [f"Inciso {d['inciso']}" if d["inciso"] else None, d["policy_no"] or str(d["policy_id"])]
        nota = "Póliza cerrada (estado 30)" if d["policy_state"] == 30 else None
        items.append(_item("Cert_Ind", [d["policy_id"], 0], subtitulo=" — ".join(p for p in partes if p),
                           nota=nota))
    return items


def _infonavit_maestra_items(cur, master):
    """Maestra INFONAVIT: su Car_Mul (de la emision) + el Cert_Ind de cada vivienda."""
    deps = _dependientes(cur, master["policy_id"])
    sub = f"Maestra {master.get('policy_no') or master['policy_id']} ({len(deps)} incisos)"
    return [_item("Car_Mul", [master["policy_id"], 0], subtitulo=sub)] + _cert_items(deps)


def compute_for_engagement(env_key: str, engagement_id) -> dict:
    """Engagement multinciso. Autos: Car_Mul_Autos + una maestra por MASTER en
    estado 0. INFONAVIT (4005): por maestra, su Car_Mul + el Cert_Ind de cada
    vivienda. Un engagement puede mezclar los dos."""
    engagement_id = _native(engagement_id)
    with get_connection(env_key) as conn:
        with conn.cursor() as cur:
            masters = _masters(cur, engagement_id)
            autos = [m for m in masters if not _es_infonavit(m["insr_type"])]
            infonavit = [m for m in masters if _es_infonavit(m["insr_type"])]
            items = []
            if autos or not infonavit:
                items = [_item("Car_Mul_Autos", [engagement_id])] + _maestra_items(engagement_id, autos)
            for m in infonavit:
                items += _infonavit_maestra_items(cur, m)
            _attach_insis(cur, items, None, _all_master_ids(cur, engagement_id))
    return {"producto": "autos" if autos or not infonavit else "daños",
            "engagement_id": engagement_id, "masters": len(masters), "items": items}


def compute_documents(env_key: str, policy: dict) -> dict:
    policy_id = policy["policy_id"]
    policy_no = policy.get("policy_no")
    producto = _product(policy.get("insr_type"))
    estado = policy.get("policy_state")
    emitida = estado is not None and estado >= 0
    cotizacion = estado == -4

    endosos = []
    if emitida:
        for a in list_annexes(env_key, policy_id):
            if not a["annex_id"]:
                continue  # annex 0 es la emision, ya va aparte
            # annex_no = letra del endoso + "-" + numero (annex_details_view).
            # Puede venir sin letra ("-104767"). Las cancelaciones sin numero
            # ("C-") ya llegan completadas con el annex_id (ver
            # _completar_no_endoso en resolver.py); si igual faltara el
            # numero, se agrega el annex_id para distinguirlas.
            letra, _, numero = (a["annex_no"] or "").partition("-")
            if numero:
                annex_no = a["annex_no"]
            elif a["annex_no"]:
                annex_no = f"{a['annex_no']} (annex_id {a['annex_id']})"
            else:
                annex_no = f"annex_id {a['annex_id']}"
            partes = [annex_no, a["tipo_endoso"], a["tipificacion"]]
            endosos.append({
                "annex_id": a["annex_id"],
                "sub": " — ".join(p for p in partes if p),
                "version": f"{annex_no} · Endoso {letra}" if letra else annex_no,
            })

    items = []
    masters = []
    engagement_id = None
    with get_connection(env_key) as conn:
        with conn.cursor() as cur:
            autos_multinciso = False
            eng_tipo = None
            # Rol de la poliza en un engagement INFONAVIT (MASTER/DEPENDENT);
            # None si no es 4005 o es una poliza suelta (eng_pol_type POLICY).
            infonavit = None
            if producto == "autos":
                eng = _engagement_of(cur, policy_id)
                engagement_id = eng["engagement_id"] if eng else None
                eng_tipo = eng["eng_pol_type"] if eng else None
                if engagement_id:
                    # Las maestras INFONAVIT de un engagement mixto no llevan
                    # Car_Mul_Autos_Maestra.
                    masters = [m for m in _masters(cur, engagement_id) if not _es_infonavit(m["insr_type"])]
                    autos_multinciso = bool(masters)
                incisos = len(masters) if autos_multinciso else 0
                multinciso = autos_multinciso
            else:
                incisos = _count_incisos_danios(cur, policy_id)
                multinciso = incisos > 1
                if _es_infonavit(policy.get("insr_type")):
                    eng = _engagement_of(cur, policy_id)
                    if eng and eng["eng_pol_type"] in ("MASTER", "DEPENDENT"):
                        infonavit = eng
                        engagement_id = eng["engagement_id"]

            dependientes = []
            if infonavit and infonavit["eng_pol_type"] == "MASTER":
                # La maestra tiene un solo objeto ("Multincisos"): los incisos
                # son sus viviendas dependientes.
                dependientes = _dependientes(cur, policy_id)
                incisos = len(dependientes)

            # Carátula: una por la emision y una por cada endoso, salvo autos
            # multinciso (Car_Mul_Autos* no reciben annex_id).
            if emitida:
                if autos_multinciso:
                    items.append(_item("Car_Mul_Autos", [engagement_id]))
                    if eng_tipo == "MASTER":
                        items.append(_item("Car_Mul_Autos_Maestra", [engagement_id, policy_id],
                                           subtitulo=f"Maestra {policy_no or policy_id}"))
                    else:
                        items.extend(_maestra_items(engagement_id, masters))
                elif infonavit and infonavit["eng_pol_type"] == "MASTER":
                    # Maestra INFONAVIT: Car_Mul (emision y endosos) + el
                    # Cert_Ind de cada vivienda. Car_Ind no corresponde.
                    items.append(_item("Car_Mul", [policy_id, 0], subtitulo="Emisión"))
                    for e in endosos:
                        items.append(_item("Car_Mul", [policy_id, e["annex_id"]], subtitulo=e["sub"]))
                    items.extend(_cert_items(dependientes))
                elif infonavit:
                    # Vivienda INFONAVIT: Cert_Ind con los parametros de
                    # Car_Ind (emision y cada endoso) + el Car_Mul de su maestra.
                    items.append(_item("Cert_Ind", [policy_id, 0], subtitulo="Emisión"))
                    for e in endosos:
                        items.append(_item("Cert_Ind", [policy_id, e["annex_id"]], subtitulo=e["sub"]))
                    maestra = _poliza(cur, infonavit["master_policy_id"]) if infonavit["master_policy_id"] else None
                    if maestra and (maestra["policy_state"] or 0) >= 0:
                        items.append(_item("Car_Mul", [maestra["policy_id"], 0],
                                           subtitulo=f"Maestra {maestra['policy_no'] or maestra['policy_id']}"))
                        masters = [maestra]
                else:
                    report = "Car_Mul" if multinciso else "Car_Ind"
                    items.append(_item(report, [policy_id, 0], subtitulo="Emisión"))
                    for e in endosos:
                        items.append(_item(report, [policy_id, e["annex_id"]], subtitulo=e["sub"]))

            if cotizacion:
                quote_id = _quote_id(cur, policy_id)
                nota = None if quote_id is not None else "No se encontró quote_id para esta póliza"
                report = "Cot_Mul_Autos" if autos_multinciso else "Cot_Mul" if multinciso else "Cot_Ind"
                items.append(_item(report, [quote_id], nota=nota, downloadable=quote_id is not None))

            for e in endosos:
                items.append(_item("End_Ind", [policy_id, e["annex_id"]], subtitulo=e["sub"]))

            # Recibos agrupados por version: emision y despues cada endoso, en
            # ese orden. Una version sin recibo igual se lista (placeholder)
            # para que se vea a que endoso le falta — p.ej. los endosos B no
            # mueven prima y no generan recibo.
            # blc_transactions.annex es texto ("0", "3000104377"): sin
            # convertir, "0" no cuenta como emision y no matchea los annex_id
            # (int) de los endosos. generar-imprimibles tiene el mismo bug.
            recibos_por_annex: dict[int, list] = {}
            for r in _receipts(cur, policy_id, policy_no):
                recibos_por_annex.setdefault(int(r["annex"] or 0), []).append(r)
            versiones = []
            if emitida:
                versiones = [(0, "Endoso 0 (Emisión)")] + [(e["annex_id"], e["version"]) for e in endosos]
            conocidos = {annex for annex, _ in versiones}
            # Recibos de un annex que no esta en la lista (p.ej. endoso
            # cancelado, que annex_details_view excluye) van al final.
            versiones += [(annex, "Endoso 0 (Emisión)" if not annex else f"annex_id {annex}")
                          for annex in sorted(recibos_por_annex) if annex not in conocidos]
            for annex, version in versiones:
                recibos = recibos_por_annex.get(annex, [])
                if not recibos:
                    items.append({**_item("Rec_Pag", [], subtitulo=version, downloadable=False),
                                  "placeholder": True, "annex_id": annex})
                reemplaza = _notas_de_reemplazo(recibos)
                anuladas = set(reemplaza.values())
                for r in recibos:
                    doc = r["doc_number"]
                    if doc in anuladas:
                        continue
                    notas = []
                    if doc in reemplaza:
                        notas.append(f"Reemplaza a {reemplaza[doc]}, la nota de crédito que anula "
                                     "los recibos anteriores (no se muestra)")
                    if r["en_blanco"]:
                        notas.append("Todas sus cuotas están pagadas: la versión neteada de Rec_Pag lo devuelve en blanco")
                    # Cuando INSIS creo el documento (blc_documents.created_on),
                    # no cuando lo imprimio. issue_date no sirve: es solo la
                    # fecha contable y en las corridas nocturnas queda en el
                    # dia anterior (PREMIUM-251410 en PROD: creado 11/09 00:16,
                    # issue_date 10/09).
                    generado = r["created_on"].strftime("%d/%m/%Y %H:%M") if r["created_on"] else None
                    items.append({**_item("Rec_Pag", [doc], subtitulo=f"{version} — {doc}",
                                          nota=" · ".join(notas) or None),
                                  "annex_id": annex, "generado": generado})

            for c in _claims(cur, policy_id):
                sub = f"{c['claim_regid'] or c['claim_id']} - {c['claim_type'] or ''}".strip(" -")
                items.append(_item("SIN_04", [c["claim_id"]], subtitulo=sub,
                                   nota="Los demás SIN_0X piden string_param2/3 sin mapear"))

            _attach_insis(cur, items, policy_id, _all_master_ids(cur, engagement_id))

    return {
        "policy_id": policy_id,
        "policy_no": policy_no,
        "producto": producto,
        "estado": estado,
        "emitida": emitida,
        "cotizacion": cotizacion,
        "incisos": incisos,
        "engagement_id": engagement_id,
        "masters": len(masters),
        "items": items,
    }


def resolve(env_key: str, raw: str) -> dict:
    """Mismo orden que /resolve de generar-imprimibles: poliza directa ->
    engagement_id (calcula sus documentos directo) -> quote_id. Solo calcula
    documentos si queda una sola poliza; con varias, el frontend pide los de
    la que se elija (/doc_for_policy)."""
    result = lookup_policy(env_key, raw)
    matches = result["matches"]
    if not matches:
        eng_id = resolve_engagement(env_key, raw)
        if eng_id:
            result["engagement_id"] = _native(eng_id)
            result["documentos"] = compute_for_engagement(env_key, eng_id)
            return result
        policy_ids = resolve_quote(env_key, raw)
        if policy_ids:
            result["quote_id"] = raw
            for pid in policy_ids:
                matches.extend(lookup_policy(env_key, str(pid))["matches"])
    if len(matches) == 1:
        result["documentos"] = compute_documents(env_key, matches[0])
    return result


def blank_hint(report: str, params: list) -> str:
    """Por que un PDF puede venir en blanco (200 OK pero sin texto: la vista
    del reporte no devolvio filas)."""
    base = ("La vista no devolvió filas: el parámetro no existe en este ambiente, o la póliza "
            "es muy reciente y todavía no llegó a RAWDB (la réplica tarda ~3-10 s).")
    if report == "Rec_Pag":
        return base + " En recibos, también pasa si todas las cuotas están pagadas (versión neteada)."
    if report in ("Car_Ind", "Car_Mul") and len(params) > 1 and str(params[1]) not in ("", "0"):
        # CAR_IND_DANIOS_VIEW (desplegada en PROD el 06/10) solo arma filas de
        # endoso para estas razones; el resto (p.ej. 55 aumento de suma
        # asegurada, 38 endoso B libre) sale en blanco.
        return ("La carátula de un endoso solo sale para algunos motivos: cambio de agente, de forma "
                "de pago, de cliente/asegurado o de domicilio, corrección de nombre/RFC y asegurado "
                "alterno. Para otros (p.ej. aumento de suma asegurada o endoso B libre) sale en blanco. "
                + base)
    return base
