"""Importación e historial del reporte original de ventas FUDO."""
from __future__ import annotations
import hashlib
from datetime import timedelta
import pandas as pd
import streamlit as st
from core.tiempo import hoy_chile
from data.permisos import ADMINISTRADOR
from ui.format import fmt_cantidad, fmt_clp, fmt_fecha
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
    st.caption("La hoja Evolución de ventas alimenta los ingresos horarios; los otros desgloses se importan por separado, sin sumar sus montos al total.")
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
            lote = (client.table("hecho_reporte_ventas_fudo")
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
                    "dia_semana": ["lunes","martes","miércoles","jueves","viernes","sábado","domingo"][pd.Timestamp(fila["fecha"]).weekday()],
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
    vista = pd.DataFrame(registros)
    vista.insert(1, "día_semana", pd.to_datetime(vista["fecha"]).dt.day_name().map({"Monday":"lunes","Tuesday":"martes","Wednesday":"miércoles","Thursday":"jueves","Friday":"viernes","Saturday":"sábado","Sunday":"domingo"}))
    vista["fecha"] = vista["fecha"].map(fmt_fecha)
    st.dataframe(vista, hide_index=True)
    if conflictos:
        st.error("Existen fechas y horas con montos o cantidades diferentes. No se importará el archivo hasta revisar las diferencias.")
        conflictos_vista = pd.DataFrame(conflictos)
        if "fecha" in conflictos_vista.columns:
            conflictos_vista["fecha"] = conflictos_vista["fecha"].map(fmt_fecha)
        st.dataframe(conflictos_vista, hide_index=True)
        return
    if not nuevos:
        st.info("Todos los registros ya existen. No se agregaron ventas.")
        return
    confirmado = st.checkbox("Confirmo la importación de los registros nuevos", key="horario_confirmar_" + firma)
    if st.button("Importar reporte horario", disabled=not confirmado, key="horario_importar_" + firma):
        try:
            exigir_admin(user)
            client.table("hecho_reporte_ventas_fudo").insert(nuevos).execute()
        except Exception:
            st.error("No se pudo confirmar la importación. Revisa nuevamente el archivo; no se sobrescriben registros existentes.")
            return
        limpiar_cache()
        st.success(f"Importación completada: {len(nuevos)} registros nuevos.")


def _render_historial_horario() -> None:
    from datetime import date
    from decimal import Decimal
    from db.supabase_client import get_supabase_client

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
            q = client.table("hecho_reporte_ventas_fudo").select(
                "fecha_venta,hora,dia_semana,total_venta,cantidad_operaciones"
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
            datos.append({"Fecha FUDO": fecha, "Día de la semana": f.get("dia_semana") or ["lunes","martes","miércoles","jueves","viernes","sábado","domingo"][fecha.weekday()], "Hora": f"{hora:02d}:00",
                          "Jornada comercial": jornada,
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
    df["Fecha FUDO"] = df["Fecha FUDO"].map(fmt_fecha)
    df["Jornada comercial"] = df["Jornada comercial"].map(fmt_fecha)
    st.dataframe(df, hide_index=True, width="stretch")
    st.download_button("Descargar historial horario CSV", df.to_csv(index=False).encode("utf-8-sig"),
                       "historial_fudo_horario.csv", "text/csv", key="hist_hora_csv")



def _render_desgloses(contenido, nombre, firma, user):
    """Vista previa y confirmación de las otras hojas del mismo Excel."""
    from decimal import Decimal
    from io import BytesIO
    from data.permisos import exigir_admin
    from data.cache import limpiar_cache
    from db.supabase_client import get_supabase_client
    from services.fudo_resumen import leer_reporte_resumido
    from services.fudo_desgloses import leer_desgloses, comparar_desgloses, guardar_desgloses

    st.markdown("### Desgloses de FUDO")
    try:
        exigir_admin(user)
        desgloses = leer_desgloses(contenido, nombre)
    except ValueError as exc:
        st.error(f"El Excel no cumple el formato esperado: {exc}")
        return
    except Exception as exc:
        st.error(f"No se pudieron leer los desgloses ({type(exc).__name__}).")
        return
    try:
        client = get_supabase_client()
        nuevos, conflictos, duplicados = comparar_desgloses(client, desgloses)
    except Exception as exc:
        st.error(f"No se pudieron consultar los desgloses en Supabase ({type(exc).__name__}).")
        return

    resumen = []
    for hoja, filas in desgloses.items():
        resumen.append({
            "Hoja": hoja, "Registros": len(filas),
            "Ventas ($ CLP)": fmt_clp(sum((Decimal(f["ventas"]) for f in filas), Decimal(0)))
        })
    st.dataframe(pd.DataFrame(resumen), hide_index=True, use_container_width=True)
    total_horario = sum((Decimal(str(f["ventas"])) for f in leer_reporte_resumido(BytesIO(contenido))), Decimal(0))
    total_pagos = sum((Decimal(str(f["ventas"])) for f in desgloses["Medios de pago"]), Decimal(0))
    if total_pagos != total_horario:
        st.warning(f"Medios de pago difiere de Evolución de ventas en {fmt_clp(abs(total_horario-total_pagos))}. Se conservan los montos originales; revisa el reporte FUDO.")
    st.markdown("#### Detalle de medios de pago y camareros")
    for hoja, filas in desgloses.items():
        st.markdown(f"**{hoja}**")
        if filas:
            tabla = pd.DataFrame(filas)
            columnas = ["fecha", "dia_semana", "medio_pago" if hoja == "Medios de pago" else "usuario_camarero", "ventas", "cantidad_ventas" if hoja == "Medios de pago" else "cantidad_productos"]
            tabla_vista = tabla[columnas].copy()
            tabla_vista["fecha"] = tabla_vista["fecha"].map(fmt_fecha)
            st.dataframe(tabla_vista, hide_index=True, use_container_width=True)
        else:
            st.caption("Sin registros.")
    st.caption(f"Desgloses nuevos: {len(nuevos)} · Duplicados: {duplicados} · Conflictos: {len(conflictos)}")
    if conflictos:
        st.error("Hay registros con la misma fecha y categoría, pero valores diferentes. No se importarán los desgloses.")
        conflictos_vista = pd.DataFrame(conflictos)
        if "fecha" in conflictos_vista.columns:
            conflictos_vista["fecha"] = conflictos_vista["fecha"].map(fmt_fecha)
        st.dataframe(conflictos_vista, hide_index=True)
        return
    if not nuevos:
        st.info("Los desgloses ya están importados. No se duplicarán.")
        return
    confirmado = st.checkbox("Confirmo la importación de desgloses FUDO", key="desgloses_confirmar_"+firma)
    if st.button("Importar desgloses FUDO", disabled=not confirmado, key="desgloses_importar_"+firma):
        try:
            exigir_admin(user)
            guardar_desgloses(client, nuevos)
            limpiar_cache()
            st.success(f"Se importaron {len(nuevos)} registros de desgloses FUDO.")
        except Exception:
            st.error("No se pudieron importar los desgloses. Comprueba que no existan registros conflictivos y vuelve a intentarlo.")

def _importar_horario(user):
    st.caption("Selecciona el Excel FUDO con Evolución de ventas, Medios de pago y Ranking de camareros.")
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
    _render_desgloses(contenido, archivo.name, firma, user)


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
