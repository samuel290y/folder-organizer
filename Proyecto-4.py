#!/usr/bin/env python3
"""Organiza los archivos de una carpeta en subcarpetas según su tipo.

Uso:
    python organizador.py CARPETA             vista previa (no mueve nada)
    python organizador.py CARPETA --aplicar   mueve los archivos
    python organizador.py CARPETA --deshacer  revierte la última organización

Requiere Python 3.10 o superior. No necesita instalar nada más.
"""

import argparse
import json
import logging
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

HISTORIAL = ".organizador_historial.json"
TEMPORALES = {".crdownload", ".part", ".partial", ".tmp", ".download"}
CATEGORIAS = {
    "Imagenes": ".jpg .jpeg .png .gif .webp .bmp .svg .heic",
    "Documentos": ".pdf .doc .docx .odt .txt .md .rtf .xls .xlsx .csv .ppt .pptx",
    "Videos": ".mp4 .mkv .avi .mov .webm",
    "Audio": ".mp3 .wav .flac .ogg .m4a .opus",
    "Comprimidos": ".zip .rar .7z .tar .gz .xz",
    "Instaladores": ".exe .msi .dmg .pkg .deb .rpm .apk",
}
POR_EXTENSION = {ext: cat for cat, exts in CATEGORIAS.items() for ext in exts.split()}

Historial = list[dict[str, Any]]
log = logging.getLogger("organizador")


class ErrorOrganizador(Exception):
    """Error esperado: se muestra al usuario sin traza."""


@dataclass(frozen=True)
class Movimiento:
    origen: str  # rutas relativas a la carpeta
    destino: str


# --- Planificación (no modifica nada) ---------------------------------------


def destino_libre(carpeta: Path, propuesto: Path, reservados: set[str]) -> str:
    """Devuelve una ruta que no pise ningún archivo: foto (1).jpg, etc."""
    candidato, n = propuesto, 1
    while (carpeta / candidato).exists() or candidato.as_posix().lower() in reservados:
        candidato = propuesto.with_stem(f"{propuesto.stem} ({n})")
        n += 1
    return candidato.as_posix()


def debe_ignorarse(archivo: Path) -> bool:
    return (
        not archivo.is_file()
        or archivo.is_symlink()
        or archivo.name.startswith(".")
        or archivo.name.lower() == "desktop.ini"
        or archivo.suffix.lower() in TEMPORALES
        or archivo.resolve() == Path(__file__).resolve()
    )


def planificar(carpeta: Path) -> list[Movimiento]:
    reservados: set[str] = set()
    plan = []
    for archivo in sorted(carpeta.iterdir()):
        if debe_ignorarse(archivo):
            continue
        categoria = POR_EXTENSION.get(archivo.suffix.lower(), "Otros")
        destino = destino_libre(carpeta, Path(categoria, archivo.name), reservados)
        reservados.add(destino.lower())
        plan.append(Movimiento(archivo.name, destino))
    return plan


# --- Historial --------------------------------------------------------------


def leer_historial(carpeta: Path) -> Historial:
    ruta = carpeta / HISTORIAL
    if not ruta.exists():
        return []
    try:
        historial: Historial = json.loads(ruta.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ErrorOrganizador(f"Historial dañado: {ruta}") from error
    return historial


def guardar_historial(carpeta: Path, historial: Historial) -> None:
    """Escritura atómica: nunca deja el historial a medias."""
    ruta = carpeta / HISTORIAL
    temporal = ruta.with_suffix(".tmp")
    texto = json.dumps(historial, ensure_ascii=False, indent=2)
    temporal.write_text(texto, encoding="utf-8")
    temporal.replace(ruta)


def ruta_segura(carpeta: Path, relativa: str) -> Path:
    """Impide que un historial manipulado toque archivos fuera de la carpeta."""
    ruta = Path(relativa)
    if ruta.is_absolute() or ".." in ruta.parts:
        raise ErrorOrganizador(f"Ruta no permitida en el historial: {relativa}")
    return carpeta / ruta


# --- Operaciones ------------------------------------------------------------


def mover(origen: Path, destino: Path) -> bool:
    """Mueve sin sobrescribir. Si falla, avisa y devuelve False."""
    if destino.exists():
        log.warning("Ya existe %s; no se sobrescribe", destino)
        return False
    try:
        destino.parent.mkdir(exist_ok=True)
        origen.rename(destino)
    except OSError as error:
        log.warning("No se pudo mover %s: %s", origen.name, error)
        return False
    return True


def aplicar(carpeta: Path, plan: list[Movimiento]) -> int:
    historial = leer_historial(carpeta)
    subcarpetas = {Path(m.destino).parent.name for m in plan}
    registro = {
        "fecha": datetime.now().isoformat(timespec="seconds"),
        "carpetas_creadas": sorted(
            s for s in subcarpetas if not (carpeta / s).exists()
        ),
        "movimientos": [[m.origen, m.destino] for m in plan],
    }
    historial.append(registro)
    # Se guarda ANTES de mover, para poder deshacer si el proceso se interrumpe.
    guardar_historial(carpeta, historial)

    hechos = [
        [m.origen, m.destino]
        for m in plan
        if mover(carpeta / m.origen, carpeta / m.destino)
    ]
    registro["movimientos"] = hechos
    if not hechos:
        historial.pop()
    guardar_historial(carpeta, historial)
    print(f"Movidos: {len(hechos)} de {len(plan)}")
    return 0 if len(hechos) == len(plan) else 1


def deshacer(carpeta: Path) -> int:
    historial = leer_historial(carpeta)
    if not historial:
        print("No hay nada que deshacer.")
        return 0

    registro = historial[-1]
    pendientes = []
    restaurados = 0
    for origen, destino in registro["movimientos"]:
        actual = ruta_segura(carpeta, destino)
        anterior = ruta_segura(carpeta, origen)
        if not actual.exists():
            if not anterior.exists():
                log.warning("Ya no está %s; no se puede restaurar", destino)
        elif mover(actual, anterior):
            restaurados += 1
        else:
            pendientes.append([origen, destino])

    if pendientes:
        registro["movimientos"] = pendientes
    else:
        historial.pop()
        for nombre in registro["carpetas_creadas"]:
            subcarpeta = ruta_segura(carpeta, nombre)
            if subcarpeta.is_dir() and not any(subcarpeta.iterdir()):
                subcarpeta.rmdir()
    guardar_historial(carpeta, historial)
    print(f"Restaurados: {restaurados}. Pendientes: {len(pendientes)}")
    return 1 if pendientes else 0


# --- Línea de comandos ------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Organiza una carpeta por tipo.")
    parser.add_argument("carpeta", type=Path, help="carpeta a organizar")
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument("--aplicar", action="store_true", help="mover los archivos")
    modo.add_argument("--deshacer", action="store_true", help="revertir lo último")
    args = parser.parse_args(argv)
    logging.basicConfig(format="%(levelname)s: %(message)s")

    carpeta = args.carpeta.expanduser().resolve()
    try:
        if not carpeta.is_dir():
            raise ErrorOrganizador(f"No es una carpeta: {carpeta}")
        if (carpeta / ".git").exists():
            raise ErrorOrganizador("Es un repositorio git; no se reorganiza.")
        if args.deshacer:
            return deshacer(carpeta)

        plan = planificar(carpeta)
        if not plan:
            print("No hay nada que organizar.")
            return 0
        for movimiento in plan:
            print(f"{movimiento.origen} -> {movimiento.destino}")
        if args.aplicar:
            return aplicar(carpeta, plan)
        print(f"\nVista previa: {len(plan)} archivos. Usa --aplicar para moverlos.")
    except (ErrorOrganizador, OSError) as error:
        log.error("%s", error)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())