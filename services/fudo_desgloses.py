"""Lectura y guardado de desgloses del Excel original de FUDO."""
from io import BytesIO
from decimal import Decimal, InvalidOperation
import pandas as pd

ESQUEMAS = {
    "Medios de pago": ("Medio de pago", "Cantidad de ventas"),
    "Ranking de camareros": ("Usuario", "Cantidad de productos"),
}

def _entero(valor):
    if pd.isna(valor):
        return None
    numero = Decimal(str(valor))
    if numero < 0 or numero != numero.to_integral_value():
        raise ValueError("Las cantidades deben ser enteros no negativos.")
    return int(numero)

def leer_desgloses(contenido, archivo):
    excel = pd.ExcelFile(BytesIO(contenido))
    faltantes = [hoja for hoja in ESQUEMAS if hoja not in excel.sheet_names]
    if faltantes:
        raise ValueError("Faltan hojas del reporte FUDO: " + ", ".join(faltantes))
    resultado = {}
    for hoja, (columna, cantidad) in ESQUEMAS.items():
        df = pd.read_excel(excel, sheet_name=hoja)
        esperadas = ["Fecha", columna, "Ventas", cantidad]
        if not set(esperadas).issubset(df.columns):
            raise ValueError(f"Columnas faltantes en {hoja}: " + ", ".join(set(esperadas)-set(df.columns)))
        filas = []
        claves = set()
        for indice, fila in df.iterrows():
            if fila[esperadas].isna().all():
                continue
            try:
                fecha_obj = pd.to_datetime(fila["Fecha"], errors="raise").date()
                fecha = fecha_obj.isoformat()
                categoria = str(fila[columna]).strip()
                if not categoria or categoria.lower() == "nan":
                    raise ValueError("Categoría vacía")
                ventas = Decimal(str(fila["Ventas"]))
                if not ventas.is_finite() or ventas < 0:
                    raise ValueError("Monto de ventas inválido")
                numero = _entero(fila[cantidad])
                if numero is None:
                    raise ValueError("Cantidad vacía")
            except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
                raise ValueError(f"{hoja}, fila {indice+2}: {exc}") from exc
            clave = (fecha, categoria)
            if clave in claves:
                raise ValueError(f"{hoja}: categoría duplicada {categoria} el {fecha}")
            claves.add(clave)
            filas.append({
                "hoja": hoja, "fecha": fecha, "dia_semana": ["lunes","martes","miércoles","jueves","viernes","sábado","domingo"][fecha_obj.weekday()], "categoria": categoria,
                "medio_pago": categoria if hoja == "Medios de pago" else None,
                "usuario_camarero": categoria if hoja == "Ranking de camareros" else None,
                "ventas": str(ventas),
                "cantidad_ventas": numero if hoja != "Ranking de camareros" else None,
                "cantidad_productos": numero if hoja == "Ranking de camareros" else None,
                "archivo_origen": archivo,
            })
        resultado[hoja] = filas
    return resultado

def comparar_desgloses(client, desgloses):
    existentes = {}
    offset = 0
    while True:
        lote = (client.table("hecho_desglose_fudo")
                .select("hoja,fecha,categoria,ventas,cantidad_ventas,cantidad_productos")
                .range(offset,offset+499).execute().data or [])
        for f in lote:
            existentes[(f["hoja"],f["fecha"],f["categoria"])] = f
        if len(lote) < 500:
            break
        offset += 500
    nuevos, conflictos, duplicados = [], [], 0
    for filas in desgloses.values():
        for fila in filas:
            anterior = existentes.get((fila["hoja"],fila["fecha"],fila["categoria"]))
            if anterior is None:
                nuevos.append(fila)
            elif (Decimal(str(anterior["ventas"])) == Decimal(fila["ventas"])
                  and anterior["cantidad_ventas"] == fila["cantidad_ventas"]
                  and anterior["cantidad_productos"] == fila["cantidad_productos"]):
                duplicados += 1
            else:
                conflictos.append(fila)
    return nuevos, conflictos, duplicados
