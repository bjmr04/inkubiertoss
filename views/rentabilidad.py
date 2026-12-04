"""Análisis de ingresos del reporte FUDO sin conciliación por producto."""
from __future__ import annotations
from datetime import timedelta
from typing import Any
import pandas as pd
import streamlit as st
from core.tiempo import hoy_chile
from data.catalogos import listar_eventos
from data.errors import ErrorDatos
from data.permisos import ADMINISTRADOR
from ui.feedback import mostrar_error
from ui.format import fmt_cantidad, fmt_clp
from ui.layout import metric_grid, page_header

def _clp(valor: Any) -> str:
    return fmt_clp(valor) if valor is not None else "—"

def _ventas_horarias(desde, hasta):
    """Lee ingresos horarios sin mezclarlos con ventas por producto."""
    from db.supabase_client import get_supabase_client

    client = get_supabase_client()
    filas = []
    inicio = 0
    while True:
        consulta = client.table("hecho_reporte_ventas_fudo").select(
            "fecha_venta,hora,total_venta,cantidad_operaciones"
        )
        if desde is not None:
            consulta = consulta.gte("fecha_venta", desde.isoformat())
        if hasta is not None:
            consulta = consulta.lte("fecha_venta", hasta.isoformat())
        lote = (consulta.order("fecha_venta").order("hora")
                .range(inicio, inicio + 499).execute().data or [])
        filas.extend(lote)
        if len(lote) < 500:
            break
        inicio += 500
    return filas


def _jornadas_horarias(filas, desde=None, hasta=None):
    """Agrupa horas FUDO por jornada comercial, sin alterar la fecha original."""
    from datetime import date
    from decimal import Decimal

    jornadas = {}
    for fila in filas:
        fecha = date.fromisoformat(str(fila["fecha_venta"])[:10])
        if int(fila["hora"]) < 6:
            fecha -= timedelta(days=1)
        if (desde is not None and fecha < desde) or (hasta is not None and fecha > hasta):
            continue
        jornadas[fecha] = jornadas.get(fecha, Decimal(0)) + Decimal(str(fila["total_venta"]))
    return jornadas




def _costos_por_jornada(desde=None, hasta=None):
    """Obtiene consumos y mermas con jornada comercial verificable."""
    from datetime import date
    from decimal import Decimal
    from db.supabase_client import get_supabase_client

    client = get_supabase_client()
    resumen = {}
    inicio = 0
    while True:
        consulta = client.table("vista_costos_jornada_simple").select(
            "jornada_comercial,clasificacion_costo,costo_jornada_clp"
        ).not_.is_("jornada_comercial", "null")
        if desde is not None:
            consulta = consulta.gte("jornada_comercial", desde.isoformat())
        if hasta is not None:
            consulta = consulta.lte("jornada_comercial", hasta.isoformat())
        lote = consulta.range(inicio, inicio + 499).execute().data or []
        for fila in lote:
            fecha = date.fromisoformat(str(fila["jornada_comercial"])[:10])
            tipo = str(fila.get("clasificacion_costo") or "")
            if tipo not in ("Consumo", "Merma"):
                continue
            registro = resumen.setdefault(fecha, {"Consumo": Decimal(0), "Merma": Decimal(0)})
            registro[tipo] += Decimal(str(fila.get("costo_jornada_clp") or 0))
        if len(lote) < 500:
            break
        inicio += 500
    return resumen


def render_rentabilidad() -> None:
    """Análisis de ingresos FUDO sin ventas por producto ni conciliación."""
    from datetime import date
    from decimal import Decimal

    user = st.session_state.get("user") or {}
    if user.get("rol") != ADMINISTRADOR:
        st.error("No tienes permisos para acceder a esta sección.")
        st.stop()

    page_header("Análisis de ingresos FUDO", "Ingresos reales por jornada y eventos; los costos de insumos se registran mediante movimientos de inventario.")
    st.caption("Las ventas FUDO no incluyen detalle de consumo de insumos. No se calcula utilidad ni margen por producto a partir de ellas.")
    hoy = hoy_chile()
    c1, c2, c3 = st.columns(3)
    with c1:
        desde = st.date_input("Desde", value=hoy - timedelta(days=90), format="DD/MM/YYYY", key="rent_desde")
    with c2:
        hasta = st.date_input("Hasta", value=hoy, format="DD/MM/YYYY", key="rent_hasta")
    with c3:
        todo = st.checkbox("Todo el período", key="rent_todo")
    if not todo and desde > hasta:
        st.warning("La fecha inicial debe ser anterior o igual a la final.")
        return
    try:
        # Incluir el día posterior para capturar las horas 00:00–05:59 de la última jornada.
        filas = _ventas_horarias(None if todo else desde, None if todo else hasta + timedelta(days=1))
        jornadas = _jornadas_horarias(filas, None if todo else desde, None if todo else hasta)
    except Exception:
        st.error("No se pudieron consultar los ingresos FUDO.")
        return

    try:
        costos = _costos_por_jornada(None if todo else desde, None if todo else hasta)
    except Exception:
        costos = None
        st.warning("No se pudieron consultar los costos operativos por jornada.")

    total = sum(jornadas.values(), Decimal(0))
    metric_grid([
        {"label": "Ingresos del período", "value": _clp(total), "tone": "wine"},
        {"label": "Jornadas con ventas registradas", "value": fmt_cantidad(len(jornadas)), "tone": "default"},
        {"label": "Promedio por jornada registrada", "value": _clp(total / len(jornadas)) if jornadas else "—", "tone": "muted"},
    ])
    if not jornadas:
        st.info("No hay datos de ventas FUDO para el período seleccionado.")
    else:
        st.markdown("### Evolución de ingresos por jornada")
        df = pd.DataFrame([
            {"Jornada": fecha.strftime("%d/%m/%Y"), "Ingresos ($ CLP)": float(monto)}
            for fecha, monto in sorted(jornadas.items())
        ]).set_index("Jornada")
        st.bar_chart(df, use_container_width=True)
        st.caption("Solo se muestran jornadas con registros importados. Una fecha sin registros no equivale necesariamente a ventas cero.")
    try:
        eventos = listar_eventos(incluir_inactivos=True)
    except ErrorDatos as exc:
        mostrar_error(exc, prefijo="No se pudieron consultar los eventos.")
        eventos = []
    st.markdown("### Ingresos en jornadas con artistas")
    fechas_evento = set()
    grupos = {}
    for evento in eventos:
        valor = evento.get("fecha_evento")
        if not valor:
            continue
        try:
            fecha = date.fromisoformat(str(valor)[:10])
        except ValueError:
            continue
        fechas_evento.add(fecha)
        if (todo or desde <= fecha <= hasta):
            grupos.setdefault(fecha, []).append(evento)
    normales = [monto for fecha, monto in jornadas.items() if fecha not in fechas_evento]
    promedio = sum(normales, Decimal(0)) / len(normales) if normales else None
    st.caption("Ventas FUDO y costos de consumos y mermas por jornada. No atribuye las ventas a un artista individual ni representa utilidad neta.")
    filas_evento = []
    for fecha, grupo in sorted(grupos.items(), reverse=True):
        ingreso = jornadas.get(fecha)
        desglose = costos.get(fecha) if costos is not None else None
        consumo = desglose["Consumo"] if desglose is not None else None
        merma = desglose["Merma"] if desglose is not None else None
        costo_total = consumo + merma if desglose is not None else None
        filas_evento.append({
            "Jornada": fecha.strftime("%d/%m/%Y"),
            "Artistas": " / ".join(str(e.get("nombre_artista") or "Sin nombre") for e in grupo),
            "Ingresos ($ CLP)": _clp(ingreso) if ingreso is not None else "Sin datos",
            "Consumos ($ CLP)": _clp(consumo) if consumo is not None else "Sin datos",
            "Mermas ($ CLP)": _clp(merma) if merma is not None else "Sin datos",
            "Costo operativo total ($ CLP)": _clp(costo_total) if costo_total is not None else "Sin datos",
            "Ventas menos costos registrados ($ CLP)": _clp(ingreso - costo_total) if ingreso is not None and costo_total is not None else "Sin datos",
            "Diferencia frente al promedio sin evento ($ CLP)": _clp(ingreso - promedio) if ingreso is not None and promedio is not None else "Sin datos",
        })
    if filas_evento:
        st.dataframe(pd.DataFrame(filas_evento), use_container_width=True, hide_index=True)
    else:
        st.info("No hay eventos registrados en el período.")
    st.info("Los costos consideran consumos y mermas una sola vez. Si no hay movimientos con hora real asignables a una jornada, se muestra Sin datos, no $0. La diferencia no incluye otros gastos ni constituye utilidad neta.")
