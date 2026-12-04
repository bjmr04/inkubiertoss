from datetime import date, timedelta
from collections import defaultdict
from decimal import Decimal
import hashlib
import json
from data.productos import listar_productos
from repositories.ventas import VentasFudoRepository


def consultar_conciliacion(desde=None, hasta=None):
    todo = desde is None and hasta is None
    def consultar(tabla, campos, orden):
        filas = []
        while True:
            q = client.table(tabla).select(campos)
            if not todo:
                fin = hasta + timedelta(days=1) if tabla == "hecho_reporte_ventas_fudo" else hasta
                q = q.gte("fecha_venta", desde.isoformat()).lte("fecha_venta", fin.isoformat())
            for campo in orden:
                q = q.order(campo)
            lote = q.range(len(filas), len(filas)+499).execute().data or []
            filas.extend(lote)
            if len(lote) < 500:
                return filas
    if True:
        client = VentasFudoRepository().client
        horario = consultar("hecho_reporte_ventas_fudo", "fecha_venta,hora,total_venta", ["fecha_venta", "hora"])
        detalle = consultar("hecho_venta_fudo", "id_venta_fudo,fecha_venta,total_venta,cantidad_total,id_producto_relacionado", ["fecha_venta", "id_venta_fudo"])
        productos = {str(p["id_producto"]): p for p in listar_productos(solo_activos=False)}
        h, d = defaultdict(Decimal), defaultdict(Decimal)
        pendientes, sin_costo = defaultdict(int), defaultdict(int)
        costos, huellas = defaultdict(Decimal), defaultdict(list)
        for f in horario:
            jornada = date.fromisoformat(str(f["fecha_venta"])[:10])
            if int(f["hora"]) < 6:
                jornada -= timedelta(days=1)
            if not todo and not (desde <= jornada <= hasta):
                continue
            h[jornada.isoformat()] += Decimal(str(f["total_venta"]))
            huellas[jornada.isoformat()].append(["horario", f])
        for f in detalle:
            fecha = str(f["fecha_venta"])[:10]
            d[fecha] += Decimal(str(f["total_venta"]))
            pid = f.get("id_producto_relacionado")
            if pid is None:
                pendientes[fecha] += 1
            else:
                p = productos.get(str(pid), {})
                if Decimal(str(p.get("costo_base") or 0)) <= 0 or Decimal(str(f.get("cantidad_total") or 0)) <= 0:
                    sin_costo[fecha] += 1
                else:
                    costos[fecha] += Decimal(str(p["costo_base"])) * Decimal(str(f["cantidad_total"]))
            huellas[fecha].append(["detalle", f, productos.get(str(pid), {}).get("costo_base")])
    firmas = {k: hashlib.sha256(json.dumps(v, sort_keys=True, default=str).encode()).hexdigest() for k, v in huellas.items()}
    confirmaciones = {}
    if True:
        for fecha in sorted(h.keys() | d.keys()):
            filas = client.table("hecho_conciliacion_ventas").select("huella_registros").eq("fecha_jornada", fecha).order("id_conciliacion", desc=True).limit(1).execute().data or []
            if filas:
                confirmaciones[fecha] = filas[0]["huella_registros"]
    return client, h, d, pendientes, sin_costo, costos, firmas, confirmaciones
