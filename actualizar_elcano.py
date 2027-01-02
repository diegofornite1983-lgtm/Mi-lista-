import datetime
import errno
import ipaddress
import os
import shutil
import urllib.parse
import gzip
import io
import json
import re
import sys
import time
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from functools import lru_cache

from mantenimiento_iptv import (FAMILIAS_NUMERADAS_V1, agrupar_vista, atributo, espera_metadatos,
                                identidad_orden_elcano, nombre_orden_elcano, EPG_SIN_FEED_CONFIRMADO)

# FORMATO DE ORGANIZACION ELCANO V1. Los comentarios no son canales reproducibles.
import base64
import binascii
import hashlib

# En el PC, el BAT obtiene el turno antes de escribir las listas activas.
if (__import__('pathlib').Path(os.environ.get('LOCALAPPDATA', '')) / 'Mi-lista-IPTV' / 'operacion' / 'coordinacion-activa.json').is_file():
    sys.exit("Elcano: ejecuta ejecutar_y_subir.bat para obtener el turno coordinado.")

FORMATO_ELCANO_V1 = 1
ELCANO_MARCA = '# ELCANO-ORIGEN-V1-SHA256: '
ELCANO_PREFIJO = '# ELCANO-ORIGEN-V1: '
ELCANO_GENERADO = 'elcano-gestion="auto-v1"'
ELCANO_GRUPO = '⭐ ELCANO [MÁXIMA CALIDAD]'


def entradas_formato_elcano(texto):
    """Devuelve fichas completas con sus posiciones; no confunde comentarios con enlaces."""
    lineas = texto.splitlines(keepends=True)
    fichas = []
    pendiente = None
    for i, linea in enumerate(lineas):
        s = linea.strip()
        if s.startswith('#EXTINF:'):
            if pendiente is not None:
                raise ValueError('Entrada M3U anterior sin enlace.')
            pendiente = i
        elif s and not s.startswith('#'):
            if pendiente is None:
                raise ValueError('Enlace M3U sin ficha.')
            h = lineas[pendiente].rstrip('\r\n')
            if ',' not in h:
                raise ValueError('Ficha M3U sin nombre.')
            nombre = h.rsplit(',', 1)[1].strip()
            grupo = re.search(r'\bgroup-title="([^"]*)"', h)
            if not grupo:
                raise ValueError('Ficha M3U sin grupo.')
            fichas.append((pendiente, i+1, h, s, nombre, grupo[1]))
            pendiente = None
    if pendiente is not None:
        raise ValueError('Ultima entrada M3U incompleta.')
    return lineas, fichas


def sin_generados_elcano(texto):
    lineas, fichas = entradas_formato_elcano(texto)
    excluir = set()
    for i, j, h, *_ in fichas:
        if ELCANO_GENERADO in h:
            excluir.update(range(i, j))
    return ''.join(l for i,l in enumerate(lineas) if i not in excluir)


def empaquetar_origen_elcano(texto, salto='\n'):
    bruto = ('\n'.join(texto.splitlines()) + '\n').encode('utf-8')
    digest = hashlib.sha256(bruto).hexdigest()
    # Una linea de comentario por linea de la lista original. Sin URL activa.
    return salto.join([ELCANO_MARCA + digest] + [ELCANO_PREFIJO + base64.b64encode(l.encode('utf-8')).decode('ascii') for l in bruto.decode('utf-8').splitlines()])


def recuperar_origen_elcano(texto):
    lineas = texto.splitlines()
    marcas = [l[len(ELCANO_MARCA):] for l in lineas if l.startswith(ELCANO_MARCA)]
    trozos = [l[len(ELCANO_PREFIJO):] for l in lineas if l.startswith(ELCANO_PREFIJO)]
    if not marcas and not trozos:
        return None
    if len(marcas) != 1 or not trozos or not re.fullmatch(r'[a-f0-9]{64}', marcas[0]):
        raise ValueError('Origen interno Elcano incompleto.')
    try:
        restaurado = b'\n'.join(base64.b64decode(t, validate=True) for t in trozos) + b'\n'
        origen = restaurado.decode('utf-8')
    except (ValueError, UnicodeError, binascii.Error) as e:
        raise ValueError('Origen interno Elcano ilegible.') from e
    if hashlib.sha256(restaurado).hexdigest() != marcas[0]:
        raise ValueError('Origen interno Elcano: huella incorrecta.')
    if sum(l.startswith('# ZONA AUTOMATICA:') for l in origen.splitlines()) != 1:
        raise ValueError('Origen interno Elcano sin marcador automatico.')
    _, fichas = entradas_formato_elcano(origen)
    if not fichas or any(f[5] != ELCANO_GRUPO for f in fichas):
        raise ValueError('Origen interno Elcano sin fichas validas.')
    return origen



# Presentacion reversible V1: datos personales y origen intactos.
FORMATO_PRESENTACION_ELCANO_V1 = 1
CARPETAS_PRESENTACION_V1 = {
    '🎬 CINE Y SERIES': '🎬 MOVISTAR PLUS, CINE Y SERIES',
    '🏎️ F1 Y MOTOGP': '🏎️ FÓRMULA 1 Y MOTOGP',
}
ATR_NOMBRE_PERSONAL_V1 = 'elcano-nombre-original-v1'


def restaurar_presentacion_personal_v1(texto):
    """Restaura solo nombre y grupo visibles; conserva metadatos y enlace actuales."""
    resultado = []
    inversas = {v: k for k, v in CARPETAS_PRESENTACION_V1.items()}
    for linea in texto.splitlines(keepends=True):
        fin = linea[len(linea.rstrip('\r\n')):]
        l = linea.rstrip('\r\n')
        if l.startswith('#EXTINF:'):
            h, nombre = l.rsplit(',', 1)
            m = re.search(r'\s+' + ATR_NOMBRE_PERSONAL_V1 + r'="([^"\r\n]+)"', h)
            if m:
                nombre = base64.b64decode(m[1], validate=True).decode('utf-8')
                if not nombre or '\r' in nombre or '\n' in nombre or ',' in nombre:
                    raise ValueError('Nombre personal interno invalido.')
                h = h[:m.start()] + h[m.end():]
            for visible, original in inversas.items():
                h = h.replace('group-title="' + visible + '"', 'group-title="' + original + '"')
            l = h + ',' + nombre
        elif l.startswith('# CARPETA: '):
            l = '# CARPETA: ' + inversas.get(l[len('# CARPETA: '):], l[len('# CARPETA: '):])
        resultado.append(l + fin)
    return ''.join(resultado)


def expandir_origen_elcano(texto):
    """Vista logica anterior a la migracion: fuente original + personales reales."""
    origen = recuperar_origen_elcano(texto)
    if origen is None:
        return texto
    lineas = texto.splitlines(keepends=True)
    indices = [i for i,l in enumerate(lineas) if l.startswith('# ZONA PERSONAL:')]
    if len(indices) != 1:
        raise ValueError('Falta el marcador personal.')
    corte = indices[0]
    while corte > 0 and (not lineas[corte-1].strip() or re.fullmatch(r'#\s*=+', lineas[corte-1].strip())):
        corte -= 1
    if any(l.startswith('#EXTINF:') for l in lineas[:corte]):
        raise ValueError('Formato nuevo mezclado con zona visible anterior.')
    if any(l.startswith((ELCANO_MARCA, ELCANO_PREFIJO)) for l in lineas[corte:]):
        raise ValueError('Origen interno fuera de su posicion.')
    cabecera = ''.join(l for l in lineas[:corte] if not l.startswith((ELCANO_MARCA, ELCANO_PREFIJO)))
    personal = restaurar_presentacion_personal_v1(sin_generados_elcano(''.join(lineas[corte:])))
    salto = '\r\n' if '\r\n' in texto else '\n'
    return cabecera.rstrip('\r\n') + salto + origen.replace('\n', salto) + personal


def clave_enlace_elcano(url):
    m = re.fullmatch(r'(?:acestream://|https?://[^\s]+?[?&]id=)([a-f0-9]{40})(?:[?&#]\S*)?', url, re.I)
    return ('ace', m[1].lower()) if m else ('url', url)

# Clasificacion V1: identidades completas antes de usar la categoria de origen.
CARPETAS_ELCANO_V1 = (
    '⚽ LIGA, SEGUNDA Y RFEF', '🎬 CINE Y SERIES', '🏆 CHAMPIONS',
    '🏎️ F1 Y MOTOGP', '🎾 DEPORTES Y DAZN', '🏀 BALONCESTO Y NBA', '📺 TDT ESPAÑA',
)



def excluido_elcano_v1(nombre):
    return identidad_orden_elcano(nombre) in {'LUZ','AYUDANOS','AYUDAME','OFF','OFF SIEMPRE'}


# Los numeros de canal son identidad, no opciones. No se suprimen paises ni HDR.
REGLAS_CARPETA_V1 = (
    (0, r'(?:M\+ LALIGA|DAZN LALIGA|LALIGA TV HYPERMOTION|HYPERMOTION)(?: \d+)?(?: HDR(?: \(SOLO EVENTOS\))?| BAR)?|RFEF(?: TV)?(?: \d+)?|PRIMERA FEDERACION(?: \d+)?|SKY SPORTS LALIGA(?: \d+)?'),
    (1, r'MOVISTAR PLUS|ONETORO TV|DISNEY (?:JR|JUNIOR)|M\+ (?:ESTRENOS|ACCION|COMEDIA|THRILLER|DRAMA|HITS|INDIE|CINE ESPANOL|DOCUMENTALES|ORIGINALES)(?: \d+)?|NAVIDAD POR M\+|ESTRENOS|ACCION|COMEDIA|AXN MOVIES|SOMOS|FLIXOLE \d+|SKYSHOWTIME(?: \d+)?|HBO MAX AVANCES|CAZA Y PESCA|HISTORIA(?: \(MULTIAUDIO\))?'),
    (2, r'M\+ LIGA DE CAMPEONES(?: \d+)?|(?:UEFA )?CHAMPIONS LEAGUE(?: \d+)?'),
    (3, r'DAZN (?:F1|FORMULA 1|MOTOGP)(?: \d+)?|SKY (?:SPORTS? )?(?:MOTOGP|F1)(?: \d+)?|RALLY TV(?: \d+)?|F1 TV(?: PRO)?'),
    (5, r'(?:M\+|DAZN) BALONCESTO(?: \d+)?|NBA(?: LEAGUE PASS(?: \d+)?| ESPN)?|(?:EURO|EURO )LIGA(?: \d+)?'),
    (6, r'LA [12]|LA OTRA|(?:ES \| )?GOL PLAY(?: ESPANA)?|TVE 1|RTVE 1|CUATRO|TELECINCO|A PUNT|ANTENA 3|LA SEXTA|LASEXTA|ESPORT3|TELEDEPORTE|REAL MADRID TV|NEOX|NOVA|MEGA|ENERGY|FDF|DIVINITY|BE MAD|CLAN|TV3|33|24H|CANAL SUR(?: ANDALUCIA| 2 ACCESIBLE| MAS NOTICIAS)?|TVG(?: 2)?|ETB [12]|CANAL EXTREMADURA|7TV ANDALUCIA|TV CANARIA(?: \(RTVC\))?|POPULAR TV(?: MURCIA| REGION DE MURCIA)'),
    (4, r'TNT SPORTS?(?: \d+)?|TYC SPORTS(?: INTERNACIONAL| PLAY)?|DIRECT SPORT(?: \d+)?|GOL TV|DAZN \d+|M\+ (?:DEPORTES|VAMOS|GOLF)(?: \d+)?|EUROSPORT \d+(?: \(SPORT TV\))?|SKY SPORTS? (?:GOLF|TENNIS)(?: \d+)?|TENNIS CHANNEL(?: \d+)?|UFC(?: \d+)?|SPORT TV\s*\+|SPORT TV\s*\d+|BEIN SPORTS(?: \d+)? TR'),
)
ORIGEN_CARPETA_V1 = {
    'LA LIGA': 0, 'LALIGA': 0, 'RFEF': 0, 'HYPERMOTION': 0,
    'LIGA DE CAMPEONES': 2, 'CHAMPIONS': 2,
    'MOTOR': 3, 'F1': 3, 'MOTOGP': 3,
    'BALONCESTO': 5, 'NBA': 5,
    'TDT NACIONAL': 6, 'TDT AUTONOMICA': 6, 'TDT LOCAL': 6, 'TDT REGIONAL': 6, 'TDT': 6, 'TDT ESPANA': 6, 'GENERALISTAS': 6,
    'MOVISTAR': 1, 'CINE': 1, 'SERIES': 1, 'CINE Y SERIES': 1,
    'MOVISTAR PLUS, CINE Y SERIES': 1, 'INFANTIL': 1, 'INFANTILES': 1,
    'DAZN': 4, 'DEPORTES': 4, 'EUROSPORT': 4, 'GOLF': 4, 'TENIS': 4,
}


def clasificar_elcano_v1(nombre, grupo_origen=''):
    if excluido_elcano_v1(nombre):
        return None, 'excluido'
    identidad = identidad_orden_elcano(nombre)
    for indice, patron in REGLAS_CARPETA_V1:
        if re.fullmatch(patron, identidad):
            return CARPETAS_ELCANO_V1[indice], 'identidad'
    origen = identidad_orden_elcano(grupo_origen.replace('_', ' '))
    if origen in ORIGEN_CARPETA_V1:
        return CARPETAS_ELCANO_V1[ORIGEN_CARPETA_V1[origen]], 'categoria de origen'
    if origen == "EVENTOS" or re.search(r"\bVS\b|\d{1,2}:\d{2}", identidad):
        return CARPETAS_ELCANO_V1[4], 'evento temporal'
    return None, 'identidad sin categoria confirmada'


FAMILIAS_NUMERADAS_V1 = (
    'M+ LALIGA', 'DAZN LALIGA', 'LALIGA TV HYPERMOTION', 'M+ LIGA DE CAMPEONES',
    'M+ BALONCESTO', 'DAZN BALONCESTO', 'M+ DEPORTES', 'M+ VAMOS', 'M+ GOLF',
    'DAZN F1', 'DAZN MOTOGP', 'EUROSPORT', 'DAZN', 'NBA LEAGUE PASS',
)


def familia_orden_elcano(nombre):
    k = identidad_orden_elcano(nombre)
    for base in FAMILIAS_NUMERADAS_V1:
        m = re.fullmatch(re.escape(base) + r'(?: (\d+))?', k)
        if m:
            return base, int(m[1] or 1)
    return k, 1


def ordenar_vista_elcano(automatico, personal, grupos_origen, salto='\n', *, anterior=''):
    """Prioridad Elcano por identidad; conserva las fichas personales completas."""
    lineas, propias = entradas_formato_elcano(personal)
    _, fuente = entradas_formato_elcano(automatico)
    orden_carpetas = {g: i for i, g in enumerate(CARPETAS_ELCANO_V1)}
    grupos = list(dict.fromkeys(f[5] for f in propias))
    if grupos != [g for g in CARPETAS_ELCANO_V1 if g in grupos]:
        raise ValueError('Hay carpetas personales desconocidas o fuera del orden autorizado.')
    por_carpeta = {g: [] for g in CARPETAS_ELCANO_V1}
    nombres_carpetas = {v: k for k, v in CARPETAS_PRESENTACION_V1.items()}
    _, fichas_anteriores = entradas_formato_elcano(anterior)
    ubicaciones = {(clave_enlace_elcano(f[3]), identidad_orden_elcano(f[4])):
                   nombres_carpetas.get(f[5], f[5]) for f in fichas_anteriores}
    for ficha in propias:
        por_carpeta[ficha[5]].append(ficha)
    prefijo = '# CARPETA: '
    marcas = {l[len(prefijo):].rstrip('\r\n'): i for i, l in enumerate(lineas) if l.startswith(prefijo)}
    # Una carpeta vacia usa su comentario si esta bien situado, o el inicio de
    # la siguiente. Esto tambien funciona si se eliminaron todos los comentarios.
    limite = len(lineas)
    if lineas and lineas[-1].startswith('# Ultima sincronizacion:'):
        limite -= 1
    anclas_vacias = {}
    for grupo in reversed(CARPETAS_ELCANO_V1):
        fichas = por_carpeta[grupo]
        if fichas:
            limite = fichas[0][0]
        marca = marcas.get(grupo, -1)
        fin_anterior = max((f[1] for f in propias if orden_carpetas[f[5]] < orden_carpetas[grupo]), default=0)
        if fin_anterior <= marca < limite:
            if not fichas:
                anclas_vacias[grupo] = marca + 1
            limite = marca
        elif not fichas:
            anclas_vacias[grupo] = limite
    vistos = {}
    for f in propias:
        k = clave_enlace_elcano(f[3])
        if k in vistos:
            raise ValueError('Duplicado entre canales personales; no se elimina una ficha personal sin verificar.')
        vistos[k] = f
    propias_por_id = dict(vistos)
    procesados = set()
    desplazadas = set()
    inserciones = {}
    nuevos, deduplicados, avisos = [], [], []
    for indice, f in enumerate(fuente):
        _, _, h, url, nombre, _ = f
        k = clave_enlace_elcano(url)
        grupo, motivo = clasificar_elcano_v1(nombre, grupos_origen.get(k, ''))
        if motivo not in ('identidad', 'excluido') and (dato := identificacion_local(k, nombre)):
            confirmado, razon = clasificar_elcano_v1(dato["canal"])
            if confirmado and razon == 'identidad':
                grupo, motivo = confirmado, razon
        identidad = identidad_orden_elcano(nombre)
        if motivo == 'excluido':
            raise ValueError('El origen contiene un canal que debia estar excluido.')
        provisional = False
        if grupo is None:
            grupo = ubicaciones.get((k, identidad))
            if grupo not in por_carpeta:
                grupo = CARPETAS_ELCANO_V1[4]
            provisional = grupo == CARPETAS_ELCANO_V1[4]
            motivo = ('identidad sin confirmar; carpeta provisional' if provisional
                      else 'identidad sin confirmar; se conserva su carpeta publicada')
        if k in procesados:
            deduplicados.append(nombre)
            continue
        procesados.add(k)
        vistas = por_carpeta[grupo]
        exactas = [x for x in vistas if identidad_orden_elcano(x[4]) == identidad]
        familia, numero = familia_orden_elcano(nombre)
        misma_familia = [x for x in vistas if familia_orden_elcano(x[4])[0] == familia]
        if provisional:
            ancla = vistas[-1][1] if vistas else anclas_vacias[grupo]
        elif exactas:
            ancla = exactas[0][0]
        elif misma_familia:
            anteriores = [x for x in misma_familia if familia_orden_elcano(x[4])[1] <= numero]
            ancla = anteriores[-1][1] if anteriores else misma_familia[0][0]
        else:
            ancla = vistas[-1][1] if vistas else anclas_vacias[grupo]
        # 1080P/FHD primero; otras calidades y variantes en orden estable.
        calidad = calidad_canal(nombre.upper())
        prioridad = {1: 0, 0: 1, 2: 2, 3: 3}[calidad]
        orden = (orden_carpetas[grupo], 2 if provisional else int(bool(exactas)), familia, numero, identidad, prioridad, indice)
        if k in propias_por_id:
            anterior = propias_por_id[k]
            deduplicados.append(nombre)
            if identidad_orden_elcano(anterior[4]) != identidad or anterior[5] != grupo:
                avisos.append('ID compartido con otra identidad/carpeta: ' + nombre + ' / ' + anterior[4] + '; se conserva la ficha anterior.')
                continue
            # Un ID compartido se muestra una sola vez, conservando nombre, EPG,
            # logo y URL personales. Su posicion se decide por la calidad de origen.
            i, j = anterior[:2]
            bloque = ''.join(lineas[i:j])
            desplazadas.update(range(i, j))
        else:
            h = poner_atributo(h, 'group-title', grupo)
            h = poner_atributo(h, 'elcano-gestion', 'auto-v1')
            if identidad == 'MOVISTAR PLUS' and re.match(r'^M\+ 0(?:\s|$)', nombre, re.I):
                nombre = re.sub(r'^M\+ 0(?=\s|$)', 'MOVISTAR PLUS', nombre, flags=re.I)
                h = h.rsplit(',', 1)[0] + ',' + nombre
            bloque = h + salto + url + salto
            vistos[k] = (0, 0, h, url, nombre, grupo)
            nuevos.append(nombre)
        inserciones.setdefault(ancla, []).append((orden, bloque))
        if motivo != 'identidad':
            avisos.append(nombre + ' -> ' + grupo + ' (' + motivo + ')')
    salida = []
    for i in range(len(lineas)+1):
        salida.extend(x[1] for x in sorted(inserciones.get(i, []), key=lambda x:x[0]))
        if i < len(lineas) and i not in desplazadas:
            salida.append(lineas[i])
    vista = ''.join(salida)
    # Comprobar cada ficha personal completa, no su posicion (que ahora puede variar).
    # Tambien conservar todos los comentarios y el orden de las alternativas no compartidas.
    def firma_personal(texto):
        ls, fs = entradas_formato_elcano(texto)
        ocupadas = {i for f in fs for i in range(f[0], f[1])}
        bloques = {clave_enlace_elcano(f[3]): ''.join(ls[f[0]:f[1]]) for f in fs}
        comentarios = [l for i, l in enumerate(ls) if i not in ocupadas]
        alternativas = [clave_enlace_elcano(f[3]) for f in fs if clave_enlace_elcano(f[3]) not in procesados]
        return bloques, comentarios, alternativas
    if firma_personal(sin_generados_elcano(vista)) != firma_personal(personal):
        raise ValueError('Se modifico o perdio una ficha personal durante la organizacion.')
    _, visibles = entradas_formato_elcano(vista)
    claves = [clave_enlace_elcano(f[3]) for f in visibles]
    if len(claves) != len(set(claves)) or set(claves) != set(vistos):
        raise ValueError('La vista contiene duplicados o ha perdido enlaces.')
    grupos_visibles = list(dict.fromkeys(f[5] for f in visibles))
    if grupos_visibles != [g for g in CARPETAS_ELCANO_V1 if g in grupos_visibles]:
        raise ValueError('La vista no conserva el orden autorizado de las carpetas presentes.')
    return regenerar_encabezados_elcano(vista, salto), nuevos, deduplicados, avisos



def origen_visible_elcano(automatico, vista):
    lineas, fichas = entradas_formato_elcano(automatico)
    _, visibles = entradas_formato_elcano(vista)
    publicados = {clave_enlace_elcano(f[3]) for f in visibles}
    pendientes = {i for f in fichas if clave_enlace_elcano(f[3]) not in publicados
                  for i in range(f[0], f[1])}
    return ''.join(linea for i, linea in enumerate(lineas) if i not in pendientes)


def regenerar_encabezados_elcano(vista, salto):
    "Reconstruye los encabezados de las carpetas con fichas visibles."
    lineas, fichas = entradas_formato_elcano(vista)
    prefijo = '# CARPETA: '
    separador = '# =========================================='
    primeras = {}
    ocupadas = set()
    fin_anterior = 0
    for inicio, fin, _, _, _, grupo in fichas:
        primeras.setdefault(grupo, (fin_anterior, inicio))
        ocupadas.update(range(inicio, fin))
        fin_anterior = fin

    def es_separador(i):
        return (0 <= i < len(lineas) and i not in ocupadas
                and lineas[i].rstrip('\r\n') == separador)

    # Los separadores decorativos de carpetas se reconstruyen una sola vez.
    # Conservamos el marco de la zona personal y de otros encabezados ajenos.
    reservados = set()
    for i, linea in enumerate(lineas):
        etiqueta = linea.rstrip('\n\r')
        if i not in ocupadas and (
            etiqueta.startswith(('# ZONA PERSONAL:', '# SECCION:', '# SECCIÓN:'))
            or (etiqueta.startswith(prefijo) and etiqueta[len(prefijo):] not in CARPETAS_ELCANO_V1)
        ):
            reservados.update(j for j in (i - 1, i + 1) if es_separador(j))

    reutilizables = {}
    retirar = {i for i in range(len(lineas)) if es_separador(i) and i not in reservados}
    for i, linea in enumerate(lineas):
        if i in ocupadas or not linea.startswith(prefijo):
            continue
        grupo = linea[len(prefijo):].rstrip('\r\n')
        if grupo not in CARPETAS_ELCANO_V1:
            continue
        inicio = i - (i - 1 in retirar)
        fin = i + 1 + (i + 1 in retirar)
        retirar.update(range(inicio, fin))
        if grupo in primeras:
            anterior, primera = primeras[grupo]
            if anterior <= inicio and fin <= primera:
                reutilizables.setdefault(grupo, inicio)

    insertar = {}
    for grupo, (_, primera) in primeras.items():
        inicio = reutilizables.get(grupo, primera)
        encabezado = salto.join((separador, prefijo + grupo, separador, ''))
        insertar.setdefault(inicio, []).append(encabezado)
    return ''.join(''.join(insertar.get(i, ())) + ('' if i in retirar else linea)
                   for i, linea in enumerate(lineas))


def presentar_vista_elcano_v1(vista, automatico):
    """Solo cambia la presentacion. No cambia enlaces, EPG, logos ni origen."""
    lineas, fichas = entradas_formato_elcano(vista)
    _, origen = entradas_formato_elcano(automatico)
    por_id = {clave_enlace_elcano(f[3]): f for f in reversed(origen)}
    for i, j, h, url, nombre, grupo in fichas:
        personal = ELCANO_GENERADO not in h
        original = nombre
        f = por_id.get(clave_enlace_elcano(url))
        if (f is not None and identidad_orden_elcano(f[4]) == identidad_orden_elcano(nombre)
                and clasificar_elcano_v1(f[4], grupo)[0] == grupo):
            nombre = f[4]
        if identidad_orden_elcano(nombre) == 'MOVISTAR PLUS':
            nombre = re.sub(r'^M\+ 0(?=\s|$)', 'MOVISTAR PLUS', nombre, flags=re.I)
        nombre = re.sub(r'\s+OP\.\s*\d+(?=\s|$)', '', nombre, flags=re.I)
        nombre = re.sub(r'\s*\b720p?\b\s*', ' ', nombre, flags=re.I)
        nombre = re.sub(r'\s{2,}', ' ', nombre).strip()
        cabecera = h.rsplit(',', 1)[0]
        if personal and nombre != original:
            if ATR_NOMBRE_PERSONAL_V1 + '="' in cabecera:
                raise ValueError('Nombre personal interno duplicado.')
            valor = base64.b64encode(original.encode('utf-8')).decode('ascii')
            cabecera = cabecera.replace('#EXTINF:-1', '#EXTINF:-1 ' + ATR_NOMBRE_PERSONAL_V1 + '="' + valor + '"', 1)
            if ATR_NOMBRE_PERSONAL_V1 + '="' not in cabecera:
                raise ValueError('No se pudo proteger el nombre personal.')
        if grupo in CARPETAS_PRESENTACION_V1:
            cabecera = cabecera.replace('group-title="' + grupo + '"', 'group-title="' + CARPETAS_PRESENTACION_V1[grupo] + '"')
        fin = lineas[i][len(lineas[i].rstrip('\r\n')):]
        lineas[i] = cabecera + ',' + nombre + fin
    for i, l in enumerate(lineas):
        if l.startswith('# CARPETA: '):
            fin = l[len(l.rstrip('\r\n')):]
            g = l.rstrip('\r\n')[len('# CARPETA: '):]
            lineas[i] = '# CARPETA: ' + CARPETAS_PRESENTACION_V1.get(g, g) + fin
    salida = ''.join(lineas)
    if restaurar_presentacion_personal_v1(sin_generados_elcano(salida)) != sin_generados_elcano(vista):
        raise ValueError('La presentacion no conserva las fichas personales originales.')
    _, visibles = entradas_formato_elcano(salida)
    if [clave_enlace_elcano(f[3]) for f in fichas] != [clave_enlace_elcano(f[3]) for f in visibles]:
        raise ValueError('La presentacion altero los enlaces o el orden.')
    return salida


def renovar_personales_elcano(anterior, actual, personal):
    """Solo una renovacion inequivoca del mismo nombre de origen e identidad/EPG."""
    _, antes = entradas_formato_elcano(anterior)
    _, despues = entradas_formato_elcano(actual)
    lineas, propias = entradas_formato_elcano(personal)
    anteriores = {}
    actuales = {}
    for f in antes:
        anteriores.setdefault(f[4].casefold(), {})[clave_enlace_elcano(f[3])] = f
    for f in despues:
        actuales.setdefault(f[4].casefold(), {})[clave_enlace_elcano(f[3])] = f
    ids_act = {clave_enlace_elcano(f[3]) for f in despues}
    ids_ant = {clave_enlace_elcano(f[3]) for f in antes}
    ids_propios = {clave_enlace_elcano(f[3]) for f in propias}
    candidatos = {}
    for nombre in anteriores.keys() & actuales.keys():
        a, b = anteriores[nombre], actuales[nombre]
        bajas = set(a) - ids_act
        altas = set(b) - ids_ant
        if len(bajas) == len(altas) == 1:
            viejo, nuevo = next(iter(bajas)), next(iter(altas))
            if viejo[0] == nuevo[0] == 'ace':
                candidatos.setdefault(viejo, []).append((a[viejo],b[nuevo],nuevo))
    renovados = []
    for f in propias:
        k = clave_enlace_elcano(f[3])
        opciones = candidatos.get(k, [])
        if len(opciones) != 1:
            continue
        viejo, nuevo, destino = opciones[0]
        if destino in ids_propios or identidad_orden_elcano(f[4]) != identidad_orden_elcano(viejo[4]):
            continue
        guia = lambda x: (re.search(r'\btvg-id="([^"]+)"', x[2]) or [None, ''])[1]
        if not guia(f) or guia(f) != guia(viejo) or guia(f) != guia(nuevo):
            continue
        i = f[1]-1
        lineas[i] = lineas[i].replace(k[1], destino[1], 1)
        ids_propios.remove(k)
        ids_propios.add(destino)
        renovados.append(f[4])
    return ''.join(lineas), renovados


if __name__ == "__main__" and os.environ.get("ELCANO_AREA_VERIFICADA") != str(Path(__file__).resolve().parent):
    import subprocess
    ejecutor = Path(os.environ["LOCALAPPDATA"]) / "Mi-lista-IPTV" / "operacion" / "elcano_seguro.py"
    if not ejecutor.is_file():
        sys.exit("No se encontró el ejecutor seguro de Elcano. Las listas se conservan.")
    sys.exit(subprocess.call([sys.executable, "-B", str(ejecutor), str(Path(__file__).resolve().parent), "--solo-listas"]))

# ==========================================================
# CONFIGURACION
# ==========================================================

CARPETA_LISTAS = Path(__file__).resolve().parent
try:
    HOST_TAILSCALE = str(ipaddress.IPv4Address(os.environ.get("ELCANO_TAILSCALE_HOST", "")))
except ipaddress.AddressValueError:
    sys.exit("Falta la direccion local de Tailscale. Las listas se conservan.")
FORZAR_METADATOS = os.environ.get("ELCANO_FORZAR_METADATOS") == "1"

IPNS_HASH = "k51qzi5uqu5dh5qej4b9wlcr5i6vhc7rcfkekhrxqek5c9lk6gdaiik820fecs"
IPNS_HASH_RESPALDO = "k51qzi5uqu5di462t7j4vu4akwfhvtjhy88qbupktvoacqfqe9uforjvhyi4wr"

URLS_ELCANO = [
    f"http://127.0.0.1:8080/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    f"http://127.0.0.1:8080/ipns/{IPNS_HASH}/hashes.json",
    f"https://ipfs.bytokyo.dpdns.org/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://ipfs2.bytokyo.dpdns.org/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://tokyo2.elcano-ipfs.workers.dev/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://ipfs.io/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://gateway.pinata.cloud/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://cloudflare-ipfs.com/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://dweb.link/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://w3s.link/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    # Respaldo: conserva la prioridad de las fuentes anteriores.
    f"http://127.0.0.1:8080/ipns/{IPNS_HASH_RESPALDO}/hashes_acestream.m3u",
    f"http://127.0.0.1:8080/ipns/{IPNS_HASH_RESPALDO}/hashes.json",
    f"https://ipfs.io/ipns/{IPNS_HASH_RESPALDO}/hashes_acestream.m3u",
    f"https://gateway.pinata.cloud/ipns/{IPNS_HASH_RESPALDO}/hashes_acestream.m3u",
    f"https://cloudflare-ipfs.com/ipns/{IPNS_HASH_RESPALDO}/hashes_acestream.m3u",
    f"https://dweb.link/ipns/{IPNS_HASH_RESPALDO}/hashes_acestream.m3u",
    f"https://w3s.link/ipns/{IPNS_HASH_RESPALDO}/hashes_acestream.m3u",
]

archivo_casa = CARPETA_LISTAS / "Mi lista acestream"
archivo_tailscale = CARPETA_LISTAS / "Canales m3u"
archivo_amigos = CARPETA_LISTAS / "lista-amigos"
archivo_wiseplay = CARPETA_LISTAS / "lista-wiseplay.m3u"

# LOGOTIPO LIMPIO SIN ESPACIOS NI PARENTESIS (MOVISTAR PLUS Y M+ 0)
URL_LOGO_PERSONAL = "https://raw.githubusercontent.com/davidmuma/picons_dobleM/master/icon/Movistar%20Plus.png"

TGV_ID_MOVISTAR_UNIFICADO = "Movistar Plus HD"

GROUP_TITLE = "⭐ ELCANO [MÁXIMA CALIDAD]"

URLS_EPG = [
    "https://raw.githubusercontent.com/davidmuma/EPG_dobleM/refs/heads/master/guiatv.xml",
    "https://epgshare01.online/epgshare01/epg_ripper_US_SPORTS1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_US2.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_NL1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_PT1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_TR1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_IT1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_ES1.xml.gz",
    "https://www.tdtchannels.com/epg/TV.xml.gz",
]
CACHE_EPG = CARPETA_LISTAS / "cache_ids_epg.json"
URLS_EPG_BASE = tuple(URLS_EPG)
URL_EPG_ESPORT3 = "https://www.open-epg.com/files/spain.xml.gz"
URLS_EPG.append(URL_EPG_ESPORT3)
URL_EPG_SKY_MX = "https://www.open-epg.com/files/mexico.xml.gz"
ID_EPG_SKY_MX = "SkySports16.mx"
URLS_EPG.append(URL_EPG_SKY_MX)
BASE_EPG = "https://epgshare01.online/epgshare01/"
URL_EPG_GOLF_UK = BASE_EPG + "epg_ripper_UK1.xml.gz"
ID_EPG_GOLF_UK = "SkySp.Golf.HD.uk"
IDS_GOLF_UK = (ID_EPG_GOLF_UK, "SkySp.Golf.uk")
ID_EPG_MAIN_EVENT = "UK | Sky Sports Main Event"
ID_EPG_DARDOS_UK = "SkySp.F1.HD.uk"
ID_EPG_LALIGA_BAR = "LaLiga TV BAR"
INTERVALO_EPG_GOLF_UK = 3600
CARPETA_LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Mi-lista-IPTV"
CACHE_AUTO = CARPETA_LOCAL / "metadatos.json"
try:
    META_AUTO = json.loads(CACHE_AUTO.read_text(encoding="utf-8"))
except Exception:
    META_AUTO = {}
for u in META_AUTO.get("fuentes", []):
    if re.fullmatch(re.escape(BASE_EPG) + r"epg_ripper_[A-Z0-9_]+\.xml\.gz", u) and u not in URLS_EPG:
        URLS_EPG.append(u)


DOMINIOS_SUCIOS = (
    "adslzone.net",
    "movistarplus.es/recorte",
    "fandom.com",
    "wikia.nocookie.net",
    "pbs.twimg.com/profile_images",
    "yt3.googleusercontent.com",
    "hearstapps",
    "vhv.rs",
    "pngegg",
    "bluestacks",
    "arcpublishing",
    "sincroguia",
    "sportsvideo",
)

# ==========================================================
# COMPROBAR ARCHIVO PRINCIPAL
# ==========================================================

if not archivo_casa.is_file():
    sys.exit(
        f"ERROR: No se encuentra el archivo '{archivo_casa}'. "
        "No se modifica ningun archivo."
    )

try:
    contenido_casa = archivo_casa.read_bytes().decode("utf-8-sig")
except UnicodeDecodeError:
    try:
        contenido_casa = archivo_casa.read_bytes().decode("latin-1")
    except Exception as error:
        sys.exit(f"ERROR leyendo la lista principal: {error}")

# Solo el ejecutor seguro compatible puede activar la nueva vista.
vista_publicada_anterior = contenido_casa
REORGANIZACION_V1 = os.environ.get("ELCANO_REORGANIZACION_V1") == "1"
PRESENTACION_V1 = REORGANIZACION_V1 and os.environ.get("ELCANO_PRESENTACION_V1") == "1"
if not PRESENTACION_V1 and (ATR_NOMBRE_PERSONAL_V1 + '="' in contenido_casa or any('group-title="' + g + '"' in contenido_casa for g in CARPETAS_PRESENTACION_V1.values())):
    sys.exit("Presentacion nueva sin ejecutor y cola compatibles. Se conservan las listas.")
if recuperar_origen_elcano(contenido_casa) is not None:
    if not REORGANIZACION_V1:
        sys.exit("Formato organizado detectado sin ejecutor compatible. Se conservan las listas.")
    contenido_casa = expandir_origen_elcano(contenido_casa)
salto = "\r\n" if "\r\n" in contenido_casa else "\n"

# ==========================================================
# LOCALIZAR Y PROTEGER LAS CARPETAS PERSONALES
# ==========================================================

lineas_casa = contenido_casa.splitlines(keepends=True)

marcador_personal = re.compile(
    r"^\s*#?\s*(CARPETA:|ZONA PERSONAL:|SECCI[ÓO]N:)",
    re.IGNORECASE,
)

indice_personal = None

for indice, linea in enumerate(lineas_casa):
    if marcador_personal.search(linea):
        indice_personal = indice
        break

if indice_personal is None:
    sys.exit(
        "ERROR DE SEGURIDAD: No se ha encontrado el comienzo "
        "de tus carpetas personales (CARPETA:, ZONA PERSONAL: "
        "o SECCION:). No se modifica ni sobrescribe ningun archivo."
    )

inicio_personal = indice_personal

while inicio_personal > 0:
    anterior = lineas_casa[inicio_personal - 1].strip()

    if not anterior or re.fullmatch(r"#\s*=+", anterior):
        inicio_personal -= 1
    else:
        break

cuerpo_personal = "".join(lineas_casa[inicio_personal:])

# ==========================================================
# DESCARGAR ELCANO (PROBANDO VARIAS URLS)
# ==========================================================

# Comprobar la cantidad antes de aceptar una URL, no despues de elegirla.
# Mantener el mismo umbral de seguridad que se aplica al resultado final.
entradas_auto_anteriores = sum(
    1 for linea in lineas_casa[:inicio_personal]
    if linea.startswith("#EXTINF:") and f'group-title="{GROUP_TITLE}"' in linea
)


def contar_entradas_fuente(texto):
    total = 0
    pendiente = None
    for linea in texto.splitlines():
        linea = linea.strip()
        if linea.startswith("#EXTINF:"):
            pendiente = linea.rsplit(",", 1)[-1].strip()
        elif linea and not linea.startswith("#") and pendiente is not None:
            if not (excluido_elcano_v1(pendiente) if REORGANIZACION_V1 else re.fullmatch(r"LUZ\s+\*{1,2}", pendiente, flags=re.IGNORECASE)):
                total += 1
            pendiente = None
    return total


fuente_elcano = None
errores_descarga = []

for url_intento in URLS_ELCANO:
    try:
        peticion = urllib.request.Request(
            url_intento,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "*/*",
            },
        )

        with urllib.request.urlopen(peticion, timeout=30) as respuesta:
            texto_leido = respuesta.read().decode("utf-8-sig", errors="replace")
            cantidad = contar_entradas_fuente(texto_leido)
            if not cantidad:
                motivo = "Respuesta sin entradas M3U validas."
            elif entradas_auto_anteriores >= 10 and 20 * cantidad <= entradas_auto_anteriores:
                motivo = (f"Fuente incompleta: {cantidad} entradas frente a "
                          f"{entradas_auto_anteriores} anteriores.")
            else:
                fuente_elcano = texto_leido
                print(f"Fuente cargada desde: {url_intento} ({cantidad} entradas)")
                break
            errores_descarga.append(f"{url_intento} -> {motivo}")
            print(f"Elcano: {motivo} Probando siguiente URL.", flush=True)
    except Exception as error:
        errores_descarga.append(f"{url_intento} -> {error}")

if not fuente_elcano:
    sys.exit(
        "ERROR descargando Elcano desde todas las URLs disponibles:\n"
        + "\n".join(errores_descarga)
        + "\nNo se modifica ningun archivo."
    )

# ==========================================================
# FUNCIONES AUXILIARES Y REFERENCIA DE CARPETAS PERSONALES
# ==========================================================


def normalizar(texto):
    texto = unicodedata.normalize("NFD", texto)
    texto = "".join(
        caracter for caracter in texto if unicodedata.category(caracter) != "Mn"
    )
    return texto.upper().strip()


def clave_canal(texto):
    n = normalizar(texto)
    n = re.sub(r"[⭐⭐️*]", "", n)
    n = re.sub(
        r"\b(1080P|720P|4K|FHD|HD|SD|SHICKAT|ELCANO|CANO|SOLO EVENTOS)\b",
        "",
        n,
    )
    n = re.sub(r"\[.*?\]|\(.*?\)", "", n)
    n = re.sub(r"\s+[0-9A-F]{3,5}\b", "", n)
    n = re.sub(r"#\d+", "", n)
    n = n.replace("MOVISTAR+", "M+")
    n = n.replace("LA LIGA", "LALIGA").replace("FORMULA 1", "F1")
    n = re.sub(r"\s+", " ", n).strip()
    return n


@lru_cache(maxsize=16384)
def clave_epg_segura(nombre):
    """Normaliza variantes de calidad y conserva pais, numeros y senal."""
    calidad = r"(?:2160P|1080P|720P|4K|FHD|UHD|HD|SD)"
    nombre = re.sub(r"[*⭐★\ufe0f]", "", normalizar(nombre))
    nombre = re.sub(r"\[\s*" + calidad + r"\s*\]|\(\s*" + calidad + r"\s*\)", " ", nombre)
    nombre = re.sub(r"\b" + calidad + r"\b", " ", nombre)
    nombre = " ".join(nombre.split())
    opcion = re.search(r"\s+OP\.\s*(\d+)$", nombre)
    pais, base = pais_y_nombre(nombre[:opcion.start()] if opcion else nombre)
    base = base.replace("MOVISTAR+", "M+").replace("LA LIGA", "LALIGA")
    base = re.sub(r"[._-]+", " ", base)
    base = re.sub(r"(?<=[A-Z])(?=\d)|(?<=\d)(?=[A-Z])", " ", base)
    base = " ".join(base.split())
    if not base:
        return ""
    if opcion:
        base += f" OP {opcion[1]}"
    return f"{pais}|{base}" if pais else base


def fecha_xmltv(valor):
    try:
        return datetime.datetime.strptime(valor.strip(), "%Y%m%d%H%M%S %z").timestamp()
    except (ValueError, AttributeError):
        return 0


# Pistas de pais: no inferir un pais a partir de un nombre ambiguo.
PAISES_EPG = {
    "DE": ("DE", "GERMANY", "ALEMANIA", "DEUTSCHLAND"),
    "UK": ("UK", "GB", "UNITED KINGDOM", "REINO UNIDO"),
    "FR": ("FR", "FRANCE", "FRANCIA"),
    "EG": ("EG", "EGYPT", "EGIPTO"),
    "AR": ("AR", "ARGENTINA"), "BR": ("BR", "BRAZIL", "BRASIL"),
    "MX": ("MX", "MEXICO"), "CA": ("CA", "CANADA"),
    "AU": ("AU", "AUSTRALIA"), "BE": ("BE", "BELGIUM", "BELGICA"),
    "CH": ("CH", "SWITZERLAND", "SUIZA"), "AT": ("AT", "AUSTRIA"),
    "PL": ("PL", "POLAND", "POLONIA"), "SA": ("SA", "SAUDI ARABIA"),
    "AE": ("AE", "UAE"), "MA": ("MA", "MOROCCO", "MARRUECOS"),
    "GR": ("GR", "GREECE", "GRECIA"), "RO": ("RO", "ROMANIA", "RUMANIA"),
    "IN": ("IN", "INDIA"), "JP": ("JP", "JAPAN", "JAPON"),
    "ES": ("ES", "SPAIN", "ESPANA"), "PT": ("PT", "PORTUGAL"),
    "IT": ("IT", "ITALY", "ITALIA"), "TR": ("TR", "TURKEY", "TURQUIA"),
    "NL": ("NL", "NETHERLANDS", "HOLANDA"), "US": ("US", "USA"),
}


def pais_y_nombre(nombre):
    n = normalizar(nombre)
    n = re.sub(r"\b(1080P|720P|4K|FHD|HD|SD|UHD)\b|[*⭐️]", "", n).strip()
    n = re.sub(r"\s+OP\.\s*\d+$", "", n).strip()
    prefijo = re.match(r"^(?:\[([A-Z]{2})\]|\(([A-Z]{2})\)|([A-Z]{2})\s*[:|])\s*(.+)$", n)
    if prefijo:
        codigo = next(x for x in prefijo.groups()[:3] if x)
        return ("UK" if codigo == "GB" else codigo), prefijo[4].strip()
    if re.fullmatch(r"BEIN SPORTS(?: [23])? TR", n):
        return "TR", re.sub(r"\s+TR$", "", n)
    if n in ("POPULAR TV MURCIA", "POPULAR TV REGION DE MURCIA"):
        return "ES", "POPULAR TV REGION DE MURCIA"
    for codigo, alias in PAISES_EPG.items():
        for a in sorted(alias, key=len, reverse=True):
            patron = r"(?:\s+|\s*[\[(])" + re.escape(a) + r"[\])]?\s*$"
            if re.search(patron, n):
                return codigo, re.sub(patron, "", n).strip()
    m = re.search(r"[\[(]([A-Z]{2})[\])]\s*$", n)
    if m:
        return m.group(1), n[:m.start()].strip()
    return None, nombre


def es_golf_uk(nombre):
    # SPORTS (plural) es la marca britanica; SPORT (singular) es otra senal.
    limpio = re.sub(r"\b(?:2160P|1080P|720P|4K|FHD|UHD|HD|SD)\b|[*⭐️]", " ", normalizar(nombre))
    return bool(re.fullmatch(r"SKY SPORTS GOLF(?: (?:UK|GB))?", " ".join(limpio.split())))


def es_dardos_uk(nombre):
    clave = clave_epg_segura(nombre)
    return clave in {"UK SKY SKY DARTS", "UK|SKY SKY DARTS", "UK|SKY SPORTS DARTS", "SKY SPORTS DARTS"}


def descubrir_fuentes():
    paises = set()
    for texto, personal in ((fuente_elcano, False), (cuerpo_personal, True)):
        for linea in texto.splitlines():
            if not linea.startswith("#EXTINF:") or "," not in linea:
                continue
            if personal and re.search(r'\btvg-id="[^"]+"', linea, re.I):
                continue
            pais, _ = pais_y_nombre(linea.rsplit(",", 1)[-1])
            if pais:
                paises.add(pais)
    cubiertos = {m.group(1) for u in URLS_EPG if (m := re.search(r"epg_ripper_([A-Z]{2})", u))}
    pendientes = paises - cubiertos
    if not pendientes:
        return
    ahora = time.time()
    cache = META_AUTO.get("catalogo_epg", {})
    archivos = set(cache.get("archivos", ()))
    fallos = cache.get("fallos", 0)
    intento = cache.get("intento", cache.get("fecha", 0))
    if not 0 <= ahora - intento < espera_metadatos(86400, fallos):
        try:
            req = urllib.request.Request(BASE_EPG, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as f:
                catalogo = f.read(2_000_000).decode("utf-8", errors="replace")
            hallados = set(re.findall(r"epg_ripper_[A-Z0-9_]+\.xml\.gz", catalogo))
            if not hallados:
                raise ValueError("indice EPG vacio")
            archivos = hallados
            cache = {"fecha": ahora}
        except Exception as error:
            print(f"AVISO catalogo EPG: {error}")
            cache = {**cache, "fallos": min(fallos + 1, 6)}
        META_AUTO["catalogo_epg"] = {**cache, "intento": ahora, "archivos": sorted(archivos)}
    for pais in sorted(pendientes):
        codigos = ("UK", "GB") if pais == "UK" else (pais,)
        opciones = sorted(a for a in archivos if any(re.fullmatch(r"epg_ripper_" + c + r"\d+\.xml\.gz", a) for c in codigos))
        for archivo in opciones[:2]:
            url = BASE_EPG + archivo
            if url not in URLS_EPG:
                URLS_EPG.append(url)


# Una sola fuente britanica, solo si hay Golf UK o una necesidad UK existente.
nombres_para_epg = [l.rsplit(",", 1)[-1] for texto in (fuente_elcano, cuerpo_personal)
                    for l in texto.splitlines() if l.startswith("#EXTINF:") and "," in l]
necesita_golf_uk = any(es_golf_uk(n) for n in nombres_para_epg)
necesita_dardos_uk = any(es_dardos_uk(n) for n in nombres_para_epg)
SOLO_GOLF_UK = necesita_golf_uk and not necesita_dardos_uk and not any(
    pais_y_nombre(n)[0] == "UK" and not es_golf_uk(n) for n in nombres_para_epg)
if (necesita_golf_uk or necesita_dardos_uk) and URL_EPG_GOLF_UK not in URLS_EPG:
    URLS_EPG.append(URL_EPG_GOLF_UK)
descubrir_fuentes()


TITULOS_SIN_PROGRAMACION = {
    "SIN PROGRAMACION",
    "PROGRAMACION NO DISPONIBLE",
    "NO HAY PROGRAMACION",
    "DISFRUTA DE DAZN EN MOVISTAR PLUS",
}


def leer_guia_xmltv(archivo, ahora, ids_objetivo=None, dardos=None, franjas=None):
    canales, nombres, vigencia = {}, {}, {}
    raiz = None
    for evento, elemento in ET.iterparse(archivo, events=("start", "end")):
        if raiz is None:
            raiz = elemento
        if evento != "end":
            continue
        etiqueta = elemento.tag.rsplit("}", 1)[-1]
        if etiqueta == "channel":
            cid = (elemento.attrib.get("id") or "").strip()
            if cid and (ids_objetivo is None or cid in ids_objetivo):
                displays = [" ".join("".join(d.itertext()).split()) for d in elemento
                            if d.tag.rsplit("}", 1)[-1] == "display-name"]
                canales[cid] = displays
                nombres[cid] = {normalizar(texto) for texto in displays}
        elif etiqueta == "programme":
            cid = elemento.attrib.get("channel", "")
            if ids_objetivo is not None and cid not in ids_objetivo:
                raiz.clear()
                continue
            inicio = fecha_xmltv(elemento.attrib.get("start", ""))
            fin = fecha_xmltv(elemento.attrib.get("stop", ""))
            if cid and fin > ahora and 0 < inicio < ahora + 48 * 3600 and fin > inicio:
                campos = {}
                for hijo in elemento:
                    campo = hijo.tag.rsplit("}", 1)[-1]
                    if campo in ("title", "sub-title", "desc") or (
                        campo == "category" and dardos is not None and cid == ID_EPG_DARDOS_UK
                    ):
                        campos.setdefault(campo, set()).add(normalizar(" ".join("".join(hijo.itertext()).split())).strip(" ."))
                titulos = campos.get("title", set()) - TITULOS_SIN_PROGRAMACION - {""}
                etiquetas = nombres.get(cid, set())
                metadatos = (campos.get("sub-title", set()) | campos.get("desc", set())) - etiquetas - titulos - {""}
                if franjas is not None and inicio < ahora + 86400:
                    tramos = franjas.setdefault(cid, [])
                    tipo = int(bool(titulos - etiquetas))
                    if tramos and tramos[-1][2] == tipo and tramos[-1][0] <= inicio <= tramos[-1][1]:
                        tramos[-1][1] = max(tramos[-1][1], fin)
                    else:
                        tramos.append([inicio,fin,tipo])
                if titulos - etiquetas or (titulos and metadatos):
                    vigencia[cid] = max(vigencia.get(cid, 0), fin)
                    if dardos is not None and cid == ID_EPG_DARDOS_UK:
                        subtitulos = campos.get("sub-title", set())
                        categorias = campos.get("category", set())
                        descripciones = campos.get("desc", set())
                        # Las reposiciones de «The Greatest Final» omiten el deporte en el título.
                        # Solo se reconoce ese formato si la sinopsis identifica el Circus Tavern.
                        final_clasica = (
                            any(re.match(r"^THE GREATEST FINAL\b", t) for t in titulos)
                            and any(re.search(r"\bCIRCUS TAVERN\b", d) for d in descripciones)
                        )
                        if ("DARTS" in categorias or final_clasica or any(
                            re.search(r"\b(?:DARTS|WDC)\b", t) for t in titulos | subtitulos
                        )):
                            dardos.append((inicio, fin))
        else:
            continue
        raiz.clear()
    if not canales:
        raise ValueError("EPG sin canales")
    return canales, {cid: fin for cid, fin in vigencia.items() if cid in canales}


class LecturaEPGLimitada:
    """Limita el XML descomprimido y el tiempo de lectura de la fuente UK."""
    def __init__(self, archivo, limite, segundos):
        self.archivo = archivo
        self.restante = limite
        self.fin = time.monotonic() + segundos

    def read(self, n=-1):
        if time.monotonic() >= self.fin:
            raise TimeoutError("Tiempo maximo de lectura EPG UK superado")
        datos = self.archivo.read(min(n if n >= 0 else 65536, self.restante + 1))
        self.restante -= len(datos)
        if self.restante < 0:
            raise ValueError("Limite de tamano EPG UK superado")
        if time.monotonic() >= self.fin:
            raise TimeoutError("Tiempo maximo de lectura EPG UK superado")
        return datos


def descargar_guia_xmltv(respuesta, ahora, *, uk=False, ids_objetivo=None, dardos=None, franjas=None):
    def leer(datos):
        if uk:
            datos = LecturaEPGLimitada(datos, 80 * 1024 * 1024, 25)
        return leer_guia_xmltv(datos, ahora, ids_objetivo, dardos, franjas)
    with io.BufferedReader(respuesta) as datos:
        if datos.peek(2).startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=datos) as comprimido:
                return leer(comprimido)
        return leer(datos)


def red_no_accesible(error):
    """Detecta errores de ruta del sistema, incluso envueltos por urllib."""
    pendientes = [error]
    vistos = set()
    while pendientes:
        actual = pendientes.pop()
        if id(actual) in vistos:
            continue
        vistos.add(id(actual))
        if isinstance(actual, OSError):
            if (getattr(actual, "winerror", None) in (10050, 10051)
                    or getattr(actual, "errno", None) in (10050, 10051, errno.ENETDOWN, errno.ENETUNREACH)):
                return True
        for atributo in ("reason", "__cause__", "__context__"):
            siguiente = getattr(actual, atributo, None)
            if isinstance(siguiente, BaseException):
                pendientes.append(siguiente)
    return False


def cargar_ids_epg():
    """Lee IDs reales de XMLTV para completar tvg-id antes de escribir la M3U."""
    ahora = time.time()
    cache = {}
    try:
        cache = json.loads(CACHE_EPG.read_text(encoding="utf-8"))
    except Exception:
        pass
    anteriores = cache.get("por_fuente", {})
    registros = {}
    hubo_consulta = False
    destinos_sin_red = set()
    for url in URLS_EPG:
        previo = anteriores.get(url, {})
        es_guia_sky = url == URL_EPG_SKY_MX
        es_guia_uk = url == URL_EPG_GOLF_UK
        alcance_uk = "dardos" if es_guia_uk and necesita_dardos_uk else "golf" if SOLO_GOLF_UK else "completa"
        diario = urllib.parse.urlsplit(url).hostname in {"open-epg.com", "www.open-epg.com"}
        intervalo = 86400 if diario else 6 * 3600
        fallos = previo.get("fallos", int(bool(previo.get("fallo"))))
        espera = (INTERVALO_EPG_GOLF_UK if es_guia_uk else
                  intervalo if diario else espera_metadatos(intervalo, fallos))
        ultima_consulta = previo.get("intento", previo.get("fecha", 0))
        if diario:
            previo = {**previo, "frescura_maxima": intervalo}
        if url in (URL_EPG_SKY_MX, URL_EPG_ESPORT3):
            previo = {**previo, "complementaria": True}
        if ((es_guia_uk or diario or fallos or not FORZAR_METADATOS)
                and (not es_guia_uk or previo.get("alcance_uk") == alcance_uk)
                and (diario or (cache.get("version") == 2 and previo.get("analisis") == 2))
                and 0 <= ahora - float(ultima_consulta) < espera):
            registros[url] = previo
            continue
        hubo_consulta = True
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8 if es_guia_uk else 35) as respuesta:
                if es_guia_uk:
                    tamano = respuesta.headers.get("Content-Length")
                    if tamano and int(tamano) > 12 * 1024 * 1024:
                        raise ValueError("Fuente EPG UK demasiado grande")
                dardos = [] if es_guia_uk and necesita_dardos_uk else None
                franjas = {}
                canales_epg, vigencia = descargar_guia_xmltv(
                    respuesta, ahora, uk=es_guia_uk,
                    ids_objetivo=set(IDS_GOLF_UK) if es_guia_uk and SOLO_GOLF_UK else None,
                    dardos=dardos, franjas=franjas)
            if es_guia_uk and necesita_golf_uk and not any(cid in canales_epg for cid in IDS_GOLF_UK):
                raise ValueError("No se encontro Sky Sports Golf UK; se conserva la cache anterior")
            if es_guia_sky:
                if ID_EPG_SKY_MX not in canales_epg:
                    raise ValueError("La fuente de México no devolvió el canal Sky Sports 16")
                canales_epg = {ID_EPG_SKY_MX: canales_epg[ID_EPG_SKY_MX]}
                vigencia = {ID_EPG_SKY_MX: vigencia[ID_EPG_SKY_MX]} if ID_EPG_SKY_MX in vigencia else {}
            destinos_sin_red.clear()
            registros[url] = {"canales": canales_epg, "vigencia": vigencia, "fecha": ahora, "intento": ahora, "analisis": 2}
            registros[url]["franjas_v1"] = {k:v for k,v in franjas.items() if k in canales_epg}
            if dardos is not None:
                registros[url]["dardos"] = dardos
        except Exception as error:
            print(f"AVISO EPG: {url}: {error}", flush=True)
            if red_no_accesible(error):
                destinos_sin_red.add(urllib.parse.urlsplit(url).hostname)
                if len(destinos_sin_red) >= 2:
                    sys.exit("ERROR DE RED: Windows no tiene ruta hacia dos servidores EPG distintos. "
                             "Se cancela esta actualizacion antes de guardar listas o cache. "
                             "Comprueba la conexion a Internet; el siguiente ciclo volvera a intentarlo.")
            registros[url] = {**previo, "intento": ahora, "analisis": 2, "fallo": True, "fallos": min(fallos + 1, 6)}
            if previo.get("analisis") != 2:
                registros[url]["vigencia"] = {}
        if es_guia_uk:
            registros[url]["alcance_uk"] = alcance_uk
            registros[url]["frescura_maxima"] = 8 * 3600
        if diario:
            registros[url]["frescura_maxima"] = intervalo
        if url in (URL_EPG_SKY_MX, URL_EPG_ESPORT3):
            registros[url]["complementaria"] = True
    if registros and (hubo_consulta or registros != anteriores):
        try:
            CACHE_EPG.write_text(json.dumps({"version": 2, "timestamp": ahora, "fuentes": URLS_EPG, "por_fuente": registros}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    ids = set()
    nombres = {}
    candidatos = {}
    vigentes = set()
    for url in URLS_EPG:
        registro = registros.get(url, {})
        for cid, displays in registro.get("canales", {}).items():
            ids.add(cid)
            if registro.get("vigencia", {}).get(cid, 0) > ahora:
                vigentes.add(cid)
            for display in displays:
                clave = clave_canal(display)
                if clave:
                    nombres.setdefault(clave, cid)
                segura = clave_epg_segura(display)
                if segura:
                    candidatos.setdefault(segura, []).append(cid)
    # Si alguna fuente falla, conserva los IDs conocidos: no borres metadatos por una caida.
    if any(not registros.get(url, {}).get("canales") for url in URLS_EPG):
        ids.update(cache.get("ids", []))
        for clave, cid in cache.get("nombres", {}).items():
            nombres.setdefault(clave, cid)
    return ids, nombres, candidatos, vigentes


def buscar_id_epg(nombre):
    """Busca el ID XMLTV por nombre exacto y después por alias controlados."""
    clave = clave_canal(nombre)
    if identidad_orden_elcano(nombre) in EPG_SIN_FEED_CONFIRMADO:
        return None

    nba = re.fullmatch(r"NBA LEAGUE PASS(?: (\d+))?", clave_epg_segura(nombre))
    if nba:
        # Una señal sin número no identifica ninguno de los feeds numerados.
        cid = f"NBA.League.Pass.{nba[1]}.us2" if nba[1] else None
        return cid if cid in IDS_EPG_DISPONIBLES else None

    if es_golf_uk(nombre):
        # Identidad UK ya comprobada en el reproductor. Una guia temporalmente
        # inaccesible no invalida el ID del canal ni autoriza mezclar Italia.
        return ID_EPG_GOLF_UK

    if clave == "BEIN SPORTS 3 TR":
        return guia_regional_vigente("TR|BEIN SPORTS 3")
    preferidos = {
        "BEIN SPORTS TR": ("Beinsports.tr", "beIN.SPORTS.1.tr"),
        "BEIN SPORTS 2 TR": ("Beinsports.2.tr", "beIN.SPORTS.2.tr"),
        "SPORT TV+": ("SPORT.TV+.HD.pt", "PT | Sport TV +"),
    }
    for id_candidato in preferidos.get(clave, ()):
        if id_candidato in IDS_EPG_DISPONIBLES:
            return id_candidato

    exactos = epg_exactas_vigentes(nombre)
    regional = epg_internacional(nombre)
    if regional:
        return regional
    if pais_y_nombre(nombre)[0]:
        return None
    if len(exactos) == 1:
        return next(iter(exactos))
    if exactos:
        return None

    alias = {
        "ESPORT3": (
            "ESPORT 3",
            "TV3 ESPORTS",
            "ESPORT3 HD",
        ),
        "NBA ESPN": (
            "ESPN NBA",
            "NBA ON ESPN",
            "ESPN",
        ),
        "UFC": (
            "UFC",
            "UFC HD",
            "UFC TV",
            "UFC TV HD",
            "UFC FIGHT PASS",
            "UFC FIGHT PASS HD",
            "UFC NETWORK",
            "UFC NETWORK HD",
        ),
          "BEIN SPORTS 3 TR": (
            "BEIN SPORTS 3",
            "BEIN SPORTS 3 HD",
            "BEIN SPORTS 3 TURKEY",
        ),
        "POPULAR TV MURCIA": (
            "POPULAR TV REGION DE MURCIA",
            "POPULAR TV REGIÓN DE MURCIA",
        ),
        "BEIN SPORTS TR": (
            "BEIN SPORTS HABER",
            "BEIN SPORTS TR HD",
            "BEIN SPORTS TURKEY",
        ),
        "BEIN SPORTS 2 TR": (
            "BEIN SPORTS 2",
            "BEIN SPORTS 2 HD",
            "BEIN SPORTS 2 TURKEY",
        ),
        "DAZN LALIGA 3": (
            "DAZN LALIGA 3 HD",
            "DAZN LALIGA 3",
        ),
    }

    for candidato in alias.get(clave, ()):
        id_real = MAPA_EPG_NOMBRE.get(clave_canal(candidato))
        if id_real:
            return id_real

    if clave == "BEIN SPORTS 2 TR":
        for id_candidato in (
            "beIN.SPORTS.2.tr",
            "Beinsports.2.tr",
            "bein-sports-2-tr",
        ):
            if id_candidato in IDS_EPG_DISPONIBLES:
                return id_candidato

    if clave == "UFC":
        tokens = clave.split()
        candidatos = []
        for k, v in MAPA_EPG_NOMBRE.items():
            palabras = k.split()
            if len(palabras) >= len(tokens) and palabras[: len(tokens)] == tokens:
                candidatos.append((k, v))
        candidatos.sort(key=lambda item: (len(item[0]), item[0]))
        if candidatos:
            return candidatos[0][1]

    # No adivinar por prefijo: Canal 1 y Canal 2 pueden ser distintos.

    return None


BEIN_TURQUIA = {"BEIN SPORTS TR", "BEIN SPORTS 2 TR", "BEIN SPORTS 3 TR"}


def pais_sin_regla_fija(nombre):
    pais, _ = pais_y_nombre(nombre)
    return pais and pais != "ES" and clave_canal(nombre) not in BEIN_TURQUIA


def ajustar_id_con_epg(linea, nombre):
    """Asegura que tvg-id coincida con un channel id real de XMLTV."""
    if nombre_orden_elcano(nombre) == "M+ PLUS":
        linea = poner_atributo(linea, "tvg-id", TGV_ID_MOVISTAR_UNIFICADO)
        return poner_atributo(linea, "tvg-name", nombre) if IDS_EPG_DISPONIBLES else linea
    if es_golf_uk(nombre):
        return poner_atributo(linea, "tvg-id", ID_EPG_GOLF_UK)
    if not IDS_EPG_DISPONIBLES:
        return linea

    actual = re.search(
        r'tvg-id="([^"]*)"',
        linea,
        flags=re.IGNORECASE,
    )

    clave = clave_canal(nombre)
    if pais_sin_regla_fija(nombre):
        vigente = actual.group(1) if actual else ""
        incompatible = pais_epg_incompatible(nombre, vigente)
        if not vigente or vigente not in IDS_EPG_DISPONIBLES or incompatible:
            id_regional = epg_internacional(nombre) or guia_en_memoria(nombre)
            if id_regional or incompatible:
                linea = poner_atributo(linea, "tvg-id", id_regional or "")
        return poner_atributo(linea, "tvg-name", nombre)

    if clave in ("UFC", "BEIN SPORTS TR", "BEIN SPORTS 3 TR", "BEIN SPORTS 2 TR", "SPORT TV+"):
        id_real = buscar_id_epg(nombre)
        if id_real:
            linea = poner_atributo(linea, "tvg-id", id_real)
            return poner_atributo(linea, "tvg-name", nombre)

    if clave == "ESPORT3" and (not actual or actual.group(1) not in EPG_VIGENTES):
        registro = REGISTROS_EPG_AUTO.get(URL_EPG_ESPORT3, {})
        ahora = time.time()
        if (0 <= ahora - float(registro.get("fecha", 0)) < registro.get("frescura_maxima", 8 * 3600)
                and not registro.get("fallo")
                and registro.get("vigencia", {}).get("Esport3.es", 0) > ahora):
            linea = poner_atributo(linea, "tvg-id", "Esport3.es")
            return poner_atributo(linea, "tvg-name", nombre)

    if actual and actual.group(1) in IDS_EPG_DISPONIBLES:
        return poner_atributo(linea, "tvg-name", nombre)

    id_real = buscar_id_epg(nombre)

    if id_real:
        linea = poner_atributo(linea, "tvg-id", id_real)
        return poner_atributo(linea, "tvg-name", nombre)

    # Mantener el ID original si no se pudo confirmar otro.
    return poner_atributo(linea, "tvg-name", nombre)


IDS_EPG_DISPONIBLES, MAPA_EPG_NOMBRE, CANDIDATOS_EPG, EPG_VIGENTES = cargar_ids_epg()
try:
    REGISTROS_EPG_AUTO = json.loads(CACHE_EPG.read_text(encoding="utf-8")).get("por_fuente", {})
except Exception:
    REGISTROS_EPG_AUTO = {}


def registros_epg_recientes(ahora):
    return (
        registro for registro in REGISTROS_EPG_AUTO.values()
        if not registro.get("fallo")
        and registro.get("intento", registro.get("fecha", 0)) <= registro.get("fecha", 0)
        and 0 <= ahora - registro.get("fecha", 0) < registro.get("frescura_maxima", 8 * 3600)
    )


def guia_regional_vigente(clave):
    ahora = time.time()
    for cid in GUIAS_REGIONALES.get(clave, ()):
        for url in URLS_EPG:
            r = REGISTROS_EPG_AUTO.get(url, {})
            fecha = r.get("fecha", 0)
            if r.get("fallo") or r.get("intento", fecha) > fecha or not 0 <= ahora - fecha < r.get("frescura_maxima", 28800):
                continue
            if r.get("vigencia", {}).get(cid, 0) <= ahora:
                continue
            alias = {clave_epg_segura(d) for d in r.get("canales", {}).get(cid, ())}
            if clave.startswith("TR|"):
                if url.endswith("/epg_ripper_TR1.xml.gz") and alias & {"BEINSPORTS 3", "BEIN SPORTS 3"}:
                    return cid
            elif alias & {clave, "POPULAR TV REGION DE MURCIA"}:
                return cid
    return None


GUIAS_REGIONALES = {
    "TR|BEIN SPORTS 3": ("Beinsports.3.tr", "beIN.SPORTS.3.tr"),
    "ES|POPULAR TV REGION DE MURCIA": ("Popular TV Región de Murcia", "Popular.TV.Región.de.Murcia.es"),
}


def epg_internacional(nombre):
    if clave_epg_segura(nombre) in GUIAS_REGIONALES:
        return guia_regional_vigente(clave_epg_segura(nombre))
    pais, nombre_limpio = pais_y_nombre(nombre)
    if not pais:
        return None
    codigos = ("UK", "GB") if pais == "UK" else (pais,)
    clave = clave_epg_segura(nombre).removeprefix(f"{pais}|")
    encontrados, explicitos = set(), set()
    ahora = time.time()
    for url, registro in REGISTROS_EPG_AUTO.items():
        if url not in URLS_EPG:
            continue
        regional = any(re.search(r"epg_ripper_" + c + r"\d+\.xml\.gz$", url) for c in codigos)
        fecha = float(registro.get("fecha", 0))
        if (registro.get("fallo") or registro.get("intento", fecha) > fecha
                or not 0 <= ahora - fecha < registro.get("frescura_maxima", 8 * 3600)):
            continue
        vigencia = registro.get("vigencia", {})
        for cid, displays in registro.get("canales", {}).items():
            if float(vigencia.get(cid, 0)) <= ahora or pais_epg_incompatible(nombre, cid):
                continue
            alias = {clave_epg_segura(d) for d in displays}
            if regional and (clave in alias or f"{pais}|{clave}" in alias):
                encontrados.add(cid)
            if f"{pais}|{clave}" in alias:
                explicitos.add(cid)
    candidatos = encontrados or explicitos
    return next(iter(candidatos)) if len(candidatos) == 1 else None

def pais_epg_incompatible(nombre, cid):
    pais, _ = pais_y_nombre(nombre)
    sufijo = re.search(r"\.([a-z]{2})\d*$", cid, re.IGNORECASE)
    if not pais or not sufijo:
        return False
    declarado = sufijo[1].upper()
    if declarado == "GB":
        declarado = "UK"
    return declarado in PAISES_EPG and declarado != pais


@lru_cache(maxsize=16384)
def epg_exactas_vigentes(nombre):
    clave = clave_epg_segura(nombre)
    if pais_y_nombre(nombre)[0]:
        regional = epg_internacional(nombre)
        return frozenset((regional,)) if regional else frozenset()
    candidatos = set(CANDIDATOS_EPG.get(clave, ()))
    ahora = time.time()
    return frozenset(
        cid for registro in registros_epg_recientes(ahora)
        for cid in candidatos
        if registro.get("vigencia", {}).get(cid, 0) > ahora
        and not pais_epg_incompatible(nombre, cid)
        and any(clave_epg_segura(alias) == clave for alias in registro.get("canales", {}).get(cid, ()))
    )


EPG_MEMORIA = META_AUTO.get("epg_por_identidad", {})
if not isinstance(EPG_MEMORIA, dict):
    EPG_MEMORIA = {}


def guia_en_memoria(nombre):
    cid = EPG_MEMORIA.get(clave_epg_segura(nombre))
    return cid if isinstance(cid, str) and not pais_epg_incompatible(nombre, cid) else None


def identidad_disney_laliga(nombre):
    return bool(re.fullmatch(r"DISNEY\s*\+\s*LALIGA \d+(?: OP \d+)?", clave_epg_segura(nombre)))


def logo_mplus_ajeno(nombre, logo):
    recurso = urllib.parse.unquote(urllib.parse.urlsplit(logo or "").path).rsplit("/", 1)[-1]
    return identidad_disney_laliga(nombre) and recurso.casefold().startswith(("m+ laliga", "movistar laliga"))


EPG_VARIANTES, LOGOS_VARIANTES, EPG_PERSONALES = {}, {}, {}


def registrar_metadatos_variantes(texto, *, logos=True, guias=None):
    if guias is None:
        guias = EPG_VARIANTES
    for linea in texto.splitlines():
        if not linea.startswith("#EXTINF:") or "," not in linea:
            continue
        cabecera, nombre = linea.rsplit(",", 1)
        if re.fullmatch(r"OFF(?:\s*\*{1,2})?", nombre.strip(), re.IGNORECASE):
            continue
        clave = clave_epg_segura(nombre)
        atributos = dict(re.findall(r'([\w-]+)="([^"]*)"', cabecera))
        guia, logo = atributos.get("tvg-id"), atributos.get("tvg-logo")
        if (guia in IDS_EPG_DISPONIBLES and not pais_epg_incompatible(nombre, guia)
                and (guias is EPG_PERSONALES or guia in epg_exactas_vigentes(nombre)
                     or guia == guia_en_memoria(nombre))
                and atributos.get("epg-provisional") != "1"
                and atributos.get("epg-senal-sin-verificar") != "1"):
            guias.setdefault(clave, set()).add(guia)
        if logos and logo and logo.startswith(("https://", "http://")) and not logo_mplus_ajeno(nombre, logo):
            LOGOS_VARIANTES.setdefault(clave, set()).add(logo)


registrar_metadatos_variantes(contenido_casa)
registrar_metadatos_variantes(cuerpo_personal, logos=False, guias=EPG_PERSONALES)
registrar_metadatos_variantes(fuente_elcano, logos=False)
CATALOGO_LOGOS = None
CATALOGOS_LOGOS_ACTUALES = None
LOGOS_MEMORIA = META_AUTO.get("logos_exactos", {})
LOGOS_INTENTADOS = set()
LOGOS_COMPROBADOS = {}
LOGOS_FALLIDOS = {url: datos for url, datos in META_AUTO.get("logos_fallidos", {}).items()
                 if 0 <= time.time() - datos["intento"] < 2 * 86400}


def catalogos_para_logos():
    global CATALOGOS_LOGOS_ACTUALES
    if CATALOGOS_LOGOS_ACTUALES is None:
        from mantenimiento_iptv import actualizar_catalogos_logos
        CATALOGOS_LOGOS_ACTUALES = actualizar_catalogos_logos(
            META_AUTO.get("catalogos_logos", {}), forzar=FORZAR_METADATOS
        )
        META_AUTO["catalogos_logos"] = CATALOGOS_LOGOS_ACTUALES
    return CATALOGOS_LOGOS_ACTUALES


def es_laliga_tv_bar(nombre):
    return clave_epg_segura(nombre).removeprefix("ES|") in {"M+ LALIGA BAR", "M+ LALIGA TV BAR", "LALIGA TV BAR"}


def logo_automatico(nombre, *, descartar="", tvg_id=""):
    global CATALOGO_LOGOS
    clave = clave_epg_segura(nombre)
    if nombre_orden_elcano(nombre) == "GOL TV":
        return None
    if not clave or re.fullmatch(r"OFF(?:\s*\*{1,2})?", nombre.strip(), re.IGNORECASE):
        return None
    from mantenimiento_iptv import comprobar_logo, logo_directo
    def verificar(enlace, conservar_verificado=False):
        if enlace not in LOGOS_COMPROBADOS:
            LOGOS_COMPROBADOS[enlace] = comprobar_logo(enlace, calidad=True)
        estado = LOGOS_COMPROBADOS[enlace]
        if estado == "ok":
            LOGOS_MEMORIA[clave] = enlace
            return True
        return conservar_verificado and estado == "desconocido"

    if es_laliga_tv_bar(nombre):
        enlace = f"{PICONS_BASE}/LaLiga%20TV%20BAR.png"
        if enlace != descartar and verificar(enlace, LOGOS_MEMORIA.get(clave) == enlace):
            return enlace
        return None

    equivalentes = {u for u in LOGOS_VARIANTES.get(clave, set()) if logo_directo(u)} - {descartar}
    if len(equivalentes) == 1:
        enlace = next(iter(equivalentes))
        if verificar(enlace, LOGOS_MEMORIA.get(clave) == enlace):
            return enlace
    previo = LOGOS_MEMORIA.get(clave, "")
    if not equivalentes and previo != descartar and logo_directo(previo) and not logo_mplus_ajeno(nombre, previo):
        if verificar(previo, conservar_verificado=True):
            return previo
    if CATALOGO_LOGOS is None:
        CATALOGO_LOGOS = {}
        try:
            from mantenimiento_iptv import CATALOGOS_LOGOS, url_logo_catalogado
            catalogos = catalogos_para_logos()
        except ImportError:
            catalogos = {}
        for repo, catalogo in catalogos.items():
            rama, _ = CATALOGOS_LOGOS[repo]
            for ruta in catalogo.get("archivos", {}):
                base = Path(ruta).stem
                if repo.startswith("tv-logo"):
                    base = re.sub(r"-[a-z]{2}$", "", base).replace("-", " ")
                k = clave_epg_segura(base)
                CATALOGO_LOGOS.setdefault(k, []).append(url_logo_catalogado(repo, rama, ruta))
    pais, limpio = pais_y_nombre(nombre)
    opciones = list(dict.fromkeys(CATALOGO_LOGOS.get(clave, [])))
    if pais:
        # El sufijo ISO del archivo identifica el pais, tambi?n en cat?logos
        # con subcarpetas HD o pa?ses que no estaban en el mapa fijo.
        codigos = {"uk", "gb"} if pais in ("UK", "GB") else {pais.lower()}
        opciones = list(dict.fromkeys(
            u for u in (*opciones, *CATALOGO_LOGOS.get(clave.removeprefix(f"{pais}|"), []))
            if (m := re.search(r"-([a-z]{2})\.png$", urllib.parse.unquote(u), re.I))
            and "/tv-logo/tv-logos/" in u and m[1].lower() in codigos
        ))
    if not opciones and tvg_id and epg_exactas_vigentes(nombre) == {tvg_id}:
        # Un alias de la misma señal en una guía reciente puede coincidir con
        # el catálogo; se mantienen los controles de país y ambigüedad.
        ahora = time.time()
        guias = registros_epg_recientes(ahora)
        prefijo = f"{pais}|"
        aliases = {
            clave_epg_segura(alias).removeprefix(prefijo)
            for registro in guias if registro.get("vigencia", {}).get(tvg_id, 0) > ahora
            for alias in registro.get("canales", {}).get(tvg_id, ())
            if pais_y_nombre(alias)[0] in (None, pais)
        }
        sufijo = re.search(r"\.([a-z]{2})$", tvg_id, re.I)
        pais_logo = pais or (sufijo[1].upper() if sufijo else "")
        if pais_logo:
            codigos = {"uk", "gb"} if pais_logo in ("UK", "GB") else {pais_logo.lower()}
            opciones = list(dict.fromkeys(
                url for alias in sorted(aliases) for url in CATALOGO_LOGOS.get(alias, ())
                if "/tv-logo/tv-logos/" in url
                and (m := re.search(r"-([a-z]{2})\.png$", urllib.parse.unquote(url), re.I))
                and m[1].lower() in codigos
            ))
    opciones = [url for url in opciones if url != descartar]
    if not pais and len(opciones) > 1 and epg_exactas_vigentes(nombre) == {tvg_id}:
        sufijo = re.search(r"\.([a-z]{2})$", tvg_id, re.I)
        if sufijo:
            codigo = sufijo[1].lower()
            codigos = {"uk", "gb"} if codigo in ("uk", "gb") else {codigo}
            nacionales = [
                url for url in opciones
                if "/tv-logo/tv-logos/" in url
                and (m := re.search(r"-([a-z]{2})\.png$", urllib.parse.unquote(url), re.I))
                and m[1].lower() in codigos
            ]
            if nacionales:
                opciones = nacionales
    from mantenimiento_iptv import referencia_logo
    catalogos = CATALOGOS_LOGOS_ACTUALES or {}
    if len(opciones) > 1:
        # Los catálogos repiten imágenes idénticas en países distintos.
        # Resolver solo si todas las URL apuntan al mismo objeto verificado.
        huellas = set()
        for enlace in opciones:
            ref = referencia_logo(enlace, {})
            huella = catalogos.get(ref[0], {}).get("archivos", {}).get(ref[1], "") if ref else ""
            if not isinstance(huella, str) or not re.fullmatch(r"[a-f0-9]{40}", huella):
                return None
            huellas.add(huella)
        if len(huellas) != 1:
            return None
        opciones = sorted(opciones)
    consultas = 0
    for enlace in opciones:
        if enlace in LOGOS_INTENTADOS:
            continue
        ref = referencia_logo(enlace, {})
        revision = catalogos.get(ref[0], {}).get("commit") if ref else None
        anterior = LOGOS_FALLIDOS.get(enlace, {})
        fallos = anterior.get("fallos", 0) if anterior.get("revision") == revision else 0
        ahora = time.time()
        if fallos and 0 <= ahora - anterior["intento"] < espera_metadatos(86400, fallos):
            continue
        if consultas >= 2:
            break
        consultas += 1
        LOGOS_INTENTADOS.add(enlace)
        if verificar(enlace):
            LOGOS_FALLIDOS.pop(enlace, None)
            return enlace
        LOGOS_FALLIDOS[enlace] = {"revision": revision, "intento": ahora, "fallos": min(fallos + 1, 6)}
    return None


# Reutilizar el EPG NBA personal si coincide exactamente el ID AceStream.
MAPA_NBA_PERSONAL_HASH = {}
lineas_personales_nba = cuerpo_personal.splitlines()
for pos, linea_nba in enumerate(lineas_personales_nba[:-1]):
    if linea_nba.startswith("#EXTINF:") and "NBA LEAGUE PASS" in normalizar(linea_nba.rsplit(",", 1)[-1]):
        id_nba = re.search(r'tvg-id="(NBA\.League\.Pass\.\d+\.us2)"', linea_nba, flags=re.IGNORECASE)
        hash_nba = re.search(r"([0-9a-fA-F]{40})", lineas_personales_nba[pos + 1])
        if id_nba and hash_nba:
            MAPA_NBA_PERSONAL_HASH[hash_nba.group(1).lower()] = id_nba.group(1)



def poner_atributo(linea, atributo, valor):
    patron = rf'{re.escape(atributo)}="[^"]*"'

    if re.search(patron, linea, flags=re.IGNORECASE):
        return re.sub(
            patron,
            f'{atributo}="{valor}"',
            linea,
            count=1,
            flags=re.IGNORECASE,
        )

    return linea.replace("#EXTINF:-1", f'#EXTINF:-1 {atributo}="{valor}"', 1)


def es_sky_laliga(nombre):
    # Solo esta identidad: no incluye otros canales SKY, paises ni numeraciones.
    return clave_epg_segura(nombre) == "SKY SPORTS LALIGA"


def asignar_epg_sky_laliga(linea, nombre):
    if not es_sky_laliga(nombre):
        return linea
    linea = poner_atributo(linea, "tvg-id", ID_EPG_SKY_MX)
    linea = re.sub(r'\s+epg-provisional="1"', "", linea, flags=re.IGNORECASE)
    if nombre.rstrip().endswith("**"):
        linea = poner_atributo(linea, "epg-senal-sin-verificar", "1")
    return linea


def quitar_atributo(linea, atributo):
    linea = re.sub(rf'\s*{re.escape(atributo)}="[^"]*"', "", linea, flags=re.IGNORECASE)
    linea = re.sub(r"\s+", " ", linea)
    return linea.replace("#EXTINF:-1 ", "#EXTINF:-1 ")


def limpiar_y_forzar_movistar(linea):
    linea = quitar_atributo(linea, "tvg-id")
    linea = quitar_atributo(linea, "tvg-logo")
    nuevo_sufijo = (
        f'tvg-id="{TGV_ID_MOVISTAR_UNIFICADO}" tvg-logo="{URL_LOGO_PERSONAL}"'
    )
    return linea.replace("#EXTINF:-1", f"#EXTINF:-1 {nuevo_sufijo}", 1)


def limpiar_logo_si_es_sucio(linea):
    coincidencia = re.search(r'tvg-logo="([^"]*)"', linea, flags=re.IGNORECASE)
    if not coincidencia:
        return linea
    logo_actual = coincidencia.group(1).lower()
    if any(sucio in logo_actual for sucio in DOMINIOS_SUCIOS):
        return quitar_atributo(linea, "tvg-logo")
    return linea


def numero_canal(nombre):
    coincidencia = re.search(r"\b([1-9])\b", nombre)
    if coincidencia:
        return int(coincidencia.group(1))
    return 0


def calidad_canal(nombre):
    if re.search(r"\b(?:4K|2160P|UHD)\b", nombre):
        return 0
    if re.search(r"\b(?:1080P|1080|FHD)\b", nombre):
        return 1
    if re.search(r"\b(?:720P|720|HD)\b", nombre):
        return 2
    return 3


# ==========================================================
# ORDEN ESTRICTO DE CANALES
# ==========================================================


def identidad_orden(nombre):
    n = normalizar(nombre)
    n = re.sub(r"\b(?:2160P|1080P|720P|4K|FHD|UHD|HD|SD)\b|[*⭐️]", " ", n)
    n = re.sub(r"\(\s*\)|\[\s*\]", " ", n)
    return " ".join(n.replace("LA LIGA", "LALIGA").replace("FORMULA 1", "F1").split())


def orden_natural(nombre):
    return tuple((1, int(p)) if p.isdigit() else (0, p) for p in re.split(r"(\d+)", nombre) if p)


def prioridad_canal(canal):
    nombre = normalizar(canal["nombre"])
    base = identidad_orden(nombre)
    calidad = calidad_canal(nombre)
    estrellas = len(re.search(r"\*+$", nombre).group()) if re.search(r"\*+$", nombre) else 0
    def clave(familia, cadena=0):
        return (familia, cadena, orden_natural(base), calidad, estrellas, canal["indice"])

    if nombre.startswith(("MOVISTAR PLUS", "MOVISTAR+")):
        return clave(0)
    if re.search(r"\bM\+\s*0\b", nombre):
        return clave(1)
    if ("LALIGA" in nombre or "LA LIGA" in nombre) and "HYPERMOTION" not in nombre:
        return clave(2, 0 if nombre.startswith("M+") else 1 if "DAZN" in nombre else 2)
    if "CAMPEONES" in nombre or "CHAMPIONS" in nombre:
        return clave(3)
    if "DEPORTES" in nombre and "BALONCESTO" not in nombre:
        return clave(4)
    if re.search(r"\bF1\b", nombre) or "FORMULA 1" in nombre:
        return clave(5, 0)
    if "MOTOGP" in nombre:
        return clave(5, 1 if nombre.startswith("DAZN") else 2 if nombre.startswith("SKY") else 3)
    if "DAZN" in nombre and not any(p in nombre for p in ("F1", "FORMULA", "MOTOGP", "LALIGA", "LA LIGA", "BALONCESTO")):
        return clave(6)
    if "VAMOS" in nombre:
        return clave(7)
    if "HYPERMOTION" in nombre:
        return clave(8)
    if "RFEF" in nombre or "PRIMERA FEDERACION" in nombre:
        return clave(9)
    if "GOLF" in nombre:
        return clave(10, 0 if nombre.startswith("M+") else 1 if nombre.startswith("SKY SPORTS ") else 2 if nombre.startswith("SKY SPORT ") else 3)
    if "EUROSPORT" in nombre:
        return clave(10, 4)
    if "TENIS" in nombre or "TENNIS" in nombre:
        return clave(10, 5)
    if "SPORT TV" in nombre:
        return clave(10, 6)
    if "BALONCESTO" in nombre or nombre.startswith("NBA"):
        return clave(12, 0 if nombre.startswith("M+") else 1 if nombre.startswith("DAZN") else 2 if nombre.startswith("NBA") else 3)
    if es_tdt_abierto(nombre):
        return clave(13)
    return clave(11)


def es_tdt_abierto(nombre):
    canales_abiertos = (
        "CUATRO",
        "TELECINCO",
        "TELEDEPORTE",
        "ESPORT3",
        "A PUNT",
        "APUNT",
        "LA 1",
        "LA 2",
        "LA 3",
        "TVE",
        "ANTENA 3",
        "ANTENA3",
        "LA SEXTA",
        "LASEXTA",
        "REAL MADRID TV",
        "ONETORO",
        "ONE TORO",
    )
    return any(canal in nombre for canal in canales_abiertos)


PICONS_BASE = "https://raw.githubusercontent.com/davidmuma/picons_dobleM/master/icon"
TV_LOGOS_ES = "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/spain"
TV_LOGOS_US = "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/united-states"
TV_LOGOS_IT = "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/italy/hd"
TV_LOGOS_TR = "https://raw.githubusercontent.com/tv-logo/tv-logos/refs/heads/main/countries/turkey"


def resolver_tvg_id(nombre_norm, nombre_original, id_por_defecto):
    candidatos = EPG_PERSONALES.get(clave_epg_segura(nombre_original or nombre_norm), set())
    return next(iter(candidatos)) if len(candidatos) == 1 else id_por_defecto


def aplicar_logo_y_epg(linea, nombre_norm, nombre_original="", *, solo_epg=False):
    linea = limpiar_logo_si_es_sucio(linea)
    nombre = nombre_original or nombre_norm
    if pais_sin_regla_fija(nombre):
        return linea
    pais, sin_pais = pais_y_nombre(nombre)
    base_canal = re.sub(r"\s+OP\.\s*\d+$", "", clave_canal(sin_pais if pais == "ES" else nombre))

    # Nuevas numeraciones: no heredar el EPG/logo del canal principal por
    # una regla historica con rango limitado. Se mantiene la ficha de origen
    # y el buscador posterior solo completa por identidad exacta.
    limites_manuales = (
        (r'DAZN BALONCESTO', 3), (r'M\+ BALONCESTO', 10),
        (r'M\+ LIGA DE CAMPEONES', 9), (r'M\+ DEPORTES', 8),
        (r'M\+ LALIGA', 10), (r'DAZN LALIGA', 10),
        (r'LALIGA TV HYPERMOTION', 10), (r'M\+ VAMOS', 10),
        (r'EUROSPORT', 10), (r'M\+ GOLF', 2),
    )
    for familia, limite in limites_manuales:
        numerado = re.fullmatch(familia + r' (\d+)', base_canal)
        if numerado and int(numerado[1]) > limite:
            return linea

    # La señal de hostelería tiene su propio logo, aunque su nombre incluya M+ LaLiga.
    if es_laliga_tv_bar(nombre):
        if not re.search(r'\btvg-id="[^"]+"', linea, re.I):
            linea = poner_atributo(linea, "tvg-id", ID_EPG_LALIGA_BAR)
        logo = None if solo_epg else logo_automatico(nombre)
        return poner_atributo(linea, "tvg-logo", logo) if logo else linea

    if nombre_orden_elcano(nombre) == "M+ PLUS":
        return poner_atributo(linea, "tvg-logo", URL_LOGO_PERSONAL)

    if re.search(r"\bM\+\s*0\b", nombre_norm) or (
        nombre_norm.startswith("MOVISTAR PLUS") or nombre_norm.startswith("MOVISTAR+")
    ):
        return limpiar_y_forzar_movistar(linea)

    if re.fullmatch(r"(?:M\+\s*)?LIGA DE CAMPEONES(?: [2-9])?|M\+\s*CHAMPIONS(?: [2-9])?", base_canal):
        for num in range(9, 1, -1):
            if base_canal.endswith(f" {num}"):
                tvg_id = resolver_tvg_id(
                    nombre_norm, nombre_original, f"M+ Liga de Campeones {num}"
                )
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/M%2B%20Liga%20de%20Campeones%20{num}.png",
                )
        tvg_id = resolver_tvg_id(
            nombre_norm, nombre_original, "M+ Liga de Campeones HD"
        )
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/M%2B%20Liga%20de%20Campeones.png",
        )

    if "HYPERMOTION" in nombre_norm:
        for num in range(10, 1, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                tvg_id = resolver_tvg_id(
                    nombre_norm, nombre_original, f"LaLiga TV Hypermotion {num}"
                )
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/LaLiga%20TV%20Hypermotion%20{num}.png",
                )
        tvg_id = resolver_tvg_id(
            nombre_norm, nombre_original, "LaLiga TV Hypermotion HD"
        )
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/LaLiga%20TV%20Hypermotion.png",
        )

    if "DAZN LALIGA" in nombre_norm or "DAZN LA LIGA" in nombre_norm:
        for num in range(10, 1, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                defecto = f"DAZN LaLiga {num} HD" if num == 2 else f"DAZN LaLiga {num}"
                tvg_id = resolver_tvg_id(nombre_norm, nombre_original, defecto)
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/DAZN%20LaLiga%20{num}.png",
                )
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN LaLiga HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/DAZN%20LaLiga.png",
        )

    if (
        ("LALIGA" in nombre_norm or "LA LIGA" in nombre_norm)
        and "HYPERMOTION" not in nombre_norm
        and "DAZN" not in nombre_norm
        and "SKY" not in nombre_norm
        and not re.search(r"\bBAR\b", nombre_norm)
    ):
        for num in range(10, 1, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                defecto = f"M+ LaLiga {num} HD" if num == 2 else f"M+ LaLiga {num}"
                tvg_id = resolver_tvg_id(nombre_norm, nombre_original, defecto)
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/M%2B%20LaLiga%20{num}.png",
                )
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "M+ LaLiga HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/M%2B%20LaLiga.png",
        )

    if "VAMOS" in nombre_norm:
        for num in range(10, 1, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                tvg_id = resolver_tvg_id(
                    nombre_norm, nombre_original, f"M+ Vamos {num}"
                )
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/M%2B%20Vamos%20{num}.png",
                )
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "M+ Vamos HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/M%2B%20Vamos.png",
        )

    dazn = re.fullmatch(r"DAZN ([1-9]|10)", base_canal)
    if dazn:
        num = dazn[1]
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, f"DAZN {num} HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20{num}.png")

    if "EUROSPORT" in nombre_norm:
        for num in range(10, 0, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                defecto = f"Eurosport {num} HD" if num == 1 else f"Eurosport {num}"
                tvg_id = resolver_tvg_id(nombre_norm, nombre_original, defecto)
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/Eurosport%20{num}.png",
                )
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Eurosport")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/Eurosport.png",
        )

    if re.fullmatch(r"M\+\s*DEPORTES [1-8]", base_canal):
        for num in range(8, 0, -1):
            if base_canal.endswith(f" {num}"):
                defecto = (
                    f"M+ Deportes {num} HD" if num == 2 else f"M+ Deportes {num}"
                )
                tvg_id = resolver_tvg_id(nombre_norm, nombre_original, defecto)
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/M%2B%20Deportes%20{num}.png",
                )

    if re.fullmatch(r"(?:M\+\s*)?GOLF\s*2", base_canal):
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "M+ Golf 2 HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/M%2B%20Golf%202.png"
        )
    if re.fullmatch(r"(?:M\+\s*)?GOLF", base_canal):
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "M+ Golf HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/M%2B%20Golf.png")

    if "DAZN BALONCESTO 3" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN Baloncesto 3")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20Baloncesto%203.png"
        )
    if "DAZN BALONCESTO 2" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN Baloncesto 2")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20Baloncesto%202.png"
        )
    if "DAZN BALONCESTO" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN Baloncesto")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20Baloncesto.png"
        )
    if "BALONCESTO" in nombre_norm and "DAZN" not in nombre_norm:
        for num in range(10, 1, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                tvg_id = resolver_tvg_id(
                    nombre_norm, nombre_original, f"M+ Baloncesto {num}"
                )
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/M%2B%20Baloncesto%20{num}.png",
                )
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "M+ Baloncesto")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/M%2B%20Baloncesto.png"
        )

    if "UFC" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "UFC")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_US}/ufc-us.png")
    if "SKY SPORT MOTOGP" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Sky Sport MotoGP")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{TV_LOGOS_IT}/sky-sport-motogp-hd-it.png"
        )
    if "SKY SPORT TENNIS" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Sky Sport Tennis")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{TV_LOGOS_IT}/sky-sport-tennis-hd-it.png"
        )
    if "NBA LEAGUE PASS" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "NBA League Pass")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{TV_LOGOS_US}/nba-league-pass-hz-us.png"
        )
    if "NBA ESPN" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "NBA ESPN")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_US}/espn-us.png")
    if "ONETORO" in nombre_norm or "ONE TORO" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Onetoro")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/Onetoro.png")
    if "RFEF" in nombre_norm or "PRIMERA FEDERACION" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Primera Federación")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/Primera%20Federaci%C3%B3n.png"
        )
    if base_canal == "DAZN F1":
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN F1 HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20F1.png")
    if base_canal == "DAZN MOTOGP":
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN MotoGP")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20MotoGP.png")
    if "BEIN SPORTS 3 TR" in nombre_norm or (
        "BEIN SPORTS 3" in nombre_norm and "TR" in nombre_norm
    ):
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Bein Sports 3 TR")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/beIN%20SPORTS%203.png"
        )

    if "BEIN SPORTS TR" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Bein Sports TR")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", "https://i.ibb.co/3fPVPLL/Bein1.png"
        )
    if "BEIN SPORTS 2 TR" in nombre_norm or (
        "BEIN SPORTS 2" in nombre_norm and "TR" in nombre_norm
    ):
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Bein Sports 2 TR")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            "https://cdn.bein.com/mena/wp-content/uploads/sites/3/2020/06/HD2-1.png",
        )
    if "TENNIS CHANNEL" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Tennis Channel")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/Tennis%20Channel.png"
        )
    if "SKY SPORTS LALIGA" in nombre_norm or "SKY SPORTS LA LIGA" in nombre_norm:
        if es_sky_laliga(nombre_original or nombre_norm):
            return poner_atributo(linea, "tvg-id", ID_EPG_SKY_MX)
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "SKY Sports LaLiga")
        return poner_atributo(linea, "tvg-id", tvg_id)
    if "SPORT TV" in nombre_norm:
        if re.fullmatch(r"SPORT TV\s*4", base_canal):
            return linea
        if re.fullmatch(r"SPORT TV\s*3", base_canal):
            tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Sport TV 3")
            return poner_atributo(linea, "tvg-id", tvg_id)
        if "+" in nombre_norm or "PLUS" in nombre_norm:
            tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Sport TV+")
            linea = poner_atributo(linea, "tvg-id", tvg_id)
            return poner_atributo(linea, "tvg-logo", "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/portugal/sport-tv-mais-pt.png")
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Sport TV")
        return poner_atributo(linea, "tvg-id", tvg_id)

    if "TELEDEPORTE" in nombre_norm or re.search(r"\bTDP\b", nombre_norm):
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Teledeporte")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/Teledeporte.png")
    if "CUATRO" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Cuatro HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_ES}/cuatro-es.png")
    if "TELECINCO" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Telecinco HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_ES}/telecinco-es.png")
    if "REAL MADRID TV" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Real Madrid TV")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{TV_LOGOS_ES}/real-madrid-tv-es.png"
        )
    if "ESPORT3" in nombre_norm or "ESPORT 3" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Esport3")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_ES}/esport-3-es.png")
    if "A PUNT" in nombre_norm or "APUNT" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "À Punt")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_ES}/a-punt-es.png")

    return linea


ALIAS_IDENTIDAD_EPG_ELCANO = {
    "M+ PLUS": "MOVISTAR PLUS", "M+ 0": "MOVISTAR PLUS",
    "ESPORT 3": "ESPORT3", "ONE TORO": "ONETORO", "ONETORO TV": "ONETORO",
    "SKY SPORTS MAIN EVENT": "UK|SKY SPORTS MAIN EVENT",
    "ES|POPULAR TV MURCIA": "POPULAR TV REGION DE MURCIA",
}


def identidad_epg_elcano(nombre):
    # Solo se retira la etiqueta de procedencia conocida. Se mantienen los diales y el país.
    base = re.sub(r"\s*\[SHICKAT\]\s*$", "", nombre, flags=re.I)
    if es_laliga_tv_bar(base):
        return "LALIGA TV BAR"
    clave = clave_epg_segura(base)
    return ALIAS_IDENTIDAD_EPG_ELCANO.get(clave, clave)


@lru_cache(maxsize=16384)
def epg_acreditada_elcano(nombre, cid):
    """Acredita la identidad por el XMLTV o una equivalencia ya comprobada."""
    if not cid or pais_epg_incompatible(nombre, cid):
        return False
    clave = identidad_epg_elcano(nombre)
    if not clave:
        return False
    nombres = {
        alias for url in URLS_EPG for alias in REGISTROS_EPG_AUTO.get(url, {}).get("canales", {}).get(cid, ())
    }
    if es_sky_laliga(nombre) and cid == ID_EPG_SKY_MX:
        return "Sky Sports 16.mx" in nombres
    if clave in GUIAS_REGIONALES:
        return cid in GUIAS_REGIONALES[clave] and (not nombres or any(
            identidad_epg_elcano(alias) in ({"BEINSPORTS 3", "BEIN SPORTS 3", clave}
            if clave.startswith("TR|") else {clave, "POPULAR TV REGION DE MURCIA"}) for alias in nombres))
    if any(identidad_epg_elcano(alias) == clave for alias in nombres):
        return True
    if pais_y_nombre(nombre)[0] and epg_internacional(nombre) == cid:
        return True
    # Si falta la guía, se puede conservar la última identidad exacta acreditada.
    return not nombres and guia_en_memoria(nombre) == cid


def aplicar_epg_origen(linea, nombre_norm, nombre):
    """Usa los metadatos de origen y las reglas antiguas solo como candidatos."""
    if es_laliga_tv_bar(nombre):
        return poner_atributo(linea, "tvg-id", ID_EPG_LALIGA_BAR)
    actual = atributo(linea, "tvg-id")
    if epg_acreditada_elcano(nombre, actual):
        return linea
    propuesta = aplicar_logo_y_epg(linea, nombre_norm, nombre, solo_epg=True)
    sugerida = atributo(propuesta, "tvg-id")
    cid = sugerida if epg_acreditada_elcano(nombre, sugerida) else ""
    return poner_atributo(linea, "tvg-id", cid) if cid or actual else linea


def equivalencia_catalogo_tv(nombre, cid=""):
    """Solo una coincidencia canónica, explícita y vigente. La sigla sola no acredita una identidad."""
    def forma(s):
        base=identidad_epg_elcano(s)
        return re.sub(r"\s+"," ",re.sub(r"\b(?:TELEVISION|TELEVISAO)\b","TV",base)).strip()
    clave=forma(nombre)
    if (len(clave)<4 or clave in {"NBA LEAGUE PASS","SPORTS","CANAL","DIRECTO","PREMIER LEAGUE","LOS OTROS EVENTOS"}
            or excluido_elcano_v1(nombre) or " VS " in clave or " OP " in clave):
        return None
    if not hasattr(equivalencia_catalogo_tv,"indice"):
        ahora=time.time()
        opciones={}
        archivos=META_AUTO.get("catalogos_logos",{}).get("davidmuma/picons_dobleM",{}).get("archivos",{})
        nombres={}
        for ruta in archivos:
            if re.fullmatch(r"icon/[^/]+\.png",ruta):
                nombres.setdefault(forma(ruta[5:-4]),set()).add(ruta[5:-4])
        for url,registro in REGISTROS_EPG_AUTO.items():
            fecha=registro.get("fecha",0)
            if ("/davidmuma/" not in url or registro.get("fallo") or registro.get("intento",fecha)>fecha
                    or not 0<=ahora-fecha<registro.get("frescura_maxima",28800)):continue
            for k,aliases in registro.get("canales",{}).items():
                if registro.get("vigencia",{}).get(k,0)<=ahora:continue
                marcas=nombres.get(forma(k),set())
                if len(marcas)!=1:continue
                marca=next(iter(marcas))
                for alias in (k,*aliases):
                    a=forma(alias)
                    if not a or re.findall(r"\b\d+\b",a)!=re.findall(r"\b\d+\b",forma(marca)):continue
                    if ("BAR" in a.split())!=("BAR" in forma(marca).split()):continue
                    opciones.setdefault(a,set()).add((marca,k))
        equivalencia_catalogo_tv.indice=opciones
    pares=equivalencia_catalogo_tv.indice.get(clave,set())
    if len(pares)!=1:return None
    canal,k=next(iter(pares))
    if (cid and k!=cid or pais_epg_incompatible(nombre,k) or not epg_acreditada_elcano(canal,k)
            or not (epg_acreditada_elcano(nombre,k) or forma(canal)==clave)):
        return None
    return dict(canal=canal,cid=k,contraste="catálogo y XMLTV exactos")



def identificacion_local(k, nombre):
    # Solo la evidencia de Windows del mismo ID, alias y periodo. La nube nunca fabrica muestras.
    if not k or k[0] != "ace":
        return None
    d = META_AUTO.get("identidades_tv_v1", {}).get(k[1], {})
    if (d.get("dinamica") or d.get("estado") != "confirmado" or not misma_designacion_tv(d.get("alias"), nombre)
            or not 0 <= time.time() - d.get("fecha", 0) < 86400):
        return None
    real = d.get("canal", "")
    if (not re.fullmatch(r"[\w +.()|&'-]{3,80}", real) or excluido_elcano_v1(real)
            or pais_epg_incompatible(nombre, d.get("cid", ""))
            or (pais_y_nombre(nombre)[0] and d.get("pais_guia") and
                pais_y_nombre(nombre)[0] != ("UK" if d["pais_guia"] == "GB" else d["pais_guia"]))
            or not epg_acreditada_elcano(real, d.get("cid"))):
        return None
    if (re.fullmatch(r"NBA LEAGUE PASS(?: OP [0-9]+)?", clave_epg_segura(nombre))
            and not re.fullmatch(r"NBA\.League\.Pass\.[0-9]+\.us2", d["cid"], re.I)):
        return None
    return d


def completar_huecos_personales_tv(texto):
    """Solo huecos, nunca sustituir una edición manual ni las señales dinámicas."""
    lineas = texto.splitlines(keepends=True)
    candidatas, posiciones = [], []
    for pos, original in enumerate(lineas[:-1]):
        if not original.startswith("#EXTINF:") or "," not in original:
            continue
        cab, nombre = original.rstrip("\r\n").rsplit(",", 1)
        if mantenimiento_iptv.clave_evento_dinamico(original):
            continue
        logo, cid = atributo(cab, "tvg-logo"), atributo(cab, "tvg-id")
        if logo and cid:
            continue
        enlace = lineas[pos+1].strip()
        prueba = identificacion_local(clave_enlace_elcano(enlace), nombre.strip())
        if not prueba:
            prueba=equivalencia_catalogo_tv(nombre.strip(),cid)
        if not prueba:
            # Buscar cada hueco por separado. Una marca exacta no acredita una guía.
            alias = nombre.strip()
            if excluido_elcano_v1(alias) or mantenimiento_iptv.clave_evento_dinamico(original):
                continue
            exactas = epg_exactas_vigentes(alias) if not cid else set()
            guia = next(iter(exactas)) if len(exactas) == 1 else ""
            if guia and not epg_acreditada_elcano(alias, guia):
                guia = ""
            prueba = {"canal": alias, "cid": cid or guia}
        if cid and cid != prueba["cid"]:
            continue
        if not cid and prueba["cid"] and prueba["cid"] in EPG_VIGENTES:
            lineas[pos] = poner_atributo(original.rstrip("\r\n"), "tvg-id", prueba["cid"]) + original[len(original.rstrip("\r\n")):]
        if not logo:
            candidatas.append(poner_atributo(cab + "," + prueba["canal"], "tvg-id", prueba["cid"]) + "\n" + enlace + "\n")
            posiciones.append(pos)
    if candidatas:
        try:
            salida = mantenimiento_iptv.asegurar_logos_elcano(
                "".join(candidatas), "", clave_epg_segura, catalogos_para_logos(),
                estado_mantenimiento if estado_mantenimiento is not None else {},
                registros=REGISTROS_EPG_AUTO, forzar=FORZAR_METADATOS)
            fichas = salida.splitlines()
            if len(fichas) == 2*len(posiciones):
                for i, pos in enumerate(posiciones):
                    logo = atributo(fichas[i*2], "tvg-logo")
                    if logo and fichas[i*2+1] == lineas[pos+1].strip():
                        cab = lineas[pos].rstrip("\r\n")
                        lineas[pos] = poner_atributo(cab, "tvg-logo", logo) + lineas[pos][len(cab):]
        except (OSError, ValueError, TypeError) as error:
            print("Logos personales pendientes de reintento", type(error).__name__)
    return "".join(lineas)


def aplicar_identificaciones(texto):
    lineas = texto.splitlines(keepends=True)
    visibles = {}
    for i, linea in enumerate(lineas[:-1]):
        if not linea.startswith("#EXTINF:") or "," not in linea:
            continue
        cab, nombre = linea.rstrip("\r\n").rsplit(",", 1)
        d = identificacion_local(clave_enlace_elcano(lineas[i + 1].strip()), nombre.strip())
        if not d and not atributo(linea,"tvg-logo") and not atributo(linea,"tvg-id"):
            d=equivalencia_catalogo_tv(nombre.strip())
        actual = atributo(linea,"tvg-id")
        corregible = (d and actual and d.get("rectifica")==actual and d["cid"] in EPG_VIGENTES
                       and not mantenimiento_iptv.clave_evento_dinamico(linea)
                       and not epg_acreditada_elcano(nombre.strip(),actual)
                       and not pais_epg_incompatible(nombre.strip(),d["cid"])
                       and not atributo(linea,"epg-provisional") and not atributo(linea,"epg-senal-sin-verificar"))
        if not d or (actual not in ("",d["cid"]) and not corregible):
            continue
        if atributo(linea, "tvg-logo") and not atributo(linea, "tvg-id"):
            if not epg_acreditada_elcano(nombre.strip(), d["cid"]):
                # Conservar una marca existente mientras se valida una identidad alternativa.
                if d.get("contraste") not in {"servicio","programa","OCR y huella","forma, OCR, operador y programa XMLTV", "OCR, huella y programa vigente","picon, rótulo y guía corroborados","OCR, huella y voz local"}:
                    continue
        visibles[i] = nombre + linea[len(linea.rstrip("\r\n")):]
        lineas[i] = poner_atributo(cab + "," + d["canal"], "tvg-id", d["cid"]) + "\n"
    return "".join(lineas), visibles


def restaurar_alias(texto, visibles):
    lineas = texto.splitlines(keepends=True)
    for i, final in visibles.items():
        lineas[i] = lineas[i].rsplit(",", 1)[0] + "," + final
    return "".join(lineas)


def validar_epg_elcano(texto):
    """Comprueba la EPG después de todas las asignaciones genéricas de la zona automática."""
    lineas = texto.splitlines(keepends=True)
    for pos, original in enumerate(lineas):
        if not original.startswith("#EXTINF:") or "," not in original:
            continue
        linea = original.rstrip("\r\n")
        nombre = linea.rsplit(",", 1)[-1].strip()
        cid = atributo(linea, "tvg-id")
        if es_laliga_tv_bar(nombre):
            nueva = poner_atributo(linea, "tvg-id", ID_EPG_LALIGA_BAR)
        elif es_sky_laliga(nombre) or es_golf_uk(nombre) or es_dardos_uk(nombre):
            # Sus asignaciones exactas conservan los controles independientes ya instalados.
            continue
        elif re.fullmatch(r"NBA LEAGUE PASS(?: OP \d+)?", clave_epg_segura(nombre)):
            enlace = lineas[pos + 1] if pos + 1 < len(lineas) else ""
            hash_enlace = re.search(r"[0-9a-f]{40}", enlace, re.I)
            nueva = asignar_epg_nba(linea, nombre, hash_enlace[0] if hash_enlace else None)
        elif (regional := guia_regional_vigente(clave_epg_segura(nombre))):
            nueva = poner_atributo(linea, "tvg-id", regional)
        elif epg_acreditada_elcano(nombre, cid):
            continue
        else:
            candidatos = epg_exactas_vigentes(nombre)
            exacta = next(iter(candidatos)) if len(candidatos) == 1 else ""
            if not cid and not exacta:
                continue
            nueva = poner_atributo(linea, "tvg-id", exacta)
        lineas[pos] = nueva + original[len(linea):]
    return "".join(lineas)


def reutilizar_epg_confirmada(linea, nombre, vigentes_confirmados):
    """Repara IDs ausentes o inexistentes, sin sustituir IDs validos por cortes de EPG."""
    if identidad_orden_elcano(nombre) in EPG_SIN_FEED_CONFIRMADO:
        return linea
    if re.fullmatch(r"OFF(?:\s*\*{1,2})?", nombre.strip(), re.IGNORECASE):
        return linea
    if es_sky_laliga(nombre):
        return asignar_epg_sky_laliga(linea, nombre)
    if re.search(r'\b(?:epg-provisional|epg-senal-sin-verificar)="1"', linea, re.I):
        return linea
    clave = clave_epg_segura(nombre)
    if not clave or re.search(r"\b(?:NBA LEAGUE PASS|UFC)\b", clave):
        return linea
    actual = re.search(r'\btvg-id="([^"\r\n]*)"', linea, re.I)
    if actual and actual[1] in IDS_EPG_DISPONIBLES:
        cid = actual[1]
        exactos = epg_exactas_vigentes(nombre) & vigentes_confirmados
        if cid not in exactos and len(exactos) == 1:
            ahora = time.time()
            muestras = {
                alias for registro in REGISTROS_EPG_AUTO.values()
                if not registro.get("fallo")
                and registro.get("intento", registro.get("fecha", 0)) <= registro.get("fecha", 0)
                and 0 <= ahora - registro.get("fecha", 0) < registro.get("frescura_maxima", 28800)
                for alias in registro.get("canales", {}).get(cid, ())
            }
            if muestras and all(clave_epg_segura(alias) != clave for alias in muestras):
                return poner_atributo(linea, "tvg-id", next(iter(exactos)))
        return linea
    # La clave conserva pais, numeros y OP. No resolver conflictos por orden.
    candidatos = set(epg_exactas_vigentes(nombre)) | set(EPG_VARIANTES.get(clave, ()))
    if len(candidatos) == 1:
        destino = next(iter(candidatos))
        if destino in vigentes_confirmados:
            return poner_atributo(linea, "tvg-id", destino)
    if not candidatos and (recordado := guia_en_memoria(nombre)):
        return poner_atributo(linea, "tvg-id", recordado)
    return linea


def ajustar_disney_laliga(linea, nombre):
    if not identidad_disney_laliga(nombre):
        return linea
    logos = re.search(r'\btvg-logo="([^"]*)"', linea, re.I)
    if logos and logo_mplus_ajeno(nombre, logos[1]):
        linea = poner_atributo(linea, "tvg-logo", "")
    exactos = epg_exactas_vigentes(nombre)
    destino = next(iter(exactos)) if len(exactos) == 1 else guia_en_memoria(nombre)
    linea = poner_atributo(linea, "tvg-id", destino or "")
    if destino:
        return re.sub(r'\s+epg-senal-sin-verificar="1"', "", linea, flags=re.I)
    return poner_atributo(linea, "epg-senal-sin-verificar", "1")


def asignar_epg_nba(linea, nombre, hash_enlace=None):
    clave = clave_epg_segura(nombre)
    if not re.fullmatch(r"NBA LEAGUE PASS(?: OP \d+)?", clave):
        return linea
    cid = MAPA_NBA_PERSONAL_HASH.get(hash_enlace.lower()) if hash_enlace else None
    linea = poner_atributo(linea, "tvg-id", cid or "")
    if not cid:
        return poner_atributo(linea, "epg-senal-sin-verificar", "1")
    numero = re.fullmatch(r"NBA\.League\.Pass\.(\d+)\.us2", cid, re.I)
    if numero:
        linea = poner_atributo(linea, "tvg-name", f"NBA League Pass {numero[1]}")
    return linea


def recordar_epg_verificada(linea, nombre):
    cid = re.search(r'\btvg-id="([^"]+)"', linea, re.I)
    if not cid or re.search(r'\b(?:epg-provisional|epg-senal-sin-verificar)="1"', linea, re.I):
        return
    exactas = epg_exactas_vigentes(nombre)
    if exactas == {cid[1]} or epg_internacional(nombre) == cid[1]:
        EPG_MEMORIA[clave_epg_segura(nombre)] = cid[1]


def completar_metadatos(linea, nombre, *, personal=False):
    if re.fullmatch(r"OFF(?:\s*\*{1,2})?", nombre.strip(), re.IGNORECASE):
        return linea
    from mantenimiento_iptv import completar_permanente
    linea = completar_permanente(linea, nombre, EPG_VIGENTES, personal=personal)
    if identidad_orden_elcano(nombre) in EPG_SIN_FEED_CONFIRMADO:
        return linea
    if not re.search(r'\b(?:epg-senal-sin-verificar="1"|tvg-id="[^"]+")', linea, re.I):
        clave = clave_epg_segura(nombre)
        candidatos = EPG_VARIANTES.get(clave, set())
        guia = buscar_id_epg(nombre) or guia_en_memoria(nombre)
        if not guia and len(candidatos) == 1:
            guia = next(iter(candidatos))
        if guia:
            linea = poner_atributo(linea, "tvg-id", guia)
    if not personal:
        return linea
    logo_actual = re.search(r'\btvg-logo="([^"]+)"', linea, re.I)
    if not logo_actual:
        guia_logo = ""
        if not re.search(r'\b(?:epg-provisional|epg-senal-sin-verificar)="1"', linea, re.I):
            cid = re.search(r'\btvg-id="([^"]+)"', linea, re.I)
            if cid:
                guia_logo = cid[1]
        logo = logo_automatico(nombre, tvg_id=guia_logo)
        if logo:
            linea = poner_atributo(linea, "tvg-logo", logo)
    return linea


def normalizar_linea_personal(linea):
    if not linea.startswith("#EXTINF:") or "," not in linea:
        return linea

    logo_puesto = re.search(r'tvg-logo="([^"]+)"', linea, flags=re.IGNORECASE)
    id_puesto = re.search(r'tvg-id="([^"]+)"', linea, flags=re.IGNORECASE)

    from mantenimiento_iptv import clave_evento_dinamico, retirar_epg_evento

    if logo_puesto and id_puesto and not clave_evento_dinamico(linea):
        return linea

    # Los metadatos nunca deben eliminar el separador entre canal y fuente.
    fin_linea = linea[len(linea.rstrip("\r\n")):]
    linea = linea.rstrip("\r\n")
    nombre = linea.rsplit(",", 1)[-1].strip()
    nombre_norm = normalizar(nombre)
    if clave_evento_dinamico(linea):
        # El resultado del sondeo anterior no constituye una identificación actual.
        return retirar_epg_evento(linea) + fin_linea
    sin_sucio = limpiar_logo_si_es_sucio(linea)
    aplicada = aplicar_logo_y_epg(sin_sucio, nombre_norm, nombre)

    if logo_puesto:
        aplicada = poner_atributo(aplicada, "tvg-logo", logo_puesto.group(1))
    if id_puesto:
        aplicada = poner_atributo(aplicada, "tvg-id", id_puesto.group(1))
    completa = completar_metadatos(aplicada, nombre, personal=True).rstrip("\r\n")
    # Una sugerencia genérica nunca demuestra por sí misma la identidad de una señal nueva.
    if not id_puesto and atributo(completa, "tvg-id") and not epg_acreditada_elcano(nombre, atributo(completa, "tvg-id")):
        completa = poner_atributo(completa, "tvg-id", "")
    if not logo_puesto:
        completa = re.sub(r' +tvg-logo="[^"]*"', '', completa, count=1)
    return completa + fin_linea


def ajustar_guias_sky_uk(texto):
    ahora = time.time()
    registro = REGISTROS_EPG_AUTO.get(URL_EPG_GOLF_UK, {})
    fecha = registro.get("fecha", 0)
    dardos_activo = (
        not registro.get("fallo") and 0 <= ahora - fecha < registro.get("frescura_maxima", 8 * 3600)
        and any(inicio <= ahora < fin for inicio, fin in registro.get("dardos", []))
    )
    salida = []
    for linea in texto.splitlines(keepends=True):
        if linea.startswith("#EXTINF:") and "," in linea:
            nombre = linea.rsplit(",", 1)[-1].strip()
            if es_dardos_uk(nombre):
                linea = re.sub(r'\s+tvg-id="[^"]*"', "", linea, flags=re.I)
                if dardos_activo:
                    linea = poner_atributo(linea, "tvg-id", ID_EPG_DARDOS_UK)
            elif (clave_epg_segura(nombre) in {"SKY SPORTS MAIN EVENT", "UK|SKY SPORTS MAIN EVENT"}
                  and ID_EPG_MAIN_EVENT in EPG_VIGENTES):
                linea = poner_atributo(linea, "tvg-id", ID_EPG_MAIN_EVENT)
        salida.append(linea)
    return "".join(salida)


# ==========================================================
# LEER Y PROCESAR LOS CANALES DE ELCANO
# ==========================================================

lineas_elcano = fuente_elcano.splitlines()
canales = []
grupos_origen_v1 = {}

indice = 0

while indice < len(lineas_elcano):
    linea = lineas_elcano[indice].strip()

    if not linea.startswith("#EXTINF:"):
        indice += 1
        continue

    url = None
    siguiente = indice + 1

    while siguiente < len(lineas_elcano):
        candidata = lineas_elcano[siguiente].strip()

        if candidata and not candidata.startswith("#"):
            url = candidata
            break

        siguiente += 1

    if not url:
        indice += 1
        continue


    nombre = linea.rsplit(",", 1)[-1].strip()
    # Excluir LUZ (* y **), AYUDANOS, AYUDAME, OFF y OFF SIEMPRE (con o sin asteriscos).
    if re.fullmatch(r"(?:LUZ\s+\*{1,2}|(?:AY[UÚ]DANOS|AY[UÚ]DAME|OFF(?:\s+SIEMPRE)?)(?:\s*\*{1,2})?)", nombre, flags=re.IGNORECASE) or (REORGANIZACION_V1 and excluido_elcano_v1(nombre)):
        indice = siguiente + 1
        continue
    nombre = re.sub(r"\s*\b720p?\b\s*", " ", nombre, flags=re.IGNORECASE)
    nombre = re.sub(r"\s{2,}", " ", nombre).strip()
    nombre = nombre.upper()


    if "," in linea:
        prefijo_extinf, _ = linea.rsplit(",", 1)
        linea = f"{prefijo_extinf},{nombre}"
        if re.search(r'tvg-name="[^"]*"', linea, flags=re.IGNORECASE):
            linea = poner_atributo(linea, "tvg-name", nombre)

    nombre_normalizado = normalizar(nombre)

    extinf_mod = aplicar_epg_origen(linea, nombre_normalizado, nombre)
    extinf_mod = ajustar_id_con_epg(extinf_mod, nombre)
    extinf_mod = poner_atributo(extinf_mod, "group-title", GROUP_TITLE)

    coincidencia_hash = re.search(r"([0-9a-fA-F]{40})", url)

    if coincidencia_hash:
        hash_id = coincidencia_hash.group(1)
        url_final = "http://127.0.0.1:6878/ace/getstream?id=" + hash_id
    else:
        url_final = url

    extinf_mod = asignar_epg_sky_laliga(extinf_mod, nombre)

    extinf_mod = asignar_epg_nba(extinf_mod, nombre, coincidencia_hash.group(1) if coincidencia_hash else None)
    extinf_mod = ajustar_disney_laliga(extinf_mod, nombre)

    if REORGANIZACION_V1:
        grupo_fuente = re.search(r'\bgroup-title="([^"]*)"', linea)
        grupos_origen_v1.setdefault(clave_enlace_elcano(url_final), grupo_fuente[1] if grupo_fuente else "")

    canales.append(
        {
            "nombre": nombre,
            "extinf": extinf_mod,
            "url": url_final,
            "indice": len(canales),
        }
    )

    indice = siguiente + 1

if not canales:
    sys.exit(
        "ERROR: Elcano no ha proporcionado canales validos. "
        "No se modifica ningun archivo."
    )

# Una respuesta IPFS incompleta no debe sustituir masivamente la lista valida.
# Con 10 o mas entradas anteriores, una caida del 95% o mas requiere otro ciclo.
entradas_auto_anteriores = sum(
    1 for linea in lineas_casa[:inicio_personal]
    if linea.startswith("#EXTINF:") and f'group-title="{GROUP_TITLE}"' in linea
)
if entradas_auto_anteriores >= 10 and 20 * len(canales) <= entradas_auto_anteriores:
    sys.exit(f"ERROR DE SEGURIDAD: Elcano devolvio {len(canales)} entradas frente a "
             f"{entradas_auto_anteriores} anteriores. Posible fuente incompleta. "
             "Se conservan las cuatro listas; el siguiente ciclo volvera a intentarlo.")

# ==========================================================
# ORDEN SIN ELIMINAR CANALES NI DUPLICADOS
# ==========================================================

registrar_metadatos_variantes("\n".join(canal["extinf"] for canal in canales))
# No provocar descargas adicionales: usar las guias de este ciclo ya disponibles.
ahora_reutilizacion = time.time()
ids_reutilizables = {
    cid
    for registro in REGISTROS_EPG_AUTO.values()
    if not registro.get("fallo")
    and registro.get("intento", registro.get("fecha", 0)) <= registro.get("fecha", 0)
    and 0 <= ahora_reutilizacion - registro.get("fecha", 0) < registro.get("frescura_maxima", 8 * 3600)
    for cid, fin in registro.get("vigencia", {}).items()
    if fin > ahora_reutilizacion
}
for canal in canales:
    canal["extinf"] = reutilizar_epg_confirmada(canal["extinf"], canal["nombre"], ids_reutilizables)
    canal["extinf"] = completar_metadatos(canal["extinf"], canal["nombre"])
    canal["extinf"] = ajustar_guias_sky_uk(canal["extinf"])
    if not es_dardos_uk(canal["nombre"]):
        recordar_epg_verificada(canal["extinf"], canal["nombre"])
canales_ordenados = sorted(canales, key=prioridad_canal)

# ==========================================================
# CONSTRUIR LA ZONA AUTOMATICA
# ==========================================================

bloque_automatico = [
    "# ==========================================",
    "# ZONA AUTOMATICA: ⭐ ELCANO [MÁXIMA CALIDAD]",
    "# ==========================================",
]

for canal in canales_ordenados:
    bloque_automatico.append(canal["extinf"])
    bloque_automatico.append(canal["url"])

texto_nuevo_elcano = salto.join(bloque_automatico)
registrar_metadatos_variantes(texto_nuevo_elcano)
cuerpo_personal = "".join(normalizar_linea_personal(linea) for linea in cuerpo_personal.splitlines(keepends=True))

# ==========================================================
# COMPARAR CANALES PARA EL INFORME
# ==========================================================


def extraer_nombres(texto):
    nombres = set()

    for linea in texto.splitlines():
        if linea.startswith("#EXTINF:") and "," in linea:
            nombres.add(linea.rsplit(",", 1)[-1].strip().upper())

    return nombres


zona_anterior = "".join(lineas_casa[:inicio_personal])

canales_viejos = extraer_nombres(zona_anterior)
canales_new = extraer_nombres(texto_nuevo_elcano)

agregados = sorted(canales_new - canales_viejos)
eliminados = sorted(canales_viejos - canales_new)

timestamp_actual = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

reporte = [
    f"# Resumen de cambios ELCANO - {timestamp_actual}",
    "",
    f"## Canales nuevos ({len(agregados)})",
]

if agregados:
    reporte.extend(f"- {canal}" for canal in agregados)
else:
    reporte.append("- Ninguno.")

reporte.extend(["", f"## Canales eliminados ({len(eliminados)})"])

if eliminados:
    reporte.extend(f"- {canal}" for canal in eliminados)
else:
    reporte.append("- Ninguno.")

# Mantenimiento diario independiente: si falla, la actualizacion normal continua.
estado_mantenimiento = None
try:
    import mantenimiento_iptv
    auto_revisado, personal_revisado, estado_mantenimiento, informe_mantenimiento = mantenimiento_iptv.revisar(
        texto_nuevo_elcano, cuerpo_personal, REGISTROS_EPG_AUTO, URLS_EPG,
        EPG_VIGENTES, CARPETA_LOCAL, logo_automatico, forzar=FORZAR_METADATOS,
        catalogos_buscar=catalogos_para_logos, clave_canal=clave_epg_segura,
    )
    texto_nuevo_elcano, cuerpo_personal = auto_revisado, personal_revisado
except Exception as error:
    print(f"AVISO mantenimiento: {error}")
    reporte.extend(["", "## Mantenimiento diario", "- Revisión no completada en este ciclo."])

# Mantener el orden personal solicitado: DAZN, F1, MotoGP, HYPERMOTION.
def restaurar_orden_personal(texto):
    lineas = texto.splitlines(keepends=True)
    cortes = [i for i, linea in enumerate(lineas) if marcador_personal.search(linea)]
    if not cortes:
        return texto
    for j in range(len(cortes)):
        while cortes[j] > 0 and (not lineas[cortes[j]-1].strip() or re.fullmatch(r"#\s*=+", lineas[cortes[j]-1].strip())):
            cortes[j] -= 1
    bloques = [lineas[a:b] for a,b in zip(cortes, cortes[1:] + [len(lineas)])]
    def grupo(bloque):
        grupos = {normalizar(m.group(1)) for linea in bloque if linea.startswith("#EXTINF:") for m in re.finditer(r'group-title="([^"]+)"', linea)}
        if len(grupos) != 1:
            return ""
        return re.sub(r"[^A-Z0-9]", "", next(iter(grupos)))
    nombres = [grupo(b) for b in bloques]
    if all(nombres.count(n) == 1 for n in ("DAZN", "F1", "MOTOGP", "HYPERMOTION")):
        d,f,m,h = (nombres.index(n) for n in ("DAZN", "F1", "MOTOGP", "HYPERMOTION"))
        if d < h < f < m and m < len(bloques)-1:
            bloque = bloques.pop(h)
            bloques.insert(m, bloque)
            print("Orden personal corregido: HYPERMOTION despues de MotoGP")
            return "".join(lineas[:cortes[0]] + [linea for b in bloques for linea in b])
    return texto

cuerpo_personal = restaurar_orden_personal(cuerpo_personal)


# Los logos existentes y sus renovaciones se gestionan solo en mantenimiento_iptv.
if estado_mantenimiento is not None:
    try:
        texto_nuevo_elcano, cuerpo_personal = mantenimiento_iptv.unificar_logos_directos(
            (texto_nuevo_elcano, cuerpo_personal), estado_mantenimiento, clave_epg_segura,
            forzar=FORZAR_METADATOS,
        )
    except (OSError, ValueError, TypeError) as error:
        print(f"AVISO logos directos: {type(error).__name__}; se conservan las imágenes anteriores.")


def asegurar_epg_sky_final(texto):
    # No permitir que una reparacion antigua de mantenimiento restaure el ID erroneo.
    salida = []
    for linea in texto.splitlines(keepends=True):
        if linea.startswith("#EXTINF:") and "," in linea:
            original = linea.rstrip("\r\n")
            nombre = original.rsplit(",", 1)[-1].strip()
            corregida = asignar_epg_sky_laliga(original, nombre)
            if es_golf_uk(nombre):
                corregida = poner_atributo(corregida, "tvg-id", ID_EPG_GOLF_UK)
            linea = corregida + linea[len(original):]
        salida.append(linea)
    return "".join(salida)


def alias_historico_tv(nombre):
    # No retirar operadores, regiones, diales, BAR ni etiquetas desconocidas.
    base = re.sub(r"\[\s*SHICKAT\s*\]", " ", normalizar(nombre))
    base = re.sub(r"\b(?:4320|1440|576|540|480|360)P\b", " ", base)
    return clave_epg_segura(base)


def entidad_tv(d):
    # La identidad pertenece al feed, nunca al enlace ni a la calidad de vídeo.
    pais = normalizar(d.get("pais_guia") or "")
    operador = tuple(sorted({normalizar(x) for x in d.get("operadores", ()) if x}))
    return (d["cid"], "UK" if pais == "GB" else pais, operador)


def misma_designacion_tv(a, b):
    return bool(a and b and alias_historico_tv(a) == alias_historico_tv(b))


def denominaciones_tv(d, recientes):
    """Alias secundarios solo si la misma guía los declara y no cambian de variante."""
    canal, cid = d["canal"], d["cid"]
    if not epg_acreditada_elcano(canal, cid):
        return set()
    def variante(k):
        return (re.findall(r"\b\d+\b", k), "BAR" in k.split(), pais_y_nombre(k)[0])
    principal = alias_historico_tv(canal)
    nombres = {n for r in recientes for n in r.get("canales", {}).get(cid, ())}
    validas = set()
    for nombre in nombres:
        k = alias_historico_tv(nombre)
        if (len(k) < 4 or variante(k) != variante(principal) or " VS " in k
                or k in {"DIRECTO", "EVENTOS", "CANAL", "SPORTS", "PREMIER LEAGUE", "LOS OTROS EVENTOS"}
                or k.startswith("NBA LEAGUE PASS") or excluido_elcano_v1(nombre)):
            continue
        if k != principal and not equivalencia_catalogo_tv(nombre, cid):
            continue
        if epg_exactas_vigentes(nombre) == {cid} and not pais_epg_incompatible(nombre, cid):
            validas.add(k)
    return validas


def herencia_historica_tv(familias, memoria, registro, ahora):
    """Contrastar confirmaciones originales, nunca convertir una herencia en observación."""
    estado = estado_mantenimiento or {}
    categorias = estado.get("categorias_informe", {})
    archivo = dict(META_AUTO.get("confirmaciones_tv_v1") or {})
    # Conservar la procedencia por ID si una ficha personal desaparece de la vista.
    inversas = {v: k for k, v in CARPETAS_PRESENTACION_V1.items()}
    ubicaciones = {}
    for grupo in familias.values():
        for i, (bloque, j, alias, *_) in grupo.items():
            carpeta = atributo(bloque[j], "group-title")
            if carpeta == GROUP_TITLE:
                carpeta = clasificar_elcano_v1(alias, grupos_origen_v1.get(("ace", i), ""))[0]
            if carpeta:
                ubicaciones[i] = alias_historico_tv(alias), inversas.get(carpeta, carpeta)
    # Conservar también el último resultado válido que el sondeo guardó antes de un fallo.
    for origen, obs in memoria.items():
        if not re.fullmatch("[a-f0-9]{40}", origen) or not isinstance(obs, dict):
            continue
        if obs.get("estado") != "confirmado":
            obs = dict(obs.get("ultima_valida") or {}, alias=obs.get("alias"))
        if (isinstance(obs.get("fecha"), (int, float)) and 0 < obs["fecha"] <= ahora
                and obs["fecha"] > archivo.get(origen, {}).get("fecha", 0)
                and all(isinstance(obs.get(k), str) and obs[k] for k in ("alias", "cid", "canal"))):
            archivo[origen] = {k: obs[k] for k in ("alias", "fecha", "cid", "canal", "pais_guia",
                                    "contraste", "operadores", "cuadros") if k in obs}
        ficha = archivo.get(origen)
        if ficha and origen in ubicaciones and alias_historico_tv(ficha["alias"]) == ubicaciones[origen][0]:
            ficha.setdefault("categoria", ubicaciones[origen][1])
    indice, vigentes = {}, {}
    recientes = tuple(registros_epg_recientes(ahora))
    # Una segunda publicación coincidente, picon verificado y XMLTV inequívoco.
    # No contar datos heredados, una etiqueta manual o una imagen aislada como prueba.
    publicadas_antes = {clave_enlace_elcano(url)[1]:(nombre,atributo(h,"tvg-id"),atributo(h,"tvg-logo"))
        for _,_,h,url,nombre,_ in entradas_formato_elcano(vista_publicada_anterior)[1]
        if clave_enlace_elcano(url)[0]=="ace"}
    publicos = estado.get("logos_publicos",{})
    catalogos = META_AUTO.get("catalogos_logos",{})
    for grupo in familias.values():
        for i,(bloque,j,alias,cid,logo,propia,previa) in grupo.items():
            if (not cid or not logo or propia or previa or i in registro or i in archivo
                    or memoria.get(i,{}).get("conflicto") or cid not in EPG_VIGENTES
                    or i not in ubicaciones or i not in publicadas_antes
                    or identidad_orden_elcano(alias) in EPG_SIN_FEED_CONFIRMADO
                    or mantenimiento_iptv.clave_evento_dinamico(bloque[j])
                    or clasificar_elcano_v1(alias)[1]=="evento temporal"):
                continue
            previo,guia,marca=publicadas_antes[i]
            if ((cid,logo)!=(guia,marca) or not misma_designacion_tv(alias,previo)
                    or estado.get("informe_logos_ciclo",{}).get(logo)=="roto"):
                continue
            ref=mantenimiento_iptv.referencia_logo(logo,publicos)
            if not ref:
                continue
            propietario,ruta=ref
            arbol=catalogos.get(propietario,{})
            huella=arbol.get("archivos",{}).get(ruta)
            if (not huella or arbol.get("fallos") or publicos.get(propietario+"/"+ruta,{}).get("sha")!=huella
                    or not epg_acreditada_elcano(alias,cid)):
                continue
            nombre=Path(ruta).stem
            clave=mantenimiento_iptv.clave_logo_elcano
            if (clave(nombre,clave_epg_segura)!=clave(alias,clave_epg_segura)
                    or pais_epg_incompatible(nombre,cid)
                    or not epg_acreditada_elcano(nombre,cid)
                    or epg_exactas_vigentes(alias)!={cid}):
                continue
            fuentes=[r for r in recientes if r.get("vigencia",{}).get(cid,0)>ahora and r.get("canales",{}).get(cid)]
            if not fuentes or any(not any(identidad_epg_elcano(x)==identidad_epg_elcano(alias)
                                        for x in r["canales"][cid]) for r in fuentes):
                continue
            archivo[i]=dict(alias=alias,canal=nombre,cid=cid,categoria=ubicaciones[i][1],
                            fecha=int(max(r["fecha"] for r in fuentes)),pais_guia=pais_y_nombre(alias)[0] or "",
                            contraste="catálogo verificado y XMLTV",picon_verificado=huella,fuente_logo=[propietario,ruta])
    for origen, d in archivo.items():
        if d.get("picon_verificado"):
            # Revalidar la procedencia aunque el emisor original ya no esté en la lista.
            propietario,ruta=d["fuente_logo"]
            donante=memoria.get(origen,{})
            if (donante.get("conflicto") or catalogos.get(propietario,{}).get("archivos",{}).get(ruta)!=d["picon_verificado"]
                    or (origen in ubicaciones and alias_historico_tv(d["alias"])!=ubicaciones[origen][0])):
                continue
        clave = alias_historico_tv(d["alias"])
        if (len(clave) < 3 or clave in {"DIRECTO", "CANAL", "SPORTS", "EVENTOS", "TV", "PREMIER LEAGUE",
                "LOS OTROS EVENTOS"} or re.search(r"\bVS\b|\d{1,2}:\d{2}|^NBA LEAGUE PASS\b", clave)):
            continue
        # Índice derivado de las confirmaciones originales, sin duplicar la memoria.
        d["entidad"] = list(entidad_tv(d))
        for alternativa in {clave} | denominaciones_tv(d, recientes):
            indice.setdefault(alternativa, {})[origen] = d

    for grupo in familias.values():
        for _, _, alias, cid, _, propia, previa in grupo.values():
            if cid and cid != previa.get("tvg-id") and cid in EPG_VIGENTES:
                vigentes.setdefault(alias_historico_tv(alias), set()).add(cid)

    def region(p):
        return "UK" if p == "GB" else p

    def seleccionar(i, alias, cab, cid, logo, opciones):
        firmas = {(d["cid"], identidad_epg_elcano(d["canal"])) for d in opciones.values()}
        operadores = {normalizar(o) for d in opciones.values() for o in d.get("operadores", ()) if o}
        paises = {region(d["pais_guia"]) for d in opciones.values() if d.get("pais_guia")}
        origen, d = max(opciones.items(), key=lambda par: par[1]["fecha"])
        destino, real = d["cid"], d["canal"]
        dato = memoria.get(i, {})
        if alias_historico_tv(dato.get("alias", "")) != alias_historico_tv(alias):
            dato = {}
        operadores.update(normalizar(o) for o in dato.get("operadores", ()) if o)
        paises.update(region(p) for p in (pais_y_nombre(alias)[0], pais_y_nombre(real)[0],
                                           dato.get("pais_guia")) if p)
        if (vigentes.get(alias_historico_tv(alias), set()) - {destino}
                or len(firmas) != 1 or len(operadores) > 1 or len(paises) > 1
                or pais_epg_incompatible(alias, destino) or pais_epg_incompatible(real, destino)
                or (cid and cid != destino) or dato.get("cid") not in (None, "", destino)
                or dato.get("conflicto")
                or any(x.get("ganadora") and destino != x["ganadora"] for x in dato.get("historial", ())
                       if x.get("fecha", 0) >= d["fecha"])):
            return None, "identidades, operadores o señales incompatibles"
        if (not re.fullmatch(r"[\w +.()|&'-]{3,80}", real) or excluido_elcano_v1(real)
                or re.search(r'["\\\r\n]', destino)):
            return None, "identidad histórica no apta"
        # Una guía caducada no autoriza a saltar a otra región o a un canal numerado.
        def territorio(k):
            sufijo = re.search(r"\.([a-z]{2})\d*$", k, re.I)
            return region(sufijo[1].upper() if sufijo else pais_y_nombre(k)[0])
        def vigente(k):
            return (k in EPG_VIGENTES and epg_acreditada_elcano(real, k)
                    and any(r.get("vigencia", {}).get(k, 0) > ahora and r.get("canales", {}).get(k)
                            for r in registros_epg_recientes(ahora)))
        if territorio(destino):
            paises.add(territorio(destino))
        if len(paises) > 1:
            return None, "región histórica contradictoria"
        grupo = atributo(cab, "group-title")
        carpeta, motivo = clasificar_elcano_v1(alias, grupos_origen_v1.get(("ace", i), ""))
        actual = carpeta if grupo == GROUP_TITLE else inversas.get(grupo, grupo)
        anterior = d.get("categoria") or categorias.get(GROUP_TITLE + " / " + d["alias"])
        anterior = inversas.get(anterior, anterior)
        canonica, razon = clasificar_elcano_v1(real)
        if (motivo == "evento temporal" or (actual and any(g and g != actual for g in (canonica, anterior)))
                or mantenimiento_iptv.clave_evento_dinamico(cab)):
            return None, "categoría incompatible o dinámica"
        if not vigente(destino):
            alternativas = {k for k in epg_exactas_vigentes(real) if territorio(k) in paises
                            and not pais_epg_incompatible(alias, k) and vigente(k)
                            and re.findall(r"\b\d+\b", clave_epg_segura(real)) ==
                                re.findall(r"\b\d+\b", clave_epg_segura(re.sub(r"\.[a-z]{2}\d*$", "", k, flags=re.I)))
                            and identidad_epg_elcano(re.sub(r"\.[a-z]{2}\d*$", "", k, flags=re.I)) ==
                                identidad_epg_elcano(real)}
            if len(alternativas) != 1 or cid or i in registro or len(paises) != 1:
                return None, "sin guía vigente corroborada"
            destino = next(iter(alternativas))
            d = dict(d, cid=destino)
        exactas = epg_exactas_vigentes(alias)
        if exactas and (destino not in exactas or (len(exactas) > 1 and not cid and
                any(not epg_acreditada_elcano(real, otro) for otro in exactas))):
            return None, "guía del receptor distinta"
        # Una guía extranjera sin marca territorial o un operador alternativo requieren
        # pruebas del receptor. No adivinar una variante a partir de un nombre comercial.
        directa = epg_acreditada_elcano(alias, destino)
        catalogo = equivalencia_catalogo_tv(real, destino)
        prueba = any(x.get("ids") == [destino] and x.get("marcas") for x in dato.get("historial", ()))
        if (not directa and not prueba and not cid and catalogo and
                any(identidad_epg_elcano(o) in identidad_epg_elcano(real).split()
                    and identidad_epg_elcano(o) not in alias_historico_tv(alias).split() for o in operadores)):
            return None, "operador de la guía sin acreditar en destino"
        if (not cid and not prueba and not pais_y_nombre(alias)[0] and
                any(territorio(otro) and territorio(otro) not in paises for otro in exactas)):
            return None, "varias regiones sin distinguir"
        if not (directa or prueba or cid == destino):
            if not ((catalogo or (territorio(destino) in paises and destino in epg_exactas_vigentes(real)))
                    and len(paises) == 1 and motivo == razon == "identidad"
                    and actual == canonica == anterior and d.get("cuadros", 0) >= 2
                    and d.get("contraste") and len(operadores) == 1):
                return None, "falta contraste independiente de la variante"
        if (not prueba and not cid and identidad_orden_elcano(alias) in EPG_SIN_FEED_CONFIRMADO
                and not pais_y_nombre(alias)[0]):
            return None, "variante sin confirmar"
        if logo:
            ref = mantenimiento_iptv.referencia_logo(logo, estado.get("logos_publicos", {}))
            if ref and ref[0] == "davidmuma/picons_dobleM" and (
                    mantenimiento_iptv.clave_logo_elcano(Path(ref[1]).stem, clave_epg_segura)
                    != mantenimiento_iptv.clave_logo_elcano(real, clave_epg_segura)
                    and not (prueba and len(paises)==1 and re.match(r"^[A-Z]{2}\s*\|",real)
                             and region(pais_y_nombre(real)[0]) in paises
                             and mantenimiento_iptv.clave_logo_elcano(Path(ref[1]).stem,clave_epg_segura)
                             == mantenimiento_iptv.clave_logo_elcano(pais_y_nombre(real)[1],clave_epg_segura)
                             == mantenimiento_iptv.clave_logo_elcano(alias,clave_epg_segura))):
                return None, "marca previa distinta"
        return (origen, d), ""

    # Recuperar solo campos vaciados de una asignación publicada, sin mover
    # la fecha de verificación al día de hoy ni heredar de un receptor.
    publicadas = {}
    for _, _, ficha, url, nombre, grupo in entradas_formato_elcano(vista_publicada_anterior)[1]:
        tipo, id_tv = clave_enlace_elcano(url)
        if tipo == "ace" and atributo(ficha, "elcano-gestion") == "auto-v1":
            publicadas[id_tv] = (ficha, nombre)
    reservas = {}

    def conservar(i, cab, alias, previa, opciones):
        if i not in publicadas or atributo(cab,"group-title") != GROUP_TITLE:
            return cab
        anterior, nombre = publicadas[i]
        origen = previa.get("origen")
        d = opciones.get(origen, {})
        cid = previa.get("cid")
        dato = memoria.get(i,{})
        if (not cid or d.get("cid") != cid or d.get("canal") != previa.get("canal")
                or dato.get("conflicto") or dato.get("cid") not in (None,"",cid)
                or any(h.get("ganadora") not in (None,"",cid) for h in dato.get("historial",())
                       if h.get("fecha",0)>=previa.get("fecha",0))
                or pais_epg_incompatible(alias,cid) or pais_epg_incompatible(d["canal"],cid)
                or len({region(p) for p in (pais_y_nombre(alias)[0],dato.get("pais_guia"),d.get("pais_guia")) if p})>1
                or len({normalizar(o) for x in (dato,d) for o in x.get("operadores",()) if o})>1
                or not misma_designacion_tv(nombre, alias) or atributo(anterior,"tvg-id") != cid
                or atributo(cab,"tvg-id") not in ("",cid)
                or (epg_exactas_vigentes(alias) and cid not in epg_exactas_vigentes(alias))):
            return cab
        # Una guía que se ha reasignado a otro canal no es una caída.
        for r in recientes:
            nombres = r.get("canales", {}).get(cid)
            if nombres and not any(identidad_epg_elcano(x)==identidad_epg_elcano(d["canal"]) for x in nombres):
                return cab
        guardados = {}
        if previa.get("tvg-id") == cid:
            guardados["tvg-id"] = cid
        url = previa.get("tvg-logo")
        publicos = estado.get("logos_publicos", {})
        ref = mantenimiento_iptv.referencia_logo(url, publicos) if url else None
        if ref and url == atributo(anterior,"tvg-logo") and atributo(cab,"tvg-logo") in ("",url):
            repo, ruta = ref
            huella = META_AUTO.get("catalogos_logos",{}).get(repo,{}).get("archivos",{}).get(ruta)
            if (huella and publicos.get(repo+"/"+ruta,{}).get("sha") == huella
                    and estado.get("informe_logos_ciclo",{}).get(url) != "roto"):
                guardados["tvg-logo"] = url
        for campo, valor in guardados.items():
            if not atributo(cab,campo):
                cab = poner_atributo(cab,campo,valor)
        if guardados:
            registro[i] = {**{k:v for k,v in previa.items() if k not in ("tvg-logo","tvg-id")}, **guardados}
            reservas[i] = {"fecha":previa["fecha"],"motivo":"fuente sin vigencia corroborada"}
        return cab

    pendientes, marcas, aceptadas = {}, [], {}
    for grupo in familias.values():
        for i, (bloque, j, alias, _, _, propia, previa) in grupo.items():
            cab = bloque[j].rstrip("\r\n")
            salto = bloque[j][len(cab):]
            cid, logo = atributo(cab, "tvg-id"), atributo(cab, "tvg-logo")
            heredada = previa.get("historica") and not propia
            if propia or (cid and logo and not heredada):
                continue
            opciones = indice.get(alias_historico_tv(alias), {})
            if any(d.get("picon_verificado") for d in opciones.values()):
                exactas = epg_exactas_vigentes(alias)
                opciones = {k:d for k,d in opciones.items() if not d.get("picon_verificado") or
                            (k!=i and exactas=={d["cid"]} and epg_acreditada_elcano(alias,d["cid"])
                             and not memoria.get(i,{}).get("conflicto"))}
            if not opciones:
                pendientes[i] = "sin antecedente confirmado compatible"
                continue
            try:
                par, motivo = seleccionar(i, alias, cab, "" if heredada and cid == previa.get("tvg-id") else cid,
                                          logo, opciones)
            except (TypeError, ValueError, KeyError, AttributeError):
                par, motivo = None, "evidencia incompleta"
            if not par:
                pendientes[i] = motivo
                if heredada and motivo in {"sin guía vigente corroborada","falta contraste independiente de la variante",
                        "variante sin confirmar","operador de la guía sin acreditar en destino",
                        "varias regiones sin distinguir","evidencia incompleta"}:
                    bloque[j] = conservar(i,cab,alias,previa,opciones) + salto
                if heredada and i in registro:
                    registro[i]["historica"] = True
                continue
            origen, d = par
            if heredada and previa["cid"] != d["cid"]:
                pendientes[i] = "esperando confirmación propia ante cambio de guía"
                continue
            if heredada and not logo:
                cab=conservar(i,cab,alias,previa,opciones)
                logo=atributo(cab,"tvg-logo")
                reservas.pop(i,None)
                if logo:bloque[j]=cab+salto
            if not logo:
                marcas.append(poner_atributo(cab.rsplit(",", 1)[0] + "," + d["canal"], "tvg-id", d["cid"])
                              + "\n" + bloque[j+1].strip() + "\n")
            aceptadas[i] = bloque, j, alias, cab, salto, cid, logo, origen, d
    logos = {}
    if marcas:
        try:
            salida = mantenimiento_iptv.asegurar_logos_elcano("".join(marcas), "", clave_epg_segura,
                catalogos_para_logos(), estado, registros=REGISTROS_EPG_AUTO, forzar=False).splitlines()
            for h, url in zip(salida[::2], salida[1::2]):
                logos[clave_enlace_elcano(url)[1]] = atributo(h, "tvg-logo")
        except (OSError, ValueError, TypeError):
            pass  # La falta temporal de una imagen no bloquea la guía ni la publicación.
    for i, (bloque, j, alias, cab, salto, cid, logo, origen, d) in aceptadas.items():
        cambios = {}
        if not cid:
            cambios["tvg-id"] = d["cid"]
        if not logo:
            if logos.get(i):
                cambios["tvg-logo"] = logos[i]
            else:
                pendientes[i] = "logo pendiente de validación"
        for k, valor in cambios.items():
            cab = poner_atributo(cab, k, valor)
        if cambios or i in registro:
            bloque[j] = cab + salto
            registro[i] = {**registro.get(i, {}), **cambios, "alias": alias, "origen": origen,
                           "canal": d["canal"], "cid": d["cid"], "fecha": d["fecha"], "historica": True}
    META_AUTO["reservas_tv_v1"] = reservas
    META_AUTO["confirmaciones_tv_v1"] = archivo
    META_AUTO["pendientes_herencia_tv_v1"] = pendientes


def heredar_tv(automatico, personal):
    """Compartir solo datos contrastados. Nunca compartir el estado de reproducción."""
    ahora = time.time()
    memoria = META_AUTO.get("identidades_tv_v1", {})
    previas = META_AUTO.get("herencia_tv_v1", {})
    registro = {}
    bloques = [texto.splitlines(keepends=True) for texto in (automatico, personal)]
    familias = {}
    for bloque in bloques:
        for j, linea in enumerate(bloque[:-1]):
            if not linea.startswith("#EXTINF:") or "," not in linea:
                continue
            alias = linea.rsplit(",", 1)[1].strip()
            tipo, i = clave_enlace_elcano(bloque[j+1].strip())
            familia = clave_epg_segura(alias)
            if (tipo != "ace" or not familia or excluido_elcano_v1(alias)
                    or mantenimiento_iptv.clave_evento_dinamico(linea)
                    or atributo(linea, "epg-senal-sin-verificar") or atributo(linea, "epg-provisional")):
                continue
            cid = atributo(linea, "tvg-id")
            logo = atributo(linea, "tvg-logo")
            propia = identificacion_local((tipo, i), alias)
            previa = previas.get(i, {})
            if (misma_designacion_tv(previa.get("alias"), alias) or
                    (previa.get("historica") and previa.get("canal") and previa.get("cid") and
                     alias_historico_tv(alias) in denominaciones_tv(previa, tuple(registros_epg_recientes(ahora))))):
                previa = dict(previa, alias=alias)
            else:
                previa = {}
            familias.setdefault(familia, {})[i] = (bloque, j, alias, cid, logo, propia, previa)

    def coincide(i, alias, cid, donante):
        dato = memoria.get(i, {})
        if not misma_designacion_tv(dato.get("alias"), alias):
            return False
        # Exigir observación del receptor. El nombre y el picon calculado no son evidencia.
        if dato.get("estado") == "confirmado":
            return False
        muestras = [x for x in dato.get("historial", []) if 0 <= ahora-x.get("fecha",0) < 21600]
        if not muestras or any(x.get("ids") and x["ids"] != [cid] for x in muestras):
            return False
        ultima = muestras[-1]
        if ultima.get("ids") != [cid] or not ultima.get("marcas"):
            return False
        a, b = set(ultima.get("firma", [])), set(donante.get("firma", []))
        return (min(len(a),len(b)) >= 35 and len(a & b) >= .76 * max(len(a),len(b))
                and abs(ultima["fecha"]-donante["fecha"]) <= 21600)

    def picon(url, alias, d):
        ref = mantenimiento_iptv.referencia_logo(url, {})
        if not ref:
            return False
        repo, ruta = ref
        arbol = META_AUTO.get("catalogos_logos", {}).get(repo, {}).get("archivos", {})
        if not arbol.get(ruta):
            return False
        nombre = ruta.rsplit("/", 1)[-1][:-4]
        clave = mantenimiento_iptv.clave_logo_elcano
        return clave(nombre, clave_epg_segura) in {
            clave(alias, clave_epg_segura), clave(d["canal"], clave_epg_segura)}

    for grupo in familias.values():
        donantes = {}
        ids = set()
        for i, (_, _, alias, cid, logo, propia, previa) in grupo.items():
            if cid and cid != previa.get("tvg-id"):
                ids.add(cid)
            if propia:
                ids.add(propia["cid"])
                if propia["cid"] == cid and cid in EPG_VIGENTES:
                    donantes[i] = propia
            elif (cid and cid in EPG_VIGENTES and logo and not previa
                  and epg_acreditada_elcano(alias, cid)):
                # Referencia de catálogo para completar logo con la misma guía acreditada.
                # Sin huella audiovisual no puede transmitir la guía a una ficha sin identificar.
                donantes[i] = dict(canal=alias, cid=cid, fecha=int(ahora))
        for i, (bloque, j, alias, cid, logo, propia, previa) in grupo.items():
            cab = bloque[j].rstrip("\r\n")
            salto = bloque[j][len(cab):]
            vigente = {k:v for k,v in (("tvg-id",cid),("tvg-logo",logo)) if v and previa.get(k)==v}
            if propia and previa and propia["cid"] != previa["cid"]:
                # Retirar únicamente valores de la herencia anterior que sigan intactos.
                if ("tvg-id" in vigente or not cid) and propia["cid"] in EPG_VIGENTES:
                    cab = poner_atributo(cab, "tvg-id", propia["cid"])
                    vigente.pop("tvg-id", None)
                if "tvg-logo" in vigente:
                    cab = re.sub(r'\btvg-logo="[^"]*"', 'tvg-logo=""', cab, count=1)
                    vigente.pop("tvg-logo")
                bloque[j] = cab + salto
            if vigente:
                registro[i] = {**{k:previa[k] for k in ("alias","cid","canal","origen","fecha")}, **vigente}
            if len(ids) != 1 or (logo and cid) or propia or len(grupo) < 2:
                continue
            for origen, d in donantes.items():
                destino = d["cid"]
                if (i == origen or cid and cid != destino or pais_epg_incompatible(alias, destino)
                        or not (coincide(i, alias, destino, d) or
                                cid == destino and not previa and epg_acreditada_elcano(alias, cid))):
                    continue
                cambios = {}
                if not cid:
                    cambios["tvg-id"] = destino
                imagen = grupo[origen][4]
                if not logo and imagen and picon(imagen, alias, d):
                    cambios["tvg-logo"] = imagen
                if cambios:
                    for atributo_tv, valor in cambios.items():
                        cab = poner_atributo(cab, atributo_tv, valor)
                    bloque[j] = cab + salto
                    registro[i] = dict(vigente, **cambios, alias=alias, origen=origen, canal=d["canal"],
                                       cid=destino, fecha=d["fecha"])
                    break
    herencia_historica_tv(familias, memoria, registro, ahora)
    META_AUTO["herencia_tv_v1"] = registro
    return tuple("".join(b) for b in bloques)


texto_nuevo_elcano = asegurar_epg_sky_final(texto_nuevo_elcano)
cuerpo_personal = asegurar_epg_sky_final(cuerpo_personal)
from mantenimiento_iptv import completar_senales_verificadas
texto_nuevo_elcano = completar_senales_verificadas(texto_nuevo_elcano, EPG_VIGENTES)
cuerpo_personal = completar_senales_verificadas(cuerpo_personal, EPG_VIGENTES, personal=True)
texto_nuevo_elcano, alias_tv = aplicar_identificaciones(texto_nuevo_elcano)
texto_nuevo_elcano = validar_epg_elcano(texto_nuevo_elcano)
texto_nuevo_elcano = mantenimiento_iptv.asegurar_logos_elcano(
    texto_nuevo_elcano, vista_publicada_anterior, clave_epg_segura, catalogos_para_logos(),
    estado_mantenimiento if estado_mantenimiento is not None else {},
    registros=REGISTROS_EPG_AUTO, forzar=FORZAR_METADATOS,
)
texto_nuevo_elcano = restaurar_alias(texto_nuevo_elcano, alias_tv)
cuerpo_personal = completar_huecos_personales_tv(cuerpo_personal)
if REORGANIZACION_V1:
    cuerpo_personal, renovaciones_personales_v1 = renovar_personales_elcano(
        zona_anterior, texto_nuevo_elcano, cuerpo_personal
    )
    if renovaciones_personales_v1:
        reporte.extend(["", "## Renovaciones personales inequivocas"] + ["- " + n for n in renovaciones_personales_v1])

# ==========================================================
# CABECERA M3U
# ==========================================================
def aplicar_vetos_dinamicos(texto):
    # También en el relevo. No convertir una observación pasada en identificación nueva.
    memoria = META_AUTO.get("identidades_tv_v1", {})
    lineas, fichas = entradas_formato_elcano(texto)
    for pos, _, h, url, nombre, _ in fichas:
        clave = mantenimiento_iptv.clave_evento_dinamico(h)
        if not clave:
            continue
        tipo, i = clave_enlace_elcano(url)
        dato = memoria.get(i,{})
        if (tipo=="ace" and dato.get("dinamica")==clave and
                misma_designacion_tv(dato.get("alias"), nombre)):
            lineas[pos] = mantenimiento_iptv.ocultar_guia_evento(lineas[pos],dato.get("vetos",{}))
    return "".join(lineas)


texto_nuevo_elcano = aplicar_vetos_dinamicos(texto_nuevo_elcano)
cuerpo_personal = aplicar_vetos_dinamicos(cuerpo_personal)
texto_nuevo_elcano, cuerpo_personal = heredar_tv(texto_nuevo_elcano, cuerpo_personal)
texto_nuevo_elcano = ajustar_guias_sky_uk(texto_nuevo_elcano)
# Fotografía de campos esperados antes de construir las vistas y derivadas.
fuente_control_tv = (entradas_formato_elcano(texto_nuevo_elcano)[1] +
                     entradas_formato_elcano(cuerpo_personal)[1])

# Conservar las fuentes originales y solo las adicionales utilizadas.
ids_usados = set(re.findall(r'tvg-id="([^"]+)"', texto_nuevo_elcano + cuerpo_personal))
if ID_EPG_GOLF_UK in ids_usados and URL_EPG_GOLF_UK not in URLS_EPG:
    URLS_EPG.append(URL_EPG_GOLF_UK)
URLS_EPG[:] = [u for u in URLS_EPG if u in URLS_EPG_BASE
    or (u == URL_EPG_GOLF_UK and ID_EPG_GOLF_UK in ids_usados)
    or (u == URL_EPG_SKY_MX and ID_EPG_SKY_MX in ids_usados)
    or ids_usados.intersection(REGISTROS_EPG_AUTO.get(u, {}).get("canales", {}))]
META_AUTO["fuentes"] = list(URLS_EPG)
META_AUTO["logos_exactos"] = LOGOS_MEMORIA
META_AUTO["epg_por_identidad"] = EPG_MEMORIA
META_AUTO["logos_fallidos"] = LOGOS_FALLIDOS
try:
    CARPETA_LOCAL.mkdir(parents=True, exist_ok=True)
    CACHE_AUTO.write_text(json.dumps(META_AUTO, ensure_ascii=False), encoding="utf-8")
except OSError as error:
    print(f"AVISO memoria local: {error}")

cabecera_m3u = (
    '#EXTM3U url-tvg="' + ",".join(URLS_EPG) + '" '
    + 'tvg-shift="0" refresh="3600"'
    + salto
    + "#EXTVLCOPT:network-caching=1000"
    + salto
    + '#EXTGRP: group-title=" ELCANO [MÁXIMA CALIDAD]" '
    'group-logo="https://raw.githubusercontent.com/davidmuma/picons_dobleM/master/icon/M%2B%20LaLiga.png"'
    + salto
    + salto
)

# ==========================================================
# MONTAR ARCHIVO CASA Y TAILSCALE
# ==========================================================

cuerpo_personal_limpio = "".join(
    linea
    for linea in cuerpo_personal.splitlines(keepends=True)
    if not re.match(r"^\s*#\s*Ultima sincronizacion:", linea, flags=re.IGNORECASE)
    and not re.fullmatch(r"\s*\(Subida autom[aá]tica\)\s*", linea, flags=re.IGNORECASE)
).rstrip("\r\n")

linea_sync = f"{salto}# Ultima sincronizacion: {timestamp_actual}"
cuerpo_personal_con_fecha = cuerpo_personal_limpio + linea_sync

separador = salto + salto

texto_final = (
    cabecera_m3u + texto_nuevo_elcano + separador + cuerpo_personal_con_fecha
)

bloque_tailscale_elcano = texto_nuevo_elcano.replace(
    "127.0.0.1:6878", f"{HOST_TAILSCALE}:6878"
)

cuerpo_tailscale_personal = cuerpo_personal_con_fecha.replace(
    "127.0.0.1:6878", f"{HOST_TAILSCALE}:6878"
)

texto_tailscale = (
    cabecera_m3u + bloque_tailscale_elcano + separador + cuerpo_tailscale_personal
)

if REORGANIZACION_V1:
    # El origen se conserva completo en comentarios autenticados; no es una segunda entrada reproducible.
    vista_personal, incorporados_v1, duplicados_v1, avisos_v1 = ordenar_vista_elcano(
        texto_nuevo_elcano, cuerpo_personal_con_fecha, grupos_origen_v1, salto, anterior=contenido_casa
    )
    texto_nuevo_elcano = origen_visible_elcano(texto_nuevo_elcano, vista_personal)
    cabecera_visible = "".join(l for l in cabecera_m3u.splitlines(keepends=True) if not l.startswith("#EXTGRP:"))
    texto_final = cabecera_visible + empaquetar_origen_elcano(texto_nuevo_elcano, salto) + separador + vista_personal
    texto_tailscale = texto_final.replace("127.0.0.1:6878", f"{HOST_TAILSCALE}:6878")
    reporte.extend(["", "## Organizacion por carpetas", f"- Enlaces de Elcano incorporados a la vista: {len(incorporados_v1)}",
                    f"- Repeticiones exactas omitidas en la vista: {len(duplicados_v1)}"])
    reporte.extend("- " + a for a in avisos_v1)
texto_amigos = texto_final

def construir_wiseplay(texto):
    """Derivar la lista completa de Casa, conservando metadatos y orden."""
    lineas = texto.splitlines()
    if not lineas or not re.match(r"^#EXTM3U(?:\s|$)", lineas[0]):
        raise ValueError("Wiseplay: cabecera M3U invalida.")
    salida = []
    pendiente = False
    entradas = enlaces = 0
    for linea in lineas:
        if not linea.strip():
            continue
        if linea.startswith("#EXTINF:"):
            if pendiente:
                raise ValueError("Wiseplay: canal sin enlace.")
            entradas += 1
            pendiente = True
        elif not linea.startswith("#"):
            if not pendiente:
                raise ValueError("Wiseplay: enlace sin canal.")
            m = re.fullmatch(r"http://127\.0\.0\.1:6878/ace/getstream\?id=([a-f0-9]{40})", linea, re.IGNORECASE)
            if m:
                linea = "acestream://" + m.group(1)
            elif not re.fullmatch(r"(?:https?://[^\s]+|acestream://[a-f0-9]{40})", linea, re.IGNORECASE):
                raise ValueError("Wiseplay: enlace inesperado.")
            elif re.match(r"https?://(?:127\.0\.0\.1|localhost):6878/", linea, re.IGNORECASE):
                raise ValueError("Wiseplay: enlace local AceStream no reconocido.")
            pendiente = False
            enlaces += 1
        salida.append(linea)
    if pendiente or not entradas or entradas != enlaces:
        raise ValueError("Wiseplay: lista incompleta o vacia.")
    return "\n".join(salida).rstrip() + "\n"

try:
    texto_wiseplay = construir_wiseplay(texto_final)
except ValueError as error:
    sys.exit(f"ERROR: {error} No se guardan las listas.")

# ==========================================================
# COMPROBACIONES FINALES ANTES DE ESCRIBIR
# ==========================================================

personal_validado = sin_generados_elcano(vista_personal) if REORGANIZACION_V1 else cuerpo_personal_limpio
personal_tailscale_validado = personal_validado.replace("127.0.0.1:6878", f"{HOST_TAILSCALE}:6878") if REORGANIZACION_V1 else cuerpo_tailscale_personal
if personal_validado not in (expandir_origen_elcano(texto_final) if REORGANIZACION_V1 else texto_final):
    sys.exit(
        "ERROR: La comprobacion de la zona personal ha fallado. "
        "No se guardan los archivos."
    )

if personal_tailscale_validado not in (expandir_origen_elcano(texto_tailscale) if REORGANIZACION_V1 else texto_tailscale):
    sys.exit(
        "ERROR: La zona personal de Tailscale no coincide. "
        "No se guardan los archivos."
    )

if f'tvg-id="{TGV_ID_MOVISTAR_UNIFICADO}"' not in texto_final and (
    not REORGANIZACION_V1 or any(
        identidad_orden_elcano(f[4]) == "MOVISTAR PLUS"
        for f in entradas_formato_elcano(vista_personal)[1]
    )
):
    sys.exit(
        "ERROR: No se ha aplicado el tvg-id unificado a Movistar. "
        "No se guardan los archivos."
    )

# Aplicar la presentacion exclusivamente despues de las comprobaciones canonicas.
if PRESENTACION_V1:
    vista_limpia = presentar_vista_elcano_v1(vista_personal, texto_nuevo_elcano)
    texto_final = cabecera_visible + empaquetar_origen_elcano(texto_nuevo_elcano, salto) + separador + vista_limpia
    texto_tailscale = texto_final.replace("127.0.0.1:6878", f"{HOST_TAILSCALE}:6878")
    texto_amigos = texto_final
    texto_wiseplay = construir_wiseplay(texto_final)
    if personal_validado not in expandir_origen_elcano(texto_final):
        sys.exit("ERROR: La presentacion no conserva la zona personal. No se guardan las listas.")

# El orden visible cambia despu?s de validar la presentaci?n y la zona personal.
if REORGANIZACION_V1:
    try:
        _, fichas_fuente_orden = entradas_formato_elcano(texto_nuevo_elcano)
        ordenado = agrupar_vista(
            texto_final, entradas=entradas_formato_elcano,
            identidad_original=identidad_orden_elcano, familias=FAMILIAS_NUMERADAS_V1,
            clave_enlace=clave_enlace_elcano,
            origen_elcano={clave_enlace_elcano(ficha[3]) for ficha in fichas_fuente_orden},
        )
        ordenado_tailscale = ordenado.replace("127.0.0.1:6878", f"{HOST_TAILSCALE}:6878")
        ordenado_wiseplay = construir_wiseplay(ordenado)
    except (ValueError, TypeError, KeyError):
        print("Elcano: orden adicional aplazado. Se conserva la vista habitual validada.")
    else:
        texto_final = texto_amigos = ordenado
        texto_tailscale = ordenado_tailscale
        texto_wiseplay = ordenado_wiseplay

# ==========================================================
# GUARDAR ARCHIVOS
# ==========================================================

if REORGANIZACION_V1 and estado_mantenimiento is not None:
    _, fichas_origen = entradas_formato_elcano(texto_nuevo_elcano + separador + cuerpo_personal_con_fecha)
    _, fichas_visibles = entradas_formato_elcano(texto_final)
    categorias = mantenimiento_iptv.categorias_informe(
        fichas_origen, fichas_visibles, clave_enlace_elcano,
        estado_mantenimiento.get("categorias_informe"),
    )
    estado_mantenimiento["categorias_informe"] = categorias
    reporte = [mantenimiento_iptv.categoria_en_detalle(linea, categorias) for linea in reporte]
_, vista_informe = entradas_formato_elcano(texto_final)
_, vista_anterior_informe = entradas_formato_elcano(vista_publicada_anterior)
ahora_informe = time.time()
guia_dardos_informe = (REGISTROS_EPG_AUTO.get(URL_EPG_GOLF_UK, {})
                       if URL_EPG_GOLF_UK in URLS_EPG else {})
reporte = mantenimiento_iptv.aclarar_clasificacion_dardos(
    reporte, vista_informe, guia_dardos_informe,
    id_dardos=ID_EPG_DARDOS_UK, es_dardos=es_dardos_uk, ahora=ahora_informe,
)
if estado_mantenimiento is not None:
    control_tv = mantenimiento_iptv.control_vista_tv(
        fuente_control_tv, [vista_informe] + [entradas_formato_elcano(txt)[1] for txt in
        (texto_tailscale, texto_amigos, texto_wiseplay)], clave_enlace_elcano, REGISTROS_EPG_AUTO,
        URLS_EPG, META_AUTO, estado_mantenimiento, ahora_informe)
    heredadas_tv = META_AUTO.get("herencia_tv_v1", {})
    reporte.append(f"- Señales con herencia acreditada en la vista: {sum(clave_enlace_elcano(f[3])[1] in heredadas_tv for f in vista_informe)}.")
    for _, _, _, url, nombre, _ in vista_informe:
        i = clave_enlace_elcano(url)[1]
        if i in control_tv:
            reserva = META_AUTO.get("reservas_tv_v1", {}).get(i)
            edad = f" · evidencia de hace {int(max(0, ahora_informe-reserva['fecha'])//3600)} h" if reserva else ""
            reporte.append(f"- {nombre} · {', '.join(control_tv[i])}{edad}")
    reporte.extend(mantenimiento_iptv.informe_vista_publicada(
        vista_informe, estado_mantenimiento, REGISTROS_EPG_AUTO, URLS_EPG,
        proteccion_dardos=es_dardos_uk, ahora=ahora_informe,
        fichas_anteriores=vista_anterior_informe, clave_enlace=clave_enlace_elcano,
    ))
    estado_mantenimiento.pop("informe_logos_ciclo", None)
else:
    reporte.extend(["", "## Vista publicada", f"- Fichas actuales: {len(vista_informe)}"])
auto_tv = [f for f in vista_informe if atributo(f[2], "elcano-gestion") == "auto-v1"]
reporte.extend(["", "## Identidad de Elcano",
    "- Revisión progresiva por señal. Windows conserva las evidencias de imagen y guía y revisa las alternativas con vídeo. La nube no genera muestras locales.",
    f"- Señales automáticas {len(auto_tv)}. Sin logo {sum(not atributo(f[2], 'tvg-logo') for f in auto_tv)}. Sin identificador EPG {sum(not atributo(f[2], 'tvg-id') for f in auto_tv)}.",
    f"- Identidades locales corroboradas en uso {len(alias_tv)}. Las señales pendientes se conservan para el próximo sondeo del PC."])
(CARPETA_LISTAS / "ultimos_cambios.md").write_text("\n".join(reporte), encoding="utf-8")

# Copias locales fuera de GitHub, sin recuperar ni conservar canales retirados.
carpeta_copia = CARPETA_LOCAL / "copias" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
try:
    carpeta_copia.mkdir(parents=True, exist_ok=False)
    for archivo in (archivo_casa, archivo_tailscale, archivo_amigos, archivo_wiseplay):
        if archivo.is_file():
            shutil.copy2(archivo, carpeta_copia / archivo.name)
    print(f"Copia de seguridad: {carpeta_copia}")
except OSError as error:
    sys.exit(f"ERROR creando copia de seguridad: {error}. No se modifican las listas.")

archivo_casa.write_bytes(texto_final.encode("utf-8"))
archivo_tailscale.write_bytes(texto_tailscale.encode("utf-8"))
archivo_amigos.write_bytes(texto_amigos.encode("utf-8"))
archivo_wiseplay.write_bytes(texto_wiseplay.encode("utf-8"))

if estado_mantenimiento is not None:
    try:
        mantenimiento_iptv.finalizar(CARPETA_LOCAL, estado_mantenimiento)
    except Exception as error:
        print(f"AVISO guardando estado de mantenimiento: {error}")

print("==========================================")
print("SINCRONIZACION COMPLETADA CON TAILSCALE")
print("==========================================")
print(f"Canales procesados: {len(canales_ordenados)}")
print(f"Canales nuevos: {len(agregados)}")
print(f"Canales eliminados: {len(eliminados)}")
print("M+ 0 y Movistar Plus unificados con logo moderno y EPG")
print("Onetoro y Primera Federacion configurados")
print("Carpetas personales: adaptadas a Tailscale en Canales m3u")
print("Casa, Tailscale, Amigos y Wiseplay: actualizados")
print("==========================================")
