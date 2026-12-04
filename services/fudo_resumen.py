"""Lectura independiente del reporte horario FUDO; no genera ventas por producto."""
from datetime import date
from decimal import Decimal, InvalidOperation
import pandas as pd

HOJA = "Evolución de ventas"
COLUMNAS = ("Fecha", "Hora", "Ventas", "Cantidad de ventas")


def leer_reporte_resumido(archivo):
    """Devuelve registros horarios validados, sin escribir en Supabase."""
    df = pd.read_excel(archivo, sheet_name=HOJA)
    if not set(COLUMNAS).issubset(df.columns):
        raise ValueError("Faltan columnas del reporte horario FUDO.")
    registros = []
    claves = set()
    for indice, fila in df.dropna(how="all").iterrows():
        try:
            fecha = pd.to_datetime(fila["Fecha"], errors="raise", dayfirst=True)
            if pd.isna(fecha) or isinstance(fila["Fecha"], (int, float)):
                raise ValueError("Fecha inválida")
            hora = Decimal(str(fila["Hora"]))
            monto = Decimal(str(fila["Ventas"]))
            operaciones = Decimal(str(fila["Cantidad de ventas"]))
            if not all(x.is_finite() for x in (hora, monto, operaciones)):
                raise ValueError("Número inválido")
            if hora != int(hora) or not 0 <= hora <= 23:
                raise ValueError("Hora inválida")
            if operaciones < 0 or operaciones != int(operaciones) or monto < 0:
                raise ValueError("Monto o cantidad inválidos")
            clave = (fecha.date().isoformat(), int(hora))
            if clave in claves:
                raise ValueError("Fecha y hora repetidas")
            claves.add(clave)
            registros.append({"fecha": clave[0], "hora": clave[1],
                              "ventas": monto, "cantidad_operaciones": int(operaciones)})
        except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
            raise ValueError(f"Fila Excel {indice + 2}: {exc}") from exc
    return registros


def resumir_reporte(registros):
    return {"ventas_totales": sum((r["ventas"] for r in registros), Decimal(0)),
            "cantidad_operaciones": sum(r["cantidad_operaciones"] for r in registros),
            "registros_horarios": len(registros)}
