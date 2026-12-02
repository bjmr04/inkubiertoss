"""Importación e historial del reporte original de ventas FUDO."""
from __future__ import annotations
import hashlib
from datetime import timedelta
import pandas as pd
import streamlit as st
from core.tiempo import hoy_chile
from data.permisos import ADMINISTRADOR
from ui.format import fmt_cantidad, fmt_clp
from ui.layout import metric_grid, page_header
from ui.state import go, render_flash

def _render_resumen_horario(contenido, nombre, user, firma):
    from io import BytesIO
    from decimal import Decimal
    from data.permisos import exigir_admin
    from data.cache import limpiar_cache
    from db.supabase_client import get_supabase_client
    from services.fudo_resumen import leer_reporte_resumido, resumir_reporte

    exigir_admin(user)
    st.markdown("### Reporte de ventas por hora detectado")
    st.caption("Se importa la hoja Evolución de ventas. Las otras hojas del reporte FUDO se incorporarán en una etapa posterior.")
    try:
        registros = leer_reporte_resumido(BytesIO(contenido))
        if not registros:
            st.warning("El reporte no contiene registros.")
            return
        resumen = resumir_reporte(registros)
        client = get_supabase_client()
        existentes = {}
        inicio = 0
        while True:
            lote = (client.table("hecho_venta_resumen_fudo")
                    .select("fecha_venta,hora,total_venta,cantidad_operaciones")
                    .gte("fecha_venta", min(r["fecha"] for r in registros))
                    .lte("fecha_venta", max(r["fecha"] for r in registros))
                    .order("fecha_venta").order("hora")
                    .range(inicio, inicio + 499).execute().data or [])
            for fila in lote:
                existentes[(fila["fecha_venta"], fila["hora"])] = fila
            if len(lote) < 500:
                break
            inicio += 500
        nuevos, conflictos, duplicados = [], [], 0
        for fila in registros:
            anterior = existentes.get((fila["fecha"], fila["hora"]))
            if anterior is None:
                nuevos.append({
                    "fecha_venta": fila["fecha"], "hora": fila["hora"],
                    "total_venta": str(fila["ventas"]),
                    "cantidad_operaciones": fila["cantidad_operaciones"],
                    "origen_archivo": nombre,
                    "datos_raw": {"Fecha": fila["fecha"], "Hora": fila["hora"],
                                  "Ventas": str(fila["ventas"]),
                                  "Cantidad de ventas": fila["cantidad_operaciones"]},
                })
            elif (Decimal(str(anterior["total_venta"])) == fila["ventas"]
                  and anterior["cantidad_operaciones"] == fila["cantidad_operaciones"]):
                duplicados += 1
            else:
                conflictos.append(fila)
    except ValueError as exc:
        st.error(str(exc))
        return
    except Exception:
        st.error("No se pudo validar el reporte horario contra Supabase.")
        return
    metric_grid([
        {"label": "Ventas del archivo", "value": fmt_clp(resumen["ventas_totales"]), "tone": "green"},
        {"label": "Operaciones", "value": fmt_cantidad(resumen["cantidad_operaciones"]), "tone": "muted"},
        {"label": "Nuevos", "value": fmt_cantidad(len(nuevos)), "tone": "green"},
        {"label": "Duplicados", "value": fmt_cantidad(duplicados), "tone": "amber"},
    ])
    st.dataframe(pd.DataFrame(registros), hide_index=True)
    if conflictos:
        st.error("Existen fechas y horas con montos o cantidades diferentes. No se importará el archivo hasta revisar las diferencias.")
        st.dataframe(pd.DataFrame(conflictos), hide_index=True)
        return
    if not nuevos:
        st.info("Todos los registros ya existen. No se agregaron ventas.")
        return
    confirmado = st.checkbox("Confirmo la importación de los registros nuevos", key="horario_confirmar_" + firma)
    if st.button("Importar reporte horario", disabled=not confirmado, key="horario_importar_" + firma):
        try:
            exigir_admin(user)
            client.table("hecho_venta_resumen_fudo").insert(nuevos).execute()
        except Exception:
            st.error("No se pudo confirmar la importación. Revisa nuevamente el archivo; no se sobrescriben registros existentes.")
            return
        limpiar_cache()
        st.success(f"Importación completada: {len(nuevos)} registros nuevos.")


def _render_historial_horario() -> None:
    from datetime import date
    from decimal import Decimal
    from repositories.ventas import VentasFudoRepository

    st.caption("Fechas originales de FUDO. La jornada comercial comienza a las 06:00.")
    c1, c2, c3 = st.columns(3)
    desde = c1.date_input("Desde", hoy_chile() - timedelta(days=30), format="DD/MM/YYYY", key="hist_hora_desde")
    hasta = c2.date_input("Hasta", hoy_chile(), format="DD/MM/YYYY", key="hist_hora_hasta")
    todo = c3.checkbox("Todas las fechas", key="hist_hora_todo")
    if not todo and desde > hasta:
        st.warning("El rango de fechas no es válido.")
        return
    filas = []
    try:
        client = get_supabase_client()
        while True:
            q = client.table("hecho_venta_resumen_fudo").select(
                "fecha_venta,hora,total_venta,cantidad_operaciones"
            )
            if not todo:
                q = q.gte("fecha_venta", desde.isoformat()).lte("fecha_venta", hasta.isoformat())
            lote = q.order("fecha_venta").order("hora").range(len(filas), len(filas)+499).execute().data or []
            filas.extend(lote)
            if len(lote) < 500:
                break
        datos = []
        for f in filas:
            fecha = date.fromisoformat(str(f["fecha_venta"])[:10])
            hora = int(f["hora"])
            jornada = fecha - timedelta(days=1) if hora < 6 else fecha
            datos.append({"Fecha FUDO": fecha.isoformat(), "Hora": f"{hora:02d}:00",
                          "Jornada comercial": jornada.isoformat(),
                          "Ingresos CLP": Decimal(str(f["total_venta"])),
                          "Operaciones": int(f["cantidad_operaciones"]) if f["cantidad_operaciones"] is not None else None})
    except Exception:
        st.error("No se pudo consultar el historial horario. Intenta nuevamente.")
        return
    if not datos:
        st.info("No hay registros horarios para las fechas seleccionadas.")
        return
    metric_grid([
        {"label": "Ingresos", "value": fmt_clp(sum(d["Ingresos CLP"] for d in datos)), "tone": "wine"},
        {"label": "Operaciones", "value": fmt_cantidad(sum(d["Operaciones"] for d in datos)) if all(d["Operaciones"] is not None for d in datos) else "—", "tone": "muted"},
        {"label": "Registros horarios", "value": fmt_cantidad(len(datos)), "tone": "green"},
    ])
    df = pd.DataFrame(datos).sort_values(["Fecha FUDO", "Hora"], ascending=False)
    st.dataframe(df, hide_index=True, width="stretch")
    st.download_button("Descargar historial horario CSV", df.to_csv(index=False).encode("utf-8-sig"),
                       "historial_fudo_horario.csv", "text/csv", key="hist_hora_csv")


def _importar_horario(user):
    st.caption("Selecciona el Excel original de FUDO con la hoja Evolución de ventas.")
    archivo = st.file_uploader("Reporte horario original FUDO", type=["xlsx", "xls"],
                               key="gestion_horario_upload", max_upload_size=25)
    if archivo is None:
        return
    contenido = archivo.getvalue()
    from io import BytesIO
    from data.permisos import exigir_admin
    try:
        exigir_admin(user)
        if not contenido or len(contenido) > 25 * 1024 * 1024:
            st.error("El reporte debe contener datos y no superar los 25 MB.")
            return
        hojas = pd.ExcelFile(BytesIO(contenido)).sheet_names
    except Exception:
        st.error("No se pudo leer el archivo Excel. Comprueba que sea un reporte FUDO válido.")
        return
    if "Evolución de ventas" not in hojas:
        st.error("Este archivo no contiene la hoja Evolución de ventas. Verifica que sea el reporte original de FUDO.")
        return
    firma = hashlib.sha256(contenido).hexdigest()[:12]
    _render_resumen_horario(contenido, archivo.name, user, firma)


def render_fudo() -> None:
    """Gestión exclusiva del reporte Excel original de FUDO."""
    user = st.session_state.get("user") or {}
    if user.get("rol") != ADMINISTRADOR:
        st.error("No tienes permisos para acceder a esta sección.")
        st.stop()

    page_header("Reportes de FUDO", "Importa y consulta los ingresos del reporte Excel original de FUDO.")
    render_flash()
    st.markdown('<div class="ink-scope">Administración · reportes FUDO</div>', unsafe_allow_html=True)
    importar, historial = st.tabs(["Importar reporte FUDO", "Historial de ventas"])
    with importar:
        _importar_horario(user)
    with historial:
        _render_historial_horario()
    if st.button("Ir a Rentabilidad", key="fudo_ir_rentabilidad"):
        go("rentabilidad")
