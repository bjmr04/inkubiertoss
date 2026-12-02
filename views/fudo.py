"""Pantalla de Ventas de FUDO.

Tres pestañas: importación guiada con confirmación explícita, vinculación
manual de productos pendientes y consulta de ventas recientes. No muestra
`datos_raw` en las tablas y vincula productos por coincidencia única; no asigna eventos automáticamente.
"""
from __future__ import annotations

import hashlib
import unicodedata
from datetime import date, timedelta
from html import escape
from typing import Any, Dict, List

import pandas as pd
import streamlit as st

from core.tiempo import hoy_chile
from core.exceptions import AuthorizationError
from data.catalogos import listar_eventos
from data.errors import ErrorDatos
from data.fudo import importar_ventas, inspeccionar_archivo, previsualizar_importacion
from data.permisos import ADMINISTRADOR
from data.productos import listar_productos
from data.ventas import listar_ventas, vincular_ventas_por_nombre
from services.fudo_import import CAMPOS_DESTINO, CAMPOS_REQUERIDOS
from ui.feedback import boton_reintentar, cargando, mostrar_error, mostrar_vacio
from ui.format import fmt_cantidad, fmt_clp, fmt_fecha, fmt_fecha_hora
from ui.layout import metric_grid, page_header, status_badge
from ui.state import flash, go, render_flash

SUGERENCIAS = {
    "referencia_venta": ("id venta", "id_venta", "ticket", "folio", "comanda", "referencia"),
    "fecha_venta": ("fecha", "date", "dia"),
    "total_venta": ("total", "monto", "importe", "valor"),
    "cantidad_total": ("cantidad", "qty", "unidades", "unidad"),
    "producto_identificado": (
        "producto",
        "item",
        "articulo",
        "descripcion",
        "detalle",
        "nombre",
    ),
}

ESTADOS_ANALISIS = {
    "valido": ("Válido", "green"),
    "error": ("Error", "red"),
    "duplicado": ("Duplicado", "amber"),
}


def _normalizar(texto: Any) -> str:
    sin_acentos = "".join(
        caracter
        for caracter in unicodedata.normalize("NFKD", str(texto or ""))
        if not unicodedata.combining(caracter)
    )
    return " ".join(sin_acentos.casefold().split())


def _sugerir_columna(
    campo: str,
    columnas: List[str],
    usadas: set[str],
) -> int:
    claves = SUGERENCIAS.get(campo, ())
    candidatas = [col for col in columnas if col not in usadas]
    for columna in candidatas:
        if _normalizar(columna) == _normalizar(CAMPOS_DESTINO[campo]):
            return columnas.index(columna) + 1
    for columna in candidatas:
        normalizada = _normalizar(columna)
        if any(clave in normalizada for clave in claves):
            return columnas.index(columna) + 1
    return 0


def _limpiar_archivo() -> None:
    for clave in (
        "fudo_firma",
        "fudo_archivo",
        "fudo_inspeccion",
        "fudo_analisis",
        "fudo_analisis_firma",
        "fudo_error",
        "fudo_confirmar",
    ):
        st.session_state.pop(clave, None)
    st.session_state["fudo_upload_id"] = int(
        st.session_state.get("fudo_upload_id", 0)
    ) + 1


def _tabla_detalle(filas: List[Dict[str, Any]], *, con_registro: bool = True) -> str:
    cuerpo = []
    for fila in filas:
        registro = (
            f'<td class="is-num">{escape(str(fila.get("registro") or "—"))}</td>'
            if con_registro
            else ""
        )
        cuerpo.append(
            "<tr>"
            f"{registro}"
            f'<td>{escape(str(fila.get("producto") or "—"))}</td>'
            f'<td class="is-date">{escape(str(fila.get("fecha") or "—"))}</td>'
            f'<td>{escape(str(fila.get("detalle") or "—"))}</td>'
            "</tr>"
        )
    cabecera = "<th>Registro</th>" if con_registro else ""
    return (
        '<div class="ink-table-wrap">'
        '<table class="ink-table">'
        f"<thead><tr>{cabecera}<th>Producto</th><th>Fecha</th>"
        "<th>Detalle</th></tr></thead>"
        f'<tbody>{"".join(cuerpo)}</tbody>'
        "</table>"
        "</div>"
    )


def _tabla_analisis(filas: List[Dict[str, Any]]) -> str:
    cuerpo = []
    for fila in filas:
        estado = str(fila.get("estado") or "")
        etiqueta, tono = ESTADOS_ANALISIS.get(estado, ("—", "muted"))
        cantidad = fila.get("cantidad")
        total = fila.get("total")
        cuerpo.append(
            "<tr>"
            f'<td class="is-num">{escape(str(fila.get("registro") or "—"))}</td>'
            f'<td class="is-date">{escape(fmt_fecha(fila.get("fecha")))}</td>'
            f'<td><span class="ink-product-name">'
            f'{escape(str(fila.get("producto") or "—"))}</span></td>'
            f'<td class="is-num">{escape(fmt_cantidad(cantidad) if cantidad is not None else "—")}</td>'
            f'<td class="is-num">{escape(fmt_clp(total) if total is not None else "—")}</td>'
            f"<td>{status_badge(etiqueta, tono)}</td>"
            f'<td class="ink-muted">{escape(str(fila.get("detalle") or "—"))}</td>'
            "</tr>"
        )
    return (
        '<div class="ink-table-wrap">'
        '<table class="ink-table">'
        "<thead><tr><th>Registro</th><th>Fecha</th><th>Producto</th>"
        "<th class='is-num'>Cantidad</th><th class='is-num'>Total</th>"
        "<th>Estado</th><th>Detalle</th></tr></thead>"
        f'<tbody>{"".join(cuerpo)}</tbody>'
        "</table>"
        "</div>"
    )


def _tabla_pendientes(grupos: List[Dict[str, Any]]) -> str:
    cuerpo = []
    for grupo in grupos:
        cuerpo.append(
            "<tr>"
            f'<td><span class="ink-product-name">'
            f'{escape(str(grupo.get("producto") or "—"))}</span></td>'
            f'<td class="is-num">{escape(fmt_cantidad(grupo.get("ventas")))}</td>'
            f'<td class="is-num">{escape(fmt_clp(grupo.get("total")))}</td>'
            f'<td class="is-date">{escape(fmt_fecha(grupo.get("ultima_fecha")))}</td>'
            "</tr>"
        )
    return (
        '<div class="ink-table-wrap">'
        '<table class="ink-table">'
        "<thead><tr><th>Producto informado por FUDO</th>"
        "<th class='is-num'>Ventas pendientes</th>"
        "<th class='is-num'>Total informado</th>"
        "<th>Última venta</th></tr></thead>"
        f'<tbody>{"".join(cuerpo)}</tbody>'
        "</table>"
        "</div>"
    )


def _tabla_ventas(
    filas: List[Dict[str, Any]],
    productos: Dict[int, Dict[str, Any]],
    eventos: Dict[int, str],
) -> str:
    cuerpo = []
    for fila in filas:
        id_producto = fila.get("id_producto_relacionado")
        try:
            id_producto_int = int(id_producto) if id_producto is not None else None
        except (TypeError, ValueError):
            id_producto_int = None
        producto = productos.get(id_producto_int) if id_producto_int else None
        if producto:
            vinculacion = status_badge(
                str(producto.get("nombre_producto") or "Vinculado"), "green"
            )
        else:
            vinculacion = status_badge("Pendiente", "amber")

        id_evento = fila.get("id_evento")
        try:
            id_evento_int = int(id_evento) if id_evento is not None else None
        except (TypeError, ValueError):
            id_evento_int = None
        evento_texto = (
            eventos.get(id_evento_int, f"Evento {id_evento_int}")
            if id_evento_int is not None
            else "Sin evento"
        )

        cantidad = fila.get("cantidad_total")
        cuerpo.append(
            "<tr>"
            f'<td class="is-date">{escape(fmt_fecha(fila.get("fecha_venta")))}</td>'
            f'<td><span class="ink-product-name">'
            f'{escape(str(fila.get("producto_identificado") or "—"))}</span>'
            f'<div class="ink-muted">{escape(str(fila.get("origen_archivo") or "—"))}</div>'
            "</td>"
            f'<td class="is-num">{escape(fmt_cantidad(cantidad) if cantidad is not None else "—")}</td>'
            f'<td class="is-num">{escape(fmt_clp(fila.get("total_venta")))}</td>'
            f"<td>{escape(evento_texto)}</td>"
            f"<td>{vinculacion}</td>"
            f'<td class="is-date">{escape(fmt_fecha_hora(fila.get("fecha_importacion")))}</td>'
            "</tr>"
        )
    return (
        '<div class="ink-table-wrap">'
        '<table class="ink-table">'
        "<thead><tr><th>Fecha</th><th>Producto FUDO</th>"
        "<th class='is-num'>Cantidad</th><th class='is-num'>Total</th>"
        "<th>Evento registrado</th><th>Producto vinculado</th>"
        "<th>Importado</th></tr></thead>"
        f'<tbody>{"".join(cuerpo)}</tbody>'
        "</table>"
        "</div>"
    )


def _mostrar_resultado() -> None:
    resultado = st.session_state.get("fudo_resultado")
    if not resultado:
        return

    st.success(
        "Importación finalizada. Los registros válidos fueron guardados en "
        "la base de datos."
    )
    metric_grid(
        [
            {
                "label": "Importados",
                "value": fmt_cantidad(resultado.get("importados")),
                "hint": "Ventas nuevas guardadas.",
                "tone": "green",
            },
            {
                "label": "Rechazados",
                "value": fmt_cantidad(resultado.get("rechazados")),
                "hint": "Con errores de fecha, monto, cantidad o producto.",
                "tone": "red",
            },
            {
                "label": "Duplicados",
                "value": fmt_cantidad(resultado.get("duplicados")),
                "hint": "Ya existían o repetían datos dentro del archivo.",
                "tone": "amber",
            },
            {
                "label": "Filas vacías",
                "value": fmt_cantidad(resultado.get("filas_vacias")),
                "hint": "No contenían datos y no se consideraron.",
                "tone": "muted",
            },
        ]
    )
    st.caption(
        f"Archivo: {resultado.get('nombre_archivo') or '—'}"
        + (
            f" · Hoja: {resultado.get('hoja')}"
            if resultado.get("hoja")
            else ""
        )
    )

    errores = resultado.get("errores") or []
    if errores:
        st.markdown("**Registros no importados**")
        st.markdown(
            _tabla_detalle(errores[:200]),
            unsafe_allow_html=True,
        )
        if len(errores) > 200:
            st.caption("Se muestran los primeros 200 registros con problemas.")

    advertencias = resultado.get("detalle_advertencias") or []
    if advertencias:
        with st.expander(f"Advertencias ({len(advertencias)})"):
            st.markdown(
                _tabla_detalle(advertencias[:200]),
                unsafe_allow_html=True,
            )

    if st.button("Importar otro archivo", key="fudo_otro"):
        st.session_state.pop("fudo_resultado", None)
        st.rerun()


def _render_resumen_horario(contenido, nombre, user, firma):
    from io import BytesIO
    from decimal import Decimal
    from data.permisos import exigir_admin
    from data.cache import limpiar_cache
    from repositories.ventas import VentasFudoRepository
    from services.fudo_resumen import leer_reporte_resumido, resumir_reporte

    exigir_admin(user)
    st.markdown("### Reporte de ventas por hora detectado")
    st.caption("Se utiliza únicamente la hoja Evolución de ventas. No se crean ventas por producto.")
    try:
        registros = leer_reporte_resumido(BytesIO(contenido))
        if not registros:
            st.warning("El reporte no contiene registros.")
            return
        resumen = resumir_reporte(registros)
        client = VentasFudoRepository().client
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


def _render_importar(user: Dict[str, Any]) -> None:
    _mostrar_resultado()
    if st.session_state.get("fudo_resultado"):
        return

    if st.session_state.get("fudo_archivo"):
        col_nombre, col_quitar = st.columns([4, 1])
        with col_nombre:
            st.markdown(
                '<div class="ink-data-note">'
                "Archivo cargado: "
                f"<strong>{escape(str(st.session_state['fudo_archivo'].get('nombre') or '—'))}</strong>"
                "</div>",
                unsafe_allow_html=True,
            )
        with col_quitar:
            if st.button("Quitar archivo", key="fudo_quitar", width="stretch"):
                _limpiar_archivo()
                st.rerun()

    upload_id = int(st.session_state.get("fudo_upload_id", 0))
    archivo = st.file_uploader(
        "Archivo de ventas por producto",
        type=["csv", "xlsx", "xls"],
        key=f"fudo_upload_{upload_id}",
        max_upload_size=25,
        help="Formatos aceptados: CSV, XLSX y XLS. Tamaño máximo: 25 MB.",
    )

    if archivo is not None:
        contenido = archivo.getvalue()
        firma = hashlib.sha256(contenido).hexdigest() + ":" + archivo.name
        if firma != st.session_state.get("fudo_firma"):
            with st.spinner("Revisando el archivo…"):
                try:
                    inspeccion = inspeccionar_archivo(
                        contenido, archivo.name, usuario=user
                    )
                except (ErrorDatos, AuthorizationError) as exc:
                    st.session_state["fudo_firma"] = firma
                    st.session_state["fudo_error"] = str(
                        getattr(exc, "mensaje", exc)
                    )
                else:
                    st.session_state["fudo_firma"] = firma
                    st.session_state["fudo_archivo"] = {
                        "nombre": archivo.name,
                        "contenido": contenido,
                    }
                    st.session_state["fudo_inspeccion"] = inspeccion
                    st.session_state.pop("fudo_error", None)
                    st.session_state.pop("fudo_analisis", None)
                    st.session_state.pop("fudo_analisis_firma", None)
            st.rerun()

    error_archivo = st.session_state.get("fudo_error")
    if error_archivo:
        st.error(str(error_archivo))
        if st.button("Reintentar lectura", key="fudo_reintentar"):
            st.session_state.pop("fudo_error", None)
            st.session_state.pop("fudo_firma", None)
            st.rerun()
        return

    guardado = st.session_state.get("fudo_archivo")
    inspeccion = st.session_state.get("fudo_inspeccion")
    if not guardado or not inspeccion:
        st.caption(
            "Carga un archivo para revisar sus hojas, columnas y una muestra "
            "antes de importar. Nada se guarda hasta que confirmes."
        )
        return

    contenido = guardado.get("contenido")
    nombre_archivo = str(guardado.get("nombre") or "archivo FUDO")
    firma_corta = str(st.session_state.get("fudo_firma") or "")[:12]

    hojas = list(inspeccion.get("hojas") or [])
    if inspeccion.get("tipo") == "csv":
        hoja = "csv"
        st.caption("Archivo CSV. Se usará como una única tabla.")
    else:
        if not hojas:
            st.error("El archivo Excel no contiene hojas legibles.")
            return
        hoja = st.selectbox(
            "Hoja del archivo",
            hojas,
            key=f"fudo_hoja_{firma_corta}",
        )

    # Un libro horario nunca debe pasar por el mapeo de productos.
    if "Evolución de ventas" in hojas:
        st.error("Este archivo corresponde al reporte horario. Regresa a Gestión de ventas y selecciona Reporte de ventas FUDO.")
        return

    columnas = list(
        (inspeccion.get("columnas_por_hoja") or {}).get(hoja) or []
    )
    columnas = [str(columna) for columna in columnas]
    if not columnas:
        st.error("La hoja seleccionada no tiene columnas para revisar.")
        return

    normalizadas = {_normalizar(c) for c in columnas}
    if {"fecha", "hora", "ventas", "cantidad de ventas"}.issubset(normalizadas):
        st.error("Este es un reporte horario. Utiliza el Excel original con la hoja Evolución de ventas.")
        return

    with st.expander("Vista previa del archivo original", expanded=False):
        muestra = (inspeccion.get("preview") or {}).get(hoja) or []
        if muestra:
            st.dataframe(
                pd.DataFrame(muestra),
                width="stretch",
                hide_index=True,
            )
            st.caption("Se muestran las primeras 10 filas del archivo.")
        else:
            st.caption("La hoja no tiene filas para mostrar.")

    st.markdown("**Mapeo de columnas**")
    st.caption(
        "Relaciona las columnas del archivo con los campos de INKubiertos. "
        "La fecha, el ID de venta, el total, el producto y la cantidad son obligatorios. "
        "La cantidad debe ser mayor que cero."
    )

    usadas: set[str] = set()
    mapeo: Dict[str, str] = {}
    for campo, etiqueta in CAMPOS_DESTINO.items():
        obligatorio = campo in CAMPOS_REQUERIDOS
        opciones = [""] + columnas
        indice = _sugerir_columna(campo, columnas, usadas)
        seleccion = st.selectbox(
            f"{etiqueta}{' *' if obligatorio else ' (opcional)'}",
            opciones,
            index=indice,
            format_func=lambda valor: (
                "— Sin asignar —" if valor == "" else str(valor)
            ),
            key=f"fudo_map_{campo}_{hoja}_{firma_corta}",
        )
        if seleccion:
            mapeo[str(seleccion)] = campo
            usadas.add(str(seleccion))

    faltantes = [
        CAMPOS_DESTINO[campo]
        for campo in CAMPOS_REQUERIDOS
        if campo not in mapeo.values()
    ]
    if faltantes:
        st.info(
            "Falta asignar: " + ", ".join(faltantes) + ". "
            "Completa el mapeo para validar el archivo."
        )

    firma_analisis = (firma_corta, hoja, tuple(sorted(mapeo.items())))
    if st.button(
        "Validar y previsualizar",
        key="fudo_validar",
        type="primary",
        disabled=bool(faltantes),
        width="stretch",
    ):
        try:
            with st.spinner("Validando fechas, montos, cantidades y duplicados…"):
                analisis = previsualizar_importacion(
                    contenido,
                    nombre_archivo,
                    hoja=hoja,
                    mapeo=mapeo,
                    usuario=user,
                )
        except (ErrorDatos, AuthorizationError) as exc:
            mostrar_error(exc, prefijo="No se pudo validar el archivo.")
        else:
            st.session_state["fudo_analisis"] = {
                "total_filas": analisis.get("total_filas"),
                "filas_vacias": analisis.get("filas_vacias"),
                "total_consideradas": analisis.get("total_consideradas"),
                "validos": analisis.get("validos"),
                "con_error": analisis.get("con_error"),
                "duplicados": analisis.get("duplicados"),
                "advertencias": analisis.get("advertencias"),
                "importables": analisis.get("importables"),
                "filas": list(analisis.get("filas") or [])[:300],
                "errores": list(analisis.get("errores") or [])[:300],
                "detalle_advertencias": list(
                    analisis.get("detalle_advertencias") or []
                )[:300],
                "advertencias_generales": list(
                    analisis.get("advertencias_generales") or []
                ),
                "nombre_archivo": analisis.get("nombre_archivo"),
                "hoja": analisis.get("hoja"),
            }
            st.session_state["fudo_analisis_firma"] = firma_analisis
            st.session_state.pop("fudo_confirmar", None)
            st.rerun()

    analisis = st.session_state.get("fudo_analisis")
    if not analisis:
        return
    if st.session_state.get("fudo_analisis_firma") != firma_analisis:
        st.warning(
            "El archivo, la hoja o el mapeo cambiaron. Vuelve a validar antes "
            "de confirmar la importación."
        )
        return

    _render_analisis(user, contenido, nombre_archivo, hoja, mapeo, analisis)


def _render_analisis(
    user: Dict[str, Any],
    contenido: Any,
    nombre_archivo: str,
    hoja: str,
    mapeo: Dict[str, str],
    analisis: Dict[str, Any],
) -> None:
    st.markdown("---")
    metric_grid(
        [
            {
                "label": "Listos para importar",
                "value": fmt_cantidad(analisis.get("importables")),
                "hint": "Registros válidos y no duplicados.",
                "tone": "green",
            },
            {
                "label": "Con errores",
                "value": fmt_cantidad(analisis.get("con_error")),
                "hint": "No se escribirán hasta corregir el archivo.",
                "tone": "red",
            },
            {
                "label": "Duplicados",
                "value": fmt_cantidad(analisis.get("duplicados")),
                "hint": "Ya existían o se repiten en el archivo.",
                "tone": "amber",
            },
            {
                "label": "Advertencias",
                "value": fmt_cantidad(analisis.get("advertencias")),
                "hint": "Se importan, pero pueden no entrar al costo estimado.",
                "tone": "muted",
            },
        ]
    )

    for advertencia in analisis.get("advertencias_generales") or []:
        st.warning(str(advertencia))

    errores = analisis.get("errores") or []
    if errores:
        with st.expander(
            f"Registros con errores o duplicados ({len(errores)})",
            expanded=True,
        ):
            st.markdown(
                _tabla_detalle(errores[:200]),
                unsafe_allow_html=True,
            )
            if len(errores) > 200:
                st.caption("Se muestran los primeros 200 registros.")

    advertencias = analisis.get("detalle_advertencias") or []
    if advertencias:
        with st.expander(f"Advertencias por registro ({len(advertencias)})"):
            st.markdown(
                _tabla_detalle(advertencias[:200]),
                unsafe_allow_html=True,
            )

    filas = analisis.get("filas") or []
    if filas:
        with st.expander(
            f"Previsualización validada ({len(filas)} registros mostrados)",
            expanded=True,
        ):
            st.markdown(_tabla_analisis(filas), unsafe_allow_html=True)

    importables = int(analisis.get("importables") or 0)
    if importables == 0:
        if int(analisis.get("duplicados") or 0) > 0 and not int(analisis.get("con_error") or 0):
            st.info("Todos los registros válidos ya existen. No se agregaron ventas.")
        else:
            st.info(
                "No hay registros válidos para importar. Corrige el archivo o "
                "ajusta el mapeo y vuelve a validar."
            )
        return

    confirmado = st.checkbox(
        f"Confirmo que revisé los {fmt_cantidad(importables)} registros y "
        "quiero importarlos a INKubiertos.",
        key="fudo_confirmar",
    )
    st.caption(
        "Solo se guardarán los registros válidos y no duplicados. Los productos "
        "se vincularán automáticamente si existe una coincidencia única; los demás quedarán pendientes."
    )
    if st.button(
        "Confirmar importación",
        key="fudo_importar",
        type="primary",
        disabled=not confirmado,
        width="stretch",
    ):
        try:
            with st.spinner("Importando ventas…"):
                resultado = importar_ventas(
                    contenido,
                    nombre_archivo,
                    hoja=hoja,
                    mapeo=mapeo,
                    confirmado=True,
                    usuario=user,
                )
        except (ErrorDatos, AuthorizationError) as exc:
            mostrar_error(exc, prefijo="No se pudo completar la importación.")
            return

        st.session_state["fudo_resultado"] = resultado
        _limpiar_archivo()
        st.rerun()


def _agrupar_pendientes(filas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    grupos: Dict[str, Dict[str, Any]] = {}
    for fila in filas:
        nombre = str(fila.get("producto_identificado") or "").strip()
        clave = nombre if nombre else "(Sin nombre de producto)"
        grupo = grupos.setdefault(
            clave,
            {
                "producto": clave,
                "ventas": 0,
                "total": 0.0,
                "ultima_fecha": None,
            },
        )
        grupo["ventas"] += 1
        try:
            grupo["total"] += float(fila.get("total_venta") or 0)
        except (TypeError, ValueError):
            pass
        fecha = fila.get("fecha_venta")
        if fecha and (
            grupo["ultima_fecha"] is None
            or str(fecha) > str(grupo["ultima_fecha"])
        ):
            grupo["ultima_fecha"] = fecha

    lista = list(grupos.values())
    lista.sort(key=lambda grupo: (-grupo["ventas"], grupo["producto"].casefold()))
    return lista


def _render_pendientes(user: Dict[str, Any]) -> None:
    try:
        with cargando("Cargando ventas pendientes…"):
            pendientes = listar_ventas(
                solo_pendientes=True,
                limite=500,
                usuario=user,
            )
            productos = listar_productos(solo_activos=False)
            eventos = {
                int(evento.get("id_evento")): str(
                    evento.get("nombre_evento") or f"Evento {evento.get('id_evento')}"
                )
                for evento in listar_eventos(incluir_inactivos=True)
                if evento.get("id_evento") is not None
            }
    except (ErrorDatos, AuthorizationError) as exc:
        mostrar_error(exc, prefijo="No se pudieron cargar las ventas pendientes.")
        boton_reintentar("fudo_pendientes")
        return

    st.caption(
        "Estas ventas conservan el nombre de producto informado por FUDO. "
        "Los productos sin coincidencia única se vinculan manualmente."
    )

    if not pendientes:
        mostrar_vacio(
            "No hay ventas pendientes de vinculación. Todas las ventas "
            "importadas tienen un producto asignado."
        )
        return

    grupos = _agrupar_pendientes(pendientes)
    st.markdown(
        f'<div class="ink-table-meta"><span>{len(pendientes)} venta(s) '
        f"pendientes en {len(grupos)} producto(s) informado(s)</span></div>",
        unsafe_allow_html=True,
    )
    st.markdown(_tabla_pendientes(grupos), unsafe_allow_html=True)

    if not productos:
        st.warning(
            "No hay productos en el catálogo para vincular. Cuando existan "
            "productos en Administración, podrás relacionar estas ventas."
        )
        return

    st.markdown("---")
    st.markdown("**Vincular ventas pendientes**")
    grupo = st.selectbox(
        "Producto informado por FUDO",
        grupos,
        format_func=lambda item: (
            f"{item['producto']} · {item['ventas']} venta(s)"
        ),
        key="fudo_pendiente_grupo",
    )
    producto = st.selectbox(
        "Producto de INKubiertos",
        productos,
        index=None,
        placeholder="Selecciona el producto que corresponde",
        format_func=lambda item: " · ".join(
            parte
            for parte in (
                str(item.get("nombre_producto") or "Sin nombre"),
                str(item.get("categoria") or ""),
            )
            if parte
        ),
        key="fudo_pendiente_producto",
    )

    if grupo:
        st.caption(
            f"Se vincularán {fmt_cantidad(grupo['ventas'])} venta(s) de "
            f"“{grupo['producto']}”. Solo se modificará la relación con el "
            "producto; se conservan el nombre original, las fechas, los montos "
            "y el respaldo del archivo."
        )

    if st.button(
        "Vincular ventas seleccionadas",
        key="fudo_vincular",
        type="primary",
        disabled=producto is None,
        width="stretch",
    ):
        try:
            with st.spinner("Vinculando ventas…"):
                resultado = vincular_ventas_por_nombre(
                    grupo["producto"],
                    producto.get("id_producto"),
                    usuario=user,
                )
        except (ErrorDatos, AuthorizationError) as exc:
            mostrar_error(exc, prefijo="No se pudo vincular el producto.")
            return

        flash(
            "success",
            f"{fmt_cantidad(resultado['vinculadas'])} venta(s) de "
            f"“{resultado['producto_identificado']}” quedaron vinculadas a "
            f"{resultado['producto']}.",
        )
        st.rerun()

    with st.expander("Ver ventas pendientes una por una"):
        st.markdown(
            _tabla_ventas(pendientes, {}, eventos),
            unsafe_allow_html=True,
        )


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
        client = VentasFudoRepository().client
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


def _render_ventas(user: Dict[str, Any]) -> None:
    hoy = hoy_chile()
    col_desde, col_hasta, col_todo = st.columns([1, 1, 1])
    with col_desde:
        desde = st.date_input(
            "Desde",
            value=hoy - timedelta(days=30),
            format="DD/MM/YYYY",
            key="fudo_desde",
        )
    with col_hasta:
        hasta = st.date_input("Hasta", value=hoy, format="DD/MM/YYYY", key="fudo_hasta")
    with col_todo:
        st.write("")
        todo = st.checkbox(
            "Ver todas las fechas",
            key="fudo_todo",
            help="Ignora el rango de fechas y consulta las ventas más recientes.",
        )

    texto = st.text_input(
        "Buscar por producto informado por FUDO",
        placeholder="Nombre del producto",
        key="fudo_texto",
    )

    if desde > hasta and not todo:
        st.warning("La fecha desde no puede ser posterior a la fecha hasta.")
        return

    try:
        with cargando("Cargando ventas…"):
            filas = listar_ventas(
                desde=None if todo else desde,
                hasta=None if todo else hasta,
                texto=texto,
                limite=200,
                usuario=user,
            )
            productos = {
                int(producto.get("id_producto")): producto
                for producto in listar_productos(solo_activos=False)
                if producto.get("id_producto") is not None
            }
            eventos = {
                int(evento.get("id_evento")): str(
                    evento.get("nombre_evento") or f"Evento {evento.get('id_evento')}"
                )
                for evento in listar_eventos(incluir_inactivos=True)
                if evento.get("id_evento") is not None
            }
    except (ErrorDatos, AuthorizationError) as exc:
        mostrar_error(exc, prefijo="No se pudieron cargar las ventas.")
        boton_reintentar("fudo_ventas")
        return

    if not filas:
        mostrar_vacio(
            "No hay ventas importadas para los filtros seleccionados. "
            "Carga un archivo desde la pestaña Importar."
        )
        return

    st.markdown(
        f'<div class="ink-table-meta"><span>{len(filas)} venta(s)</span>'
        "<span>Sin datos originales sensibles</span></div>",
        unsafe_allow_html=True,
    )
    st.markdown(
        _tabla_ventas(filas, productos, eventos),
        unsafe_allow_html=True,
    )
    exportar = pd.DataFrame([{k: f.get(k) for k in ("fecha_venta", "producto_identificado", "cantidad_total", "total_venta", "id_producto_relacionado")} for f in filas])
    st.download_button("Descargar detalle consultado CSV", exportar.to_csv(index=False).encode("utf-8-sig"),
                       "historial_fudo_detalle.csv", "text/csv", key="hist_detalle_csv")
    if len(filas) >= 200:
        st.caption(
            "Se muestran las 200 ventas más recientes. Acota el rango de "
            "fechas o usa la búsqueda para ver otras."
        )


def _plantilla_ventas():
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Detalle FUDO"
    hoja.append(["Fecha", "ID Venta", "Producto", "Cantidad", "Total Venta"])
    for celda in hoja[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="850021")
    for columna, ancho in zip("ABCDE", [18, 22, 42, 15, 20]):
        hoja.column_dimensions[columna].width = ancho
    for fila in range(2, 502):
        hoja.cell(fila, 1).number_format = "dd/mm/yyyy"
        hoja.cell(fila, 2).number_format = "@"
    hoja.freeze_panes = "A2"
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()


def _importar_horario(user):
    st.caption("Selecciona el Excel original de FUDO con la hoja Evolución de ventas.")
    archivo = st.file_uploader("Reporte horario original FUDO", type=["xlsx", "xls"],
                               key="gestion_horario_upload", max_upload_size=25)
    if archivo is None:
        return
    contenido = archivo.getvalue()
    try:
        inspeccion = inspeccionar_archivo(contenido, archivo.name, usuario=user)
    except (ErrorDatos, AuthorizationError) as exc:
        st.error(str(getattr(exc, "mensaje", exc)))
        return
    if "Evolución de ventas" not in (inspeccion.get("hojas") or []):
        st.error("Este archivo no contiene la hoja Evolución de ventas. Si es un detalle de productos, utiliza Ventas por producto.")
        return
    firma = hashlib.sha256(contenido).hexdigest()[:12]
    _render_resumen_horario(contenido, archivo.name, user, firma)


def _render_conciliacion() -> None:
    import json
    from collections import defaultdict
    from decimal import Decimal
    from io import BytesIO
    from repositories.ventas import VentasFudoRepository

    st.subheader("Conciliación de reportes")
    st.caption("Comparación por jornada comercial (06:00 a 05:59 del día siguiente). La fecha del detalle representa la jornada comercial.")
    c1, c2, c3 = st.columns(3)
    todo = c3.checkbox("Todo el período", value=True, key="conc_todo")
    desde = c1.date_input("Desde", hoy_chile() - timedelta(days=30), format="DD/MM/YYYY", key="conc_desde", disabled=todo)
    hasta = c2.date_input("Hasta", hoy_chile(), format="DD/MM/YYYY", key="conc_hasta", disabled=todo)
    if not todo and desde > hasta:
        st.warning("El rango de fechas no es válido.")
        return
    from services.conciliacion import consultar_conciliacion
    try:
        client, h, d, pendientes, sin_costo, costos, firmas, confirmaciones = consultar_conciliacion(None if todo else desde, None if todo else hasta)
    except Exception:
        st.error("No se pudieron consultar los reportes o las confirmaciones. Verifica la conexión y permisos.")
        return
    if not h and not d:
        st.info("No hay reportes para el período seleccionado.")
        return
    datos = []
    for fecha in sorted(h.keys() | d.keys()):
        a, b = h.get(fecha), d.get(fecha)
        estado = ("Sin reporte FUDO" if a is None else "Sin detalle" if b is None
                  else "Montos coincidentes" if a == b else "Diferencia de montos")
        if fecha in confirmaciones and confirmaciones[fecha] != firmas[fecha]:
            estado = "Requiere nueva revisión"
        elif a is not None and b is not None and a == b:
            estado = ("Datos incompletos" if pendientes[fecha] or sin_costo[fecha] else "Conciliado" if confirmaciones.get(fecha) == firmas[fecha] else "Pendiente de confirmación")
        datos.append({"Jornada": fecha, "Ingresos FUDO": a, "Ventas por producto": b,
                      "Diferencia FUDO - detalle": a-b if a is not None and b is not None else None,
                      "Proporción detalle (%)": round(b/a*100, 2) if a is not None and a > 0 and b is not None else None,
                      "Pendientes de vincular": pendientes[fecha], "Sin costo estimable": sin_costo[fecha], "Estado": estado})
    metric_grid([
        {"label": "Ingresos FUDO", "value": fmt_clp(sum(h.values())) if h else "—", "tone": "wine"},
        {"label": "Ventas por producto", "value": fmt_clp(sum(d.values())) if d else "—", "tone": "muted"},
        {"label": "Jornadas con ambos reportes", "value": fmt_cantidad(len(h.keys() & d.keys())), "tone": "green"},
        {"label": "Jornadas con montos coincidentes", "value": fmt_cantidad(sum(h[k] == d[k] for k in h.keys() & d.keys())), "tone": "muted"},
    ])
    st.info("La coincidencia de montos no acredita que sean las mismas operaciones. No se suman las fuentes ni se habilita automáticamente la rentabilidad global o por artista. Una fecha sin registros no equivale a ventas cero.")
    df = pd.DataFrame(datos)
    for campo in ("Ingresos FUDO", "Ventas por producto", "Diferencia FUDO - detalle", "Proporción detalle (%)"):
        df[campo] = pd.to_numeric(df[campo], errors="coerce")
    estados = st.multiselect(
        "Filtrar estado",
        ["Diferencia de montos", "Pendiente de confirmación", "Conciliado", "Requiere nueva revisión", "Datos incompletos", "Sin detalle", "Sin reporte FUDO"],
        key="conc_estados", placeholder="Seleccionar estados",
    )
    visible = df[df["Estado"].isin(estados)] if estados else df
    if visible.empty:
        st.info("No hay jornadas para los estados seleccionados.")
    else:
        cuerpo = []
        for fila in visible.to_dict("records"):
            valores = [fmt_fecha(fila["Jornada"])]
            for campo in ("Ingresos FUDO", "Ventas por producto", "Diferencia FUDO - detalle"):
                valores.append("—" if pd.isna(fila[campo]) else fmt_clp(fila[campo]))
            proporcion = fila["Proporción detalle (%)"]
            valores.append("—" if pd.isna(proporcion) else f"{proporcion:.2f}".replace(".", ",") + "%")
            valores.extend(fmt_cantidad(fila[campo]) for campo in ("Pendientes de vincular", "Sin costo estimable"))
            valores.append(fila["Estado"])
            cuerpo.append("<tr>" + "".join(
                f'<td class="{"is-num" if 1 <= i <= 6 else ""}">{escape(str(valor))}</td>'
                for i, valor in enumerate(valores)
            ) + "</tr>")
        cabecera = "".join(f"<th>{escape(str(campo))}</th>" for campo in visible.columns)
        st.markdown(
            '<div class="ink-table-wrap"><table class="ink-table">'
            f'<thead><tr>{cabecera}</tr></thead><tbody>{"".join(cuerpo)}</tbody></table></div>',
            unsafe_allow_html=True,
        )
    st.markdown("### Confirmar conciliación")
    elegibles = [k for k in sorted(h.keys() & d.keys()) if h[k] == d[k] and not pendientes[k] and not sin_costo[k] and confirmaciones.get(k) != firmas[k]]
    if not elegibles:
        st.info("No hay jornadas pendientes que cumplan las condiciones de confirmación.")
    else:
        fecha = st.selectbox("Jornada a confirmar", elegibles, format_func=fmt_fecha, key="conc_confirmar_fecha")
        revisado = st.checkbox("Verifiqué que ambos reportes corresponden a la jornada completa y a las mismas ventas.", key="conc_revisado_" + fecha + firmas[fecha])
        observaciones = st.text_area("Observaciones (opcional)", key="conc_observaciones")
        if st.button("Confirmar conciliación", disabled=not revisado, key="conc_confirmar"):
            usuario = st.session_state.get("user") or {}
            responsable = usuario.get("rut_usuario")
            if usuario.get("rol") != ADMINISTRADOR or not responsable:
                st.error("No se pudo identificar al administrador.")
            else:
                try:
                    client.table("hecho_conciliacion_ventas").insert({"fecha_jornada": fecha, "ingresos_fudo": str(h[fecha]), "ingresos_detalle": str(d[fecha]), "costo_estimado": str(costos[fecha]), "huella_registros": firmas[fecha], "confirmado_por": str(responsable), "observaciones": observaciones}).execute()
                except Exception:
                    st.error("No se pudo guardar la confirmación.")
                else:
                    st.rerun()
    salida = BytesIO()
    visible.to_excel(salida, index=False, sheet_name="Conciliacion", engine="openpyxl")
    st.download_button("Descargar conciliación Excel", salida.getvalue(), "Conciliacion_INKubiertos.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="conc_excel")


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
