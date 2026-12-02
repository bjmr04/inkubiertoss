"""Pantalla de Rentabilidad de INKubiertos.

Muestra las ventas reales importadas desde FUDO y calcula costo, utilidad y
margen solo cuando existe producto vinculado, cantidad informada y costo base
válido. Las ventas sin costo se informan aparte y nunca se presentan como
utilidad cero. No se calcula rentabilidad por área ni se inventan eventos.

La rentabilidad por artista usa la fecha de presentación de cada evento
(`fecha_evento`) y las ventas de FUDO de ese mismo día, comparadas con el
promedio de los días sin evento.
"""
from __future__ import annotations

from datetime import timedelta
from html import escape
from typing import Any, Dict, List, Optional

import pandas as pd
import streamlit as st

from core.tiempo import hoy_chile
from core.exceptions import AuthorizationError
from data.catalogos import listar_eventos
from data.errors import ErrorDatos
from data.permisos import ADMINISTRADOR
from data.ventas import resumen_rentabilidad
from ui.feedback import boton_reintentar, cargando, mostrar_error, mostrar_vacio
from ui.format import fmt_cantidad, fmt_clp, fmt_fecha, fmt_fecha_larga, fmt_pct
from ui.layout import metric_grid, page_header, status_badge
from ui.state import go


def _clp(valor: Any) -> str:
    return fmt_clp(valor) if valor is not None else "—"


def _pct(valor: Any) -> str:
    return fmt_pct(valor, 1) if valor is not None else "—"


def _tabla_agrupada(
    filas: List[Dict[str, Any]],
    *,
    etiqueta: str,
) -> str:
    cuerpo = []
    for fila in filas:
        nombre = str(fila.get("categoria" if etiqueta == "Categoría" else etiqueta.lower()) or "—")
        cuerpo.append(
            "<tr>"
            f'<td><span class="ink-product-name">{escape(nombre)}</span>'
            + (
                f'<div class="ink-muted">{escape(str(fila.get("categoria") or ""))}</div>'
                if etiqueta == "Producto" and fila.get("categoria")
                else ""
            )
            + "</td>"
            f'<td class="is-num">{escape(fmt_cantidad(fila.get("registros")))}</td>'
            f'<td class="is-num">{escape(fmt_cantidad(fila.get("cantidad")))}</td>'
            f'<td class="is-num">{escape(_clp(fila.get("ventas")))}</td>'
            f'<td class="is-num">{escape(_clp(fila.get("costo")))}</td>'
            f'<td class="is-num">{escape(_clp(fila.get("utilidad")))}</td>'
            f'<td class="is-num">{escape(_pct(fila.get("margen")))}</td>'
            "</tr>"
        )
    return (
        '<div class="ink-table-wrap">'
        '<table class="ink-table">'
        f"<thead><tr><th>{escape(etiqueta)}</th>"
        "<th class='is-num'>Registros</th>"
        "<th class='is-num'>Cantidad</th>"
        "<th class='is-num'>Ventas</th>"
        "<th class='is-num'>Costo estimado</th>"
        "<th class='is-num'>Utilidad estimada</th>"
        "<th class='is-num'>Margen estimado</th>"
        "</tr></thead>"
        f'<tbody>{"".join(cuerpo)}</tbody>'
        "</table>"
        "</div>"
    )


def _tabla_sin_costo(filas: List[Dict[str, Any]]) -> str:
    cuerpo = []
    for fila in filas:
        cuerpo.append(
            "<tr>"
            f'<td><span class="ink-product-name">'
            f'{escape(str(fila.get("producto") or "—"))}</span></td>'
            f'<td>{escape(str(fila.get("categoria") or "Sin categoría"))}</td>'
            f'<td class="is-num">{escape(fmt_cantidad(fila.get("registros")))}</td>'
            f'<td class="is-num">{escape(_clp(fila.get("monto")))}</td>'
            f'<td>{status_badge("Sin costo", "amber")}</td>'
            f'<td class="ink-muted">{escape(str(fila.get("motivo") or "—"))}</td>'
            "</tr>"
        )
    return (
        '<div class="ink-table-wrap">'
        '<table class="ink-table">'
        "<thead><tr><th>Producto</th><th>Categoría</th>"
        "<th class='is-num'>Registros</th>"
        "<th class='is-num'>Monto informado</th>"
        "<th>Estado</th><th>Motivo</th></tr></thead>"
        f'<tbody>{"".join(cuerpo)}</tbody>'
        "</table>"
        "</div>"
    )


def _tabla_eventos(filas: List[Dict[str, Any]]) -> str:
    cuerpo = []
    for fila in filas:
        cuerpo.append(
            "<tr>"
            f'<td><span class="ink-product-name">'
            f'{escape(str(fila.get("evento") or "Sin evento"))}</span></td>'
            f'<td class="is-num">{escape(fmt_cantidad(fila.get("registros")))}</td>'
            f'<td class="is-num">{escape(_clp(fila.get("ventas")))}</td>'
            f'<td class="is-num">{escape(fmt_cantidad(fila.get("identificadas")))}</td>'
            f'<td class="is-num">{escape(fmt_cantidad(fila.get("pendientes")))}</td>'
            "</tr>"
        )
    return (
        '<div class="ink-table-wrap">'
        '<table class="ink-table">'
        "<thead><tr><th>Evento</th>"
        "<th class='is-num'>Ventas</th>"
        "<th class='is-num'>Monto</th>"
        "<th class='is-num'>Identificadas</th>"
        "<th class='is-num'>Pendientes</th></tr></thead>"
        f'<tbody>{"".join(cuerpo)}</tbody>'
        "</table>"
        "</div>"
    )


def _grafico_barras(datos, etiqueta, valor, horizontal=False):
    import altair as alt
    categoria = alt.X(etiqueta, type="nominal", sort=None, axis=alt.Axis(labelAngle=0, labelLimit=220), title=None)
    medida = alt.Y(valor, type="quantitative", scale=alt.Scale(zero=True), title=None)
    if horizontal:
        categoria = alt.Y(etiqueta, type="nominal", sort=None, title=None)
        medida = alt.X(valor, type="quantitative", scale=alt.Scale(zero=True), title=None)
    grafico = alt.Chart(datos).mark_bar(color="#850021").encode(
        x=medida if horizontal else categoria,
        y=categoria if horizontal else medida,
        tooltip=[alt.Tooltip(etiqueta, type="nominal"), alt.Tooltip(valor, type="quantitative", format=",.0f")],
    ).properties(height=300)
    st.altair_chart(grafico, use_container_width=True)


def _graficos(resumen: Dict[str, Any]) -> None:
    categorias = resumen.get("por_categoria") or []
    ventas_por_nombre = {}
    for filas, campo in (
        (resumen.get("por_producto") or [], "ventas"),
        (resumen.get("sin_costo") or [], "monto"),
    ):
        for fila in filas:
            nombre = str(fila.get("producto") or "Sin nombre")
            ventas_por_nombre[nombre] = ventas_por_nombre.get(nombre, 0.0) + float(fila.get(campo) or 0)
    productos = [
        {"producto": nombre, "ventas": monto}
        for nombre, monto in ventas_por_nombre.items()
    ]

    if not categorias and not productos:
        mostrar_vacio(
            "Aún no hay ventas identificadas para "
            "graficar. Vincula los productos para ver sus ventas."
        )
        return

    col_categoria, col_producto = st.columns(2)
    with col_categoria:
        st.markdown("**Utilidad estimada por categoría**")
        if categorias:
            datos = pd.DataFrame(
                [
                    {
                        "Categoría": str(fila.get("categoria") or "Sin categoría"),
                        "Utilidad estimada": float(fila.get("utilidad") or 0),
                    }
                    for fila in categorias
                ]
            )
            _grafico_barras(datos, "Categoría", "Utilidad estimada")
        else:
            st.caption("Sin ventas con costo para agrupar por categoría.")

    with col_producto:
        st.markdown("**Ventas por producto vinculado**")
        if productos:
            top = sorted(
                productos,
                key=lambda fila: float(fila.get("ventas") or 0),
                reverse=True,
            )[:10]
            datos = pd.DataFrame(
                [
                    {
                        "Producto": str(fila.get("producto") or "Sin nombre"),
                        "Ventas": float(fila.get("ventas") or 0),
                    }
                    for fila in top
                ]
            )
            _grafico_barras(datos, "Producto", "Ventas", horizontal=True)
            st.caption("Hasta 10 productos vinculados con mayores ventas informadas, con o sin costo válido.")
        else:
            st.caption("Sin ventas vinculadas para agrupar por producto.")


ESTADOS_VISITA = {
    "calculado": ("Calculado", "green"),
    "sin_ventas": ("Sin ventas importadas", "amber"),
    "programado": ("Programado", "muted"),
}


def _clp_signo(valor: Any) -> str:
    """Monto con color: verde si gana, rojo si pierde."""
    if valor is None:
        return "—"
    clase = "is-pos" if valor > 0 else "is-neg" if valor < 0 else ""
    signo = "+" if valor > 0 else ""
    return f'<span class="ink-delta {clase}">{escape(signo + fmt_clp(valor))}</span>'


def _tabla_visitas(visitas: List[Dict[str, Any]]) -> str:
    cuerpo = []
    for fila in visitas:
        etiqueta, tono = ESTADOS_VISITA.get(fila.get("estado"), ("—", "muted"))
        notas = []
        if (fila.get("comparte_dia") or 1) > 1:
            notas.append(f"Día compartido con {fila['comparte_dia'] - 1} evento(s) más")
        if fila.get("parcial"):
            notas.append(
                f"{_clp(fila.get('monto_sin_costo'))} sin costo"
            )
        nota_html = (
            f'<div class="ink-muted">{escape(" · ".join(notas))}</div>' if notas else ""
        )
        cuerpo.append(
            "<tr>"
            f'<td class="is-date">{escape(fmt_fecha(fila.get("fecha")))}</td>'
            f'<td><span class="ink-product-name">{escape(str(fila.get("artista")))}</span>'
            f'<div class="ink-muted">{escape(str(fila.get("evento")))}</div>'
            f"{status_badge(etiqueta, tono)}{nota_html}</td>"
            f'<td class="is-num">{escape(_clp(fila.get("ventas")))}</td>'
            f'<td class="is-num">{escape(_clp(fila.get("utilidad_bruta")))}</td>'
            f'<td class="is-num">{escape(_clp(fila.get("costo_artista")))}</td>'
            f'<td class="is-num">{_clp_signo(fila.get("ganancia_dia"))}</td>'
            f'<td class="is-num">{_clp_signo(fila.get("aporte_ventas"))}</td>'
            f'<td class="is-num">{_clp_signo(fila.get("ganancia_vs_normal"))}</td>'
            "</tr>"
        )
    return (
        '<div class="ink-table-wrap">'
        '<table class="ink-table">'
        "<thead><tr><th>Fecha</th><th>Artista · evento</th>"
        "<th class='is-num'>Ventas</th>"
        "<th class='is-num'>Utilidad</th>"
        "<th class='is-num'>Pago artista</th>"
        "<th class='is-num'>Ganancia</th>"
        "<th class='is-num'>Ventas vs. normal</th>"
        "<th class='is-num'>Ganancia vs. normal</th>"
        "</tr></thead>"
        f'<tbody>{"".join(cuerpo)}</tbody>'
        "</table>"
        "</div>"
    )


def _tabla_por_artista(artistas: List[Dict[str, Any]]) -> str:
    cuerpo = []
    for fila in artistas:
        visitas = int(fila.get("visitas") or 0)
        calculadas = int(fila.get("visitas_calculadas") or 0)
        detalle_visitas = (
            f"{calculadas} de {visitas}" if calculadas != visitas else str(visitas)
        )
        cuerpo.append(
            "<tr>"
            f'<td><span class="ink-product-name">{escape(str(fila.get("artista")))}</span>'
            + (
                f'<div class="ink-muted">{escape(fmt_fecha(fila.get("ultima_fecha")))}</div>'
                if fila.get("ultima_fecha")
                else ""
            )
            + "</td>"
            + "<td>"
            + (
                status_badge("Parcial", "amber")
                if fila.get("parcial")
                else status_badge("Completa", "green")
                if fila.get("visitas_calculadas")
                else status_badge("Sin datos", "muted")
            )
            + "</td>"
            f'<td class="is-num">{escape(detalle_visitas)}</td>'
            f'<td class="is-num">{escape(_clp(fila.get("ventas")))}</td>'
            f'<td class="is-num">{_clp_signo(fila.get("aporte_ventas"))}</td>'
            f'<td class="is-num">{escape(_clp(fila.get("costo_artista")))}</td>'
            f'<td class="is-num">{_clp_signo(fila.get("ganancia_dia"))}</td>'
            f'<td class="is-num">{_clp_signo(fila.get("ganancia_vs_normal"))}</td>'
            "</tr>"
        )
    return (
        '<div class="ink-table-wrap">'
        '<table class="ink-table">'
        "<thead><tr><th>Artista</th>"
        "<th title='Parcial: algunas ventas del día no tienen costo estimable'>Datos</th>"
        "<th class='is-num'>Visitas</th>"
        "<th class='is-num'>Ventas</th>"
        "<th class='is-num'>Ventas vs. normal</th>"
        "<th class='is-num'>Pago artista</th>"
        "<th class='is-num'>Ganancia</th>"
        "<th class='is-num'>Ganancia vs. normal</th>"
        "</tr></thead>"
        f'<tbody>{"".join(cuerpo)}</tbody>'
        "</table>"
        "</div>"
    )


def _seccion_artistas(datos: Optional[Dict[str, Any]], filtro_evento: bool) -> None:
    """Rentabilidad de cada visita de artista según las ventas de ese día."""
    st.markdown("### Rentabilidad por artista")

    if filtro_evento or datos is None:
        st.info(
            "La rentabilidad por artista se calcula con todas las ventas del "
            "período. Selecciona «Todos los eventos» para verla."
        )
        return

    if not datos.get("columna_disponible"):
        st.warning(
            "Falta la fecha de presentación en los eventos. Ejecuta la migración "
            "`db/migrations/006_add_fecha_evento.sql` en Supabase y luego registra "
            "la fecha de cada evento en «Artistas y eventos»."
        )
        return

    sin_fecha = int(datos.get("eventos_sin_fecha") or 0)
    if sin_fecha:
        st.caption(
            f"{sin_fecha} evento(s) no tienen fecha de presentación y no se "
            "incluyen. Complétala en «Artistas y eventos»."
        )

    visitas = datos.get("visitas") or []
    if not visitas:
        mostrar_vacio(
            "No hay presentaciones de artistas en el período seleccionado. "
            "Registra la fecha de cada evento en «Artistas y eventos»."
        )
        if st.button("Ir a Artistas y eventos", key="rent_ir_eventos"):
            go("eventos")
        return

    dias_normales = int(datos.get("dias_normales") or 0)
    metric_grid(
        [
            {
                "label": "Presentaciones calculadas",
                "value": fmt_cantidad(datos.get("visitas_calculadas")),
                "hint": f"De {len(visitas)} en el período, con ventas importadas ese día.",
                "tone": "wine",
            },
            {
                "label": "Ganancia del día",
                "value": _clp(datos.get("ganancia_dia_total")),
                "hint": "Utilidad estimada de esos días menos el costo de los artistas.",
                "tone": "green",
            },
            {
                "label": "Ganancia vs. día normal",
                "value": _clp(datos.get("ganancia_vs_normal_total")),
                "hint": "Lo que los artistas dejaron por sobre un día sin evento.",
                "tone": "default",
            },
            {
                "label": "Ventas de un día normal",
                "value": _clp(datos.get("promedio_ventas_dia_normal")),
                "hint": (
                    f"Promedio de {dias_normales} día(s) sin evento del período."
                    if dias_normales
                    else "No hay días sin evento para comparar."
                ),
                "tone": "muted",
            },
        ]
    )

    st.markdown(
        '<div class="ink-data-note">'
        "<b>Ganancia del día</b> = utilidad estimada de las ventas de FUDO de esa "
        "fecha − costo del artista. <b>Ganancia vs. día normal</b> = (utilidad "
        "del día − utilidad promedio de los días sin evento) − costo del artista: "
        "es lo que el artista aporta por sobre un día corriente. La utilidad usa "
        "el costo base actual y solo las ventas con producto vinculado; si un día "
        "tiene muchas ventas sin vincular, la utilidad queda subestimada. Las "
        "ventas después de medianoche se registran con la fecha siguiente."
        "</div>",
        unsafe_allow_html=True,
    )

    por_artista = datos.get("por_artista") or []
    graficables = [fila for fila in por_artista if fila.get("ganancia_dia") is not None]
    if graficables:
        st.markdown("**Ganancia del día por artista**")
        grafico = pd.DataFrame(
            [
                {
                    "Artista": str(fila.get("artista")),
                    "Ganancia del día": float(fila.get("ganancia_dia") or 0),
                }
                for fila in graficables
            ]
        )
        st.bar_chart(
            grafico.set_index("Artista"),
            horizontal=True,
            color="#800020",
            height=max(160, 56 * len(graficables) + 60),
            width="stretch",
        )

    with st.expander("Resumen por artista", expanded=True):
        st.markdown(_tabla_por_artista(por_artista), unsafe_allow_html=True)
        st.caption(
            "«Pago artista» = costo del artista. «Ganancia» = ganancia del día. "
            "«vs. normal» = diferencia frente al promedio de un día sin evento."
        )
        if any(fila.get("parcial") for fila in por_artista):
            st.caption(
                "«Parcial»: parte de las ventas de ese día no tiene producto "
                "vinculado o costo base, así que su utilidad no se pudo estimar "
                "y la ganancia aparece menor. Vincúlalas en «Ventas de FUDO»."
            )
    with st.expander(f"Detalle por presentación ({len(visitas)})", expanded=False):
        st.markdown(_tabla_visitas(visitas), unsafe_allow_html=True)


def _ventas_horarias(desde, hasta):
    """Lee ingresos horarios sin mezclarlos con ventas por producto."""
    from repositories.ventas import VentasFudoRepository

    client = VentasFudoRepository().client
    filas = []
    inicio = 0
    while True:
        consulta = client.table("hecho_venta_resumen_fudo").select(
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


def _tabla_resumen(filas):
    if not filas:
        return ""
    columnas = list(filas[0])
    numericas = set(columnas) - {"Jornada", "Artistas", "Estado"}
    def celda(columna, valor, tag):
        clase = ' class="is-num"' if columna in numericas else ""
        return f"<{tag}{clase}>{escape(str(valor))}</{tag}>"
    cabecera = "".join(celda(c, c, "th") for c in columnas)
    cuerpo = "".join("<tr>" + "".join(celda(c, fila.get(c, "—"), "td") for c in columnas) + "</tr>" for fila in filas)
    return '<div class="ink-table-wrap"><table class="ink-table"><thead><tr>' + cabecera + "</tr></thead><tbody>" + cuerpo + "</tbody></table></div>"


def _artistas_por_jornada(eventos, jornadas, desde=None, hasta=None, conciliadas=None):
    """Compara ingresos observados; no atribuye utilidad sin detalle conciliado."""
    from datetime import date

    conciliadas = conciliadas or {}
    fechas_evento = set()
    visitas = {}
    sin_fecha = 0
    for evento in eventos:
        if not evento.get("fecha_evento"):
            sin_fecha += 1
            continue
        fecha = date.fromisoformat(str(evento["fecha_evento"])[:10])
        fechas_evento.add(fecha)
        if (desde is not None and fecha < desde) or (hasta is not None and fecha > hasta):
            continue
        visitas.setdefault(fecha, []).append(evento)
    normales = [monto for fecha, monto in jornadas.items() if fecha not in fechas_evento]
    promedio = sum(normales) / len(normales) if normales else None
    st.markdown("### Rentabilidad por artista")
    st.caption("Jornada comercial: 06:00 a 05:59 del día siguiente. Solo jornadas con registros horarios importados.")
    if sin_fecha:
        st.warning(f"{sin_fecha} evento(s) sin fecha: podrían afectar la clasificación de jornadas sin evento.")
    metric_grid([
        {"label": "Ventas de una jornada sin evento registrado", "value": _clp(promedio),
         "hint": f"Promedio de {len(normales)} jornada(s) con datos.", "tone": "muted"},
        {"label": "Jornadas con evento y ventas", "value": fmt_cantidad(sum(f in jornadas for f in visitas)),
         "hint": "No equivale a ganancia por artista.", "tone": "wine"},
    ])
    filas = []
    for fecha, grupo in sorted(visitas.items(), reverse=True):
        monto = jornadas.get(fecha)
        pagos = [e.get("costo_artista") for e in grupo]
        from decimal import Decimal
        pago = sum(Decimal(str(p)) for p in pagos) if all(p is not None for p in pagos) else None
        utilidad = conciliadas.get(fecha.isoformat())
        ganancia = utilidad - pago if utilidad is not None and pago is not None else None
        filas.append({
            "Jornada": fmt_fecha(fecha.isoformat()),
            "Artistas": " / ".join(str(e.get("nombre_artista") or "Sin artista") for e in grupo),
            "Ventas jornada": _clp(monto),
            "Diferencia vs. promedio sin evento": _clp(monto - promedio) if monto is not None and promedio is not None else "—",
            "Pago artistas": _clp(pago),
            "Utilidad bruta conciliada": _clp(utilidad),
            "Resultado tras pago artistas": _clp(ganancia),
            "Estado": "Sin ventas registradas" if monto is None else "Conciliado" if ganancia is not None else "Sin conciliación vigente" if utilidad is None else "Pago incompleto",
        })
    if filas:
        st.markdown(_tabla_resumen(filas), unsafe_allow_html=True)
    else:
        st.info("No hay eventos con fecha en el período.")
    st.info("Las ventas corresponden a la jornada completa, no a cada artista. No se reparten entre artistas. El resultado tras pago de artistas solo se calcula con conciliación vigente y pagos informados; no incluye otros gastos ni mide el efecto causal del artista. Los días sin registros no se consideran ventas cero; una jornada importada puede estar incompleta.")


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
            {"Jornada": fecha, "Ingresos ($ CLP)": float(monto)}
            for fecha, monto in sorted(jornadas.items())
        ]).set_index("Jornada")
        st.line_chart(df, use_container_width=True)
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
    st.caption("Comparación descriptiva con jornadas sin evento registrado; no implica causalidad ni atribuye ventas a un artista individual.")
    filas_evento = []
    for fecha, grupo in sorted(grupos.items(), reverse=True):
        ingreso = jornadas.get(fecha)
        filas_evento.append({
            "Jornada": fecha.isoformat(),
            "Artistas": " / ".join(str(e.get("nombre_artista") or "Sin nombre") for e in grupo),
            "Ingresos ($ CLP)": float(ingreso) if ingreso is not None else None,
            "Diferencia frente al promedio sin evento ($ CLP)": float(ingreso - promedio) if ingreso is not None and promedio is not None else None,
        })
    if filas_evento:
        st.dataframe(pd.DataFrame(filas_evento), use_container_width=True, hide_index=True)
    else:
        st.info("No hay eventos registrados en el período.")
    st.info("El resultado económico completo requiere comparar estos ingresos con los costos de movimientos de inventario y otros gastos aplicables. No se utiliza conciliación de ventas por producto.")
