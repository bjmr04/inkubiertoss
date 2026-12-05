"""Administración del catálogo de productos de INKubiertos.

Permite listar, buscar, filtrar, registrar, editar y activar/desactivar
productos. El stock no se almacena ni se modifica desde esta pantalla: se
calcula desde los movimientos de inventario.
"""
from __future__ import annotations

import unicodedata
from io import BytesIO
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.workbook.defined_name import DefinedName
from html import escape
from typing import Any, Dict, List, Optional

import streamlit as st

from core.exceptions import AuthorizationError, ValidationError
from data.errors import ErrorDatos
from data.permisos import ADMINISTRADOR
from data.productos import (
    cambiar_estado_producto,
    listar_productos_admin,
    modificar_producto,
    registrar_producto,
)
from services.productos import validar_clasificacion_producto
from ui.feedback import boton_reintentar, cargando, mostrar_error, mostrar_vacio
from ui.format import fmt_cantidad, fmt_clp
from ui.layout import metric_grid, page_header, status_badge
from ui.state import flash, render_flash

TODOS = "Todos"
TODAS = "Todas"
SIN_CATEGORIA = "Sin categoría"
ESTADOS = [TODOS, "Activos", "Inactivos"]


def _normalizar(texto: Any) -> str:
    """Minúsculas, sin tildes y sin espacios sobrantes."""
    valor = unicodedata.normalize("NFKD", str(texto or ""))
    return "".join(
        caracter for caracter in valor if not unicodedata.combining(caracter)
    ).strip().casefold()


def _categoria(fila: Dict[str, Any]) -> str:
    return str(fila.get("categoria") or "").strip() or SIN_CATEGORIA


def _orden(fila: Dict[str, Any]) -> tuple:
    return (
        0 if fila.get("activo") else 1,
        str(fila.get("nombre_producto") or "").casefold(),
    )


def _categorias(productos: List[Dict[str, Any]]) -> List[str]:
    """Opciones únicas; diferencias de tildes/capitalización no duplican."""
    unicas: Dict[str, str] = {}
    for fila in productos:
        valor = _categoria(fila)
        if valor == SIN_CATEGORIA:
            continue
        clave = _normalizar(valor)
        unicas.setdefault(clave, valor.title() if valor == valor.lower() else valor)
    return sorted(unicas.values(), key=_normalizar)


def _unidades(productos: List[Dict[str, Any]]) -> List[str]:
    """Unidades existentes y opciones comunes, sin duplicados por escritura."""
    comunes = ["Unidad", "kg", "L"]
    unicas = {_normalizar(valor): valor for valor in comunes}
    equivalencias = {
        "unidades": "Unidad", "un": "Unidad",
        "kilogramo": "kg", "kilogramos": "kg",
        "kilo": "kg", "kilos": "kg", "litro": "L", "litros": "L",
        "lt": "L", "lts": "L",
    }
    for fila in productos:
        valor = " ".join(str(fila.get("unidad_medida") or "").split())
        if not valor:
            continue
        canonica = equivalencias.get(_normalizar(valor), valor)
        unicas.setdefault(_normalizar(canonica), canonica)
    return sorted(unicas.values(), key=_normalizar)


def filtrar_productos(
    productos: List[Dict[str, Any]],
    *,
    texto: str = "",
    categoria: str = TODAS,
    estado: str = TODOS,
) -> List[Dict[str, Any]]:
    """Aplica búsqueda por nombre/categoría/unidad y filtros de catálogo."""
    termino = _normalizar(texto)
    categoria_normalizada = _normalizar(categoria)
    resultado = []

    for fila in productos:
        if categoria != TODAS and _normalizar(_categoria(fila)) != categoria_normalizada:
            continue
        if estado == "Activos" and not fila.get("activo"):
            continue
        if estado == "Inactivos" and fila.get("activo"):
            continue
        if termino:
            campos = (
                _normalizar(fila.get("nombre_producto")),
                _normalizar(_categoria(fila)),
                _normalizar(fila.get("unidad_medida")),
            )
            if not any(termino in campo for campo in campos):
                continue
        resultado.append(fila)

    return sorted(resultado, key=_orden)


def _numero(valor: Any) -> float:
    try:
        return float(valor)
    except (TypeError, ValueError):
        return 0.0


def _metricas(productos: List[Dict[str, Any]]) -> None:
    total = len(productos)
    activos = sum(1 for fila in productos if fila.get("activo"))
    inactivos = total - activos
    categorias = len({_normalizar(_categoria(fila)) for fila in productos} - {_normalizar(SIN_CATEGORIA)})

    metric_grid(
        [
            {
                "label": "Productos",
                "value": total,
                "hint": "Registros del catálogo, activos e inactivos.",
                "tone": "default",
            },
            {
                "label": "Activos",
                "value": activos,
                "hint": "Disponibles en Inventario y Movimientos.",
                "tone": "green",
            },
            {
                "label": "Inactivos",
                "value": inactivos,
                "hint": "Ocultos para nuevas operaciones, con historial intacto.",
                "tone": "amber",
            },
            {
                "label": "Categorías",
                "value": categorias,
                "hint": "Categorías distintas con al menos un producto.",
                "tone": "wine",
            },
        ]
    )


def _tabla_productos(productos: List[Dict[str, Any]]) -> str:
    cuerpo = []
    for fila in productos:
        activo = bool(fila.get("activo"))
        estado = status_badge("Activo" if activo else "Inactivo", "green" if activo else "muted")
        costo = fila.get("costo_base")
        costo_texto = "—" if costo is None else fmt_clp(costo)
        cuerpo.append(
            "<tr>"
            f'<td><span class="ink-product-name">'
            f'{escape(str(fila.get("nombre_producto") or "Sin nombre"))}</span></td>'
            f"<td>{escape(_categoria(fila))}</td>"
            f"<td>{escape(str(fila.get('unidad_medida') or '—'))}</td>"
            f'<td class="is-num">{escape(costo_texto)}</td>'
            f'<td class="is-num">{escape(fmt_cantidad(fila.get("stock_minimo")))}</td>'
            f'<td class="is-num">{escape(fmt_cantidad(fila.get("stock_maximo")))}</td>'
            f"<td>{estado}</td>"
            "</tr>"
        )

    return (
        '<div class="ink-table-wrap">'
        '<table class="ink-table">'
        "<thead><tr>"
        "<th>Producto</th><th>Categoría</th><th>Unidad</th>"
        "<th class='is-num'>Costo base</th>"
        "<th class='is-num'>Stock mínimo</th><th class='is-num'>Stock máximo</th>"
        "<th>Estado</th>"
        "</tr></thead>"
        f'<tbody>{"".join(cuerpo)}</tbody>'
        "</table>"
        "</div>"
    )


def _formulario_producto(
    producto: Optional[Dict[str, Any]],
    usuario: Dict[str, Any],
    *,
    editar: bool,
) -> None:
    identificador = int(producto["id_producto"]) if producto else "nuevo"
    clave = f"prod_form_{'editar' if editar else 'nuevo'}_{identificador}"

    with st.container():
        col_izquierda, col_derecha = st.columns(2, gap="large")
        with col_izquierda:
            nombre = st.text_input(
                "Nombre del producto",
                value=str(producto.get("nombre_producto") or "") if producto else "",
                max_chars=150,
                key=f"{clave}_nombre",
                help="Obligatorio, entre 2 y 150 caracteres.",
            )
            existentes = _categorias(listar_productos_admin(usuario=usuario))
            anterior = str(producto.get("categoria") or "").strip() if producto else ""
            opciones = existentes + ["+ Crear nueva categoría"]
            valor_inicial = next(
                (op for op in existentes if _normalizar(op) == _normalizar(anterior)),
                "+ Crear nueva categoría" if anterior else None,
            )
            seleccion = st.selectbox(
                "Categoría",
                opciones,
                index=opciones.index(valor_inicial) if valor_inicial else None,
                placeholder="Selecciona o crea una categoría",
                key=f"{clave}_categoria_opcion",
                help="Selecciona una existente para evitar categorías duplicadas.",
            )
            if seleccion == "+ Crear nueva categoría":
                categoria = st.text_input(
                    "Nombre de nueva categoría",
                    value=anterior if valor_inicial == "+ Crear nueva categoría" else "",
                    max_chars=100,
                    key=f"{clave}_categoria_nueva",
                )
            else:
                categoria = seleccion or ""
            unidades = _unidades(listar_productos_admin(usuario=usuario))
            unidad_anterior = str(producto.get("unidad_medida") or "").strip() if producto else ""
            opciones_unidad = unidades + ["+ Crear nueva unidad"]
            unidad_inicial = next(
                (op for op in unidades if _normalizar(op) == _normalizar(unidad_anterior)),
                "+ Crear nueva unidad" if unidad_anterior else None,
            )
            seleccion_unidad = st.selectbox(
                "Unidad de medida",
                opciones_unidad,
                index=opciones_unidad.index(unidad_inicial) if unidad_inicial else None,
                placeholder="Selecciona o crea una unidad",
                key=f"{clave}_unidad_opcion",
                help="Selecciona una unidad existente o crea una nueva. No se convierten cantidades automáticamente.",
            )
            if seleccion_unidad == "+ Crear nueva unidad":
                unidad = st.text_input(
                    "Nombre de nueva unidad",
                    value=unidad_anterior if unidad_inicial == "+ Crear nueva unidad" else "",
                    max_chars=50,
                    key=f"{clave}_unidad_nueva",
                )
            else:
                unidad = seleccion_unidad or ""
        with col_derecha:
            costo = st.number_input(
                "Costo base (CLP)",
                min_value=0.0,
                step=100.0,
                format="%.2f",
                value=_numero(producto.get("costo_base")) if producto else 0.0,
                key=f"{clave}_costo",
                help="Costo estimado por unidad. No modifica ventas históricas.",
            )
            minimo = st.number_input(
                "Stock mínimo",
                min_value=0.0,
                step=1.0,
                format="%.2f",
                value=_numero(producto.get("stock_minimo")) if producto else 0.0,
                key=f"{clave}_minimo",
                help="Umbral para las alertas de stock.",
            )
            maximo = st.number_input(
                "Stock máximo",
                min_value=0.0,
                step=1.0,
                format="%.2f",
                value=_numero(producto.get("stock_maximo")) if producto else 0.0,
                key=f"{clave}_maximo",
                help="0 significa sin máximo configurado.",
            )

        if editar:
            st.caption(
                "El stock actual no se edita aquí: se calcula desde los movimientos "
                "de Inventario."
            )

        enviado = st.button(
            "Guardar cambios" if editar else "Registrar producto",
            type="primary",
            width="stretch",
        )

    if not enviado:
        return

    try:
        validar_clasificacion_producto(categoria, unidad)
    except ValidationError as exc:
        st.error(str(exc))
        return

    datos = {
        "nombre_producto": nombre,
        "categoria": categoria,
        "unidad_medida": unidad,
        "costo_base": costo,
        "stock_minimo": minimo,
        "stock_maximo": maximo,
    }

    try:
        with cargando("Guardando producto…"):
            if editar and producto:
                modificar_producto(
                    int(producto["id_producto"]), datos, usuario=usuario
                )
                mensaje = f"El producto «{nombre.strip()}» quedó actualizado."
            else:
                registrar_producto(datos, usuario=usuario)
                mensaje = f"El producto «{nombre.strip()}» quedó registrado."
    except (ErrorDatos, AuthorizationError) as exc:
        mostrar_error(exc, prefijo="No se pudo guardar el producto.")
        return
    except Exception:
        st.error("No se pudo guardar el producto. Intenta nuevamente.")
        return

    flash("success", mensaje)
    st.rerun()


def _panel_edicion(productos: List[Dict[str, Any]], usuario: Dict[str, Any]) -> None:
    seleccionado = st.selectbox(
        "Producto a editar",
        productos,
        format_func=lambda fila: (
            f"{fila.get('nombre_producto') or 'Sin nombre'} · "
            f"{_categoria(fila)} · "
            f"{'Activo' if fila.get('activo') else 'Inactivo'}"
        ),
        key="prod_editar_producto",
    )
    if not seleccionado:
        return
    _formulario_producto(seleccionado, usuario, editar=True)


def _panel_estado(productos: List[Dict[str, Any]], usuario: Dict[str, Any]) -> None:
    st.caption(
        "Activar o desactivar no elimina el producto ni su historial de "
        "movimientos. Un producto inactivo deja de aparecer en Inventario y en "
        "los selectores de Movimientos."
    )
    seleccionado = st.selectbox(
        "Producto",
        productos,
        format_func=lambda fila: (
            f"{fila.get('nombre_producto') or 'Sin nombre'} · "
            f"{'Activo' if fila.get('activo') else 'Inactivo'}"
        ),
        key="prod_estado_producto",
    )
    if not seleccionado:
        return

    identificador = int(seleccionado["id_producto"])
    nombre = str(seleccionado.get("nombre_producto") or "el producto")
    activo = bool(seleccionado.get("activo"))
    accion = "desactivar" if activo else "activar"

    confirmar = st.checkbox(
        f"Confirmo que quiero {accion} «{nombre}».",
        key=f"prod_confirmar_{accion}_{identificador}",
    )
    if st.button(
        "Desactivar producto" if activo else "Activar producto",
        key=f"prod_boton_{accion}_{identificador}",
        type="primary",
        disabled=not confirmar,
        width="stretch",
    ):
        try:
            with cargando(f"Procesando «{nombre}»…"):
                cambiar_estado_producto(
                    identificador, not activo, usuario=usuario
                )
        except (ErrorDatos, AuthorizationError) as exc:
            mostrar_error(exc, prefijo=f"No se pudo {accion} el producto.")
            return
        except Exception:
            st.error(f"No se pudo {accion} el producto. Intenta nuevamente.")
            return

        flash(
            "success",
            f"El producto «{nombre}» quedó {'activo' if not activo else 'inactivo'}.",
        )
        st.rerun()



def _plantilla_productos(existentes: List[Dict[str, Any]]) -> bytes:
    libro = Workbook()
    hoja = libro.active
    hoja.title = "Productos"
    catalogos = libro.create_sheet("Catálogos")
    instrucciones = libro.create_sheet("Instrucciones")

    titulos = ["Nombre del producto", "Categoría", "Unidad de medida", "Costo base (CLP)", "Stock mínimo", "Stock máximo"]
    hoja.append(titulos)
    hoja.freeze_panes = "A2"
    hoja.sheet_view.showGridLines = True
    for columna, ancho in {"A": 37, "B": 28, "C": 23, "D": 23, "E": 19, "F": 19}.items():
        hoja.column_dimensions[columna].width = ancho

    categorias = _categorias(existentes)
    unidades = _unidades(existentes)
    catalogos["A1"] = "Categoría"
    catalogos["C1"] = "Unidad de medida"
    catalogos.column_dimensions["A"].width = 32
    catalogos.column_dimensions["B"].width = 8
    catalogos.column_dimensions["C"].width = 8
    catalogos.column_dimensions["C"].width = 28
    catalogos.sheet_view.showGridLines = True
    for numero, valor in enumerate(categorias, 2):
        catalogos.cell(numero, 1, valor)
    for numero, valor in enumerate(unidades, 2):
        catalogos.cell(numero, 3, valor)

    # Nombres definidos: las validaciones entre hojas funcionan en Excel.
    if categorias:
        libro.defined_names.add(DefinedName("CategoriasProducto", attr_text=f"'Catálogos'!$A$2:$A${len(categorias)+1}"))
        validacion = DataValidation(type="list", formula1="CategoriasProducto", allow_blank=False)
        validacion.error = "Selecciona una categoría de la lista."
        validacion.errorTitle = "Categoría no válida"
        validacion.showErrorMessage = True
        validacion.errorStyle = "stop"
        hoja.add_data_validation(validacion)
        validacion.add("B2:B501")
    if unidades:
        libro.defined_names.add(DefinedName("UnidadesProducto", attr_text=f"'Catálogos'!$C$2:$C${len(unidades)+1}"))
        validacion = DataValidation(type="list", formula1="UnidadesProducto", allow_blank=False)
        validacion.error = "Selecciona una unidad de la lista."
        validacion.errorTitle = "Unidad no válida"
        validacion.showErrorMessage = True
        validacion.errorStyle = "stop"
        hoja.add_data_validation(validacion)
        validacion.add("C2:C501")

    for letra in ("D", "E", "F"):
        validacion = DataValidation(type="decimal", operator="greaterThanOrEqual", formula1="0", allow_blank=True)
        validacion.showErrorMessage = True
        validacion.error = "Ingresa un número igual o mayor que cero."
        hoja.add_data_validation(validacion)
        validacion.add(f"{letra}2:{letra}501")
    for fila in range(2, 502):
        hoja.cell(fila, 4).number_format = '#,##0.00'
        hoja.cell(fila, 5).number_format = '#,##0.00'
        hoja.cell(fila, 6).number_format = '#,##0.00'

    instrucciones.column_dimensions["A"].width = 30
    instrucciones.column_dimensions["B"].width = 100
    instrucciones.append(["Campo", "Instrucción"])
    filas = [
        ("Nombre del producto", "Obligatorio. Escribe un nombre nuevo, no repetido en el catálogo."),
        ("Categoría", "Obligatoria. Selecciona una categoría del desplegable. Las opciones están en la hoja Catálogos."),
        ("Unidad de medida", "Selecciona una unidad del desplegable. Las opciones están en la hoja Catálogos."),
        ("Costo base (CLP)", "Costo por unidad en pesos chilenos. Usa un número igual o mayor que cero."),
        ("Stock mínimo", "Umbral para alertas. Puede ser cero."),
        ("Stock máximo", "Máximo de referencia. Cero significa sin máximo configurado."),
        ("Importación", "Completa una fila por producto. No cambies los encabezados ni agregues productos duplicados."),
        ("Nuevas categorías o unidades", "Si necesitas una opción nueva, créala primero en el formulario Productos de la aplicación y descarga otra plantilla."),
        ("Existencias", "Importar productos no crea stock: las existencias se registran en Movimientos."),
    ]
    for fila in filas:
        instrucciones.append(fila)
    instrucciones.freeze_panes = "A2"
    instrucciones.sheet_view.showGridLines = True

    vino = "800020"
    for ws, columnas in ((hoja, 6), (catalogos, 4), (instrucciones, 2)):
        for celda in ws[1][:columnas]:
            if celda.value is not None:
                celda.fill = PatternFill("solid", fgColor=vino)
                celda.font = Font(bold=True, color="FFFFFF")
                celda.alignment = Alignment(vertical="center")
        ws.row_dimensions[1].height = 25

    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()

def _importar_productos_excel(usuario: Dict[str, Any], existentes: List[Dict[str, Any]]) -> None:
    st.markdown("**Importar productos desde Excel**")
    with st.expander("Carga masiva de productos", expanded=False):
        st.caption("Crea productos nuevos, sin modificar los existentes ni generar stock. Revisa la vista previa antes de confirmar.")
        st.download_button("Descargar plantilla de productos", _plantilla_productos(existentes), "plantilla_productos.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        archivo = st.file_uploader("Archivo Excel de productos", type=["xlsx"], key="prod_importar_excel")
        if archivo is None:
            return
        try:
            libro = load_workbook(BytesIO(archivo.getvalue()), read_only=True, data_only=True)
            hoja = libro["Productos"] if "Productos" in libro.sheetnames else libro.active
            encabezados = [str(c.value or "").strip().casefold() for c in next(hoja.iter_rows(min_row=1, max_row=1))]
            esperados = ["nombre del producto", "categoría", "unidad de medida", "costo base (clp)", "stock mínimo", "stock máximo"]
            if encabezados[:6] != esperados:
                st.error("Las columnas no coinciden con la plantilla. Descarga la plantilla actual.")
                libro.close()
                return
            nombres = {_normalizar(f.get("nombre_producto")) for f in existentes}
            nuevos = set()
            registros = []
            errores = []
            for numero, celdas in enumerate(hoja.iter_rows(min_row=2, values_only=True), start=2):
                valores = list(celdas[:6])
                if not any(v is not None and str(v).strip() for v in valores):
                    continue
                nombre = str(valores[0] or "").strip()
                categoria = str(valores[1] or "").strip()
                unidad = str(valores[2] or "").strip()
                try:
                    if len(nombre) < 2 or len(nombre) > 150:
                        raise ValueError("Nombre inválido")
                    validar_clasificacion_producto(categoria, unidad)
                    if _normalizar(nombre) in nombres or _normalizar(nombre) in nuevos:
                        raise ValueError("Producto duplicado en catálogo o archivo")
                    numeros = [float(v) if v is not None and str(v).strip() else 0.0 for v in valores[3:6]]
                    if any(not __import__("math").isfinite(v) or v < 0 for v in numeros):
                        raise ValueError("Costos y stock deben ser números no negativos")
                    if numeros[2] and numeros[2] < numeros[1]:
                        raise ValueError("Stock máximo menor que el mínimo")
                    nuevos.add(_normalizar(nombre))
                    registros.append({"nombre_producto": nombre, "categoria": categoria, "unidad_medida": unidad, "costo_base": numeros[0], "stock_minimo": numeros[1], "stock_maximo": numeros[2]})
                except (ValidationError, ValueError, TypeError) as exc:
                    errores.append(f"Fila {numero}: {exc}")
            libro.close()
        except Exception:
            st.error("No se pudo leer el archivo Excel. Comprueba que sea un archivo .xlsx válido.")
            return
        st.write(f"Productos listos: **{len(registros)}** · Errores: **{len(errores)}**")
        if errores:
            st.error("Corrige los errores antes de importar: " + "; ".join(errores[:15]))
            return
        if not registros:
            st.info("No hay productos nuevos para importar.")
            return
        st.dataframe(registros, use_container_width=True, hide_index=True)
        confirmar = st.checkbox("Confirmo que revisé los productos y quiero crearlos.", key="prod_importar_confirmar")
        if st.button("Confirmar importación de productos", type="primary", disabled=not confirmar, key="prod_importar_guardar"):
            creados = 0
            try:
                for datos in registros:
                    registrar_producto(datos, usuario=usuario)
                    creados += 1
            except Exception:
                st.error(f"Se crearon {creados} productos antes de encontrar un error. Revisa el catálogo antes de reintentar; no se duplicarán productos existentes.")
                return
            flash("success", f"Se importaron {creados} productos correctamente.")
            st.rerun()


def render_productos() -> None:
    """Renderiza la administración del catálogo para un administrador."""
    usuario = st.session_state.get("user") or {}
    if usuario.get("rol") != ADMINISTRADOR:
        st.error("No tienes permisos para acceder a esta sección.")
        st.stop()

    page_header("Productos", "Administración del catálogo de productos")
    render_flash()
    st.markdown(
        '<div class="ink-scope">Administración · catálogo de productos</div>',
        unsafe_allow_html=True,
    )
    st.caption(
        "El catálogo es global. El stock se calcula desde los movimientos de "
        "Inventario y no se crea al registrar un producto."
    )

    try:
        with cargando("Cargando productos…"):
            productos = listar_productos_admin(usuario=usuario)
    except (ErrorDatos, AuthorizationError) as exc:
        mostrar_error(exc, prefijo="No se pudieron cargar los productos.")
        boton_reintentar("productos")
        return

    productos = sorted(productos, key=_orden)

    if productos:
        _metricas(productos)

        col_buscar, col_categoria, col_estado = st.columns(
            [2.2, 1.3, 1.2], gap="medium"
        )
        with col_buscar:
            texto = st.text_input(
                "Buscar producto",
                placeholder="Nombre, categoría o unidad",
                key="prod_buscar",
            )
        with col_categoria:
            categoria = st.selectbox(
                "Categoría",
                [TODAS] + _categorias(productos),
                key="prod_categoria",
            )
        with col_estado:
            estado = st.selectbox("Estado", ESTADOS, key="prod_estado")

        filtrados = filtrar_productos(
            productos,
            texto=texto,
            categoria=categoria,
            estado=estado,
        )

        st.markdown(
            '<div class="ink-table-meta">'
            f"<span>{len(filtrados)} de {len(productos)} productos</span>"
            "<span>El stock actual se consulta en Inventario</span>"
            "</div>",
            unsafe_allow_html=True,
        )

        if filtrados:
            st.markdown(_tabla_productos(filtrados), unsafe_allow_html=True)
        else:
            mostrar_vacio(
                "No hay productos que coincidan con la búsqueda o los filtros "
                "seleccionados. Prueba con otro término o restablece los filtros."
            )
            if st.button("Limpiar filtros", key="prod_limpiar", type="secondary"):
                for clave in ("prod_buscar", "prod_categoria", "prod_estado"):
                    st.session_state.pop(clave, None)
                st.rerun()
    else:
        mostrar_vacio(
            "Aún no hay productos registrados. Crea el primero con el formulario "
            "de abajo; aparecerá en Inventario con stock 0 hasta que registres "
            "un movimiento real."
        )

    st.markdown("---")
    _importar_productos_excel(usuario, productos)
    st.markdown("**Registrar producto**")
    with st.expander(
        "Datos del nuevo producto",
        expanded=not productos,
    ):
        _formulario_producto(None, usuario, editar=False)

    if productos:
        st.markdown("**Editar producto**")
        with st.expander("Selecciona un producto y actualiza sus datos", expanded=False):
            _panel_edicion(productos, usuario)

        st.markdown("**Activar o desactivar producto**")
        with st.expander("Cambiar el estado del producto", expanded=False):
            _panel_estado(productos, usuario)
