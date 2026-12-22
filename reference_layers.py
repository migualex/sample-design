# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
"""
Reference layers of the tile: Prodes masks (counter-mask) and TerraClass.

Sections: prodes_masks, terraclass (merged in 0.8.7).
"""


# ===========================================================================
# prodes_masks
# ===========================================================================
#
# Reference layers of the task tile (for NF: TerraBrasilis "Máscara de área acumulada de
# supressão da vegetação nativa não florestal (2000)" and "Hidrografia em não floresta"),
# read only inside the tile and stored in the work package (layer "mascara"), so they also
# work offline. They are drawn as outlines only, as a visual reference over the images.
#
# A source is either an API collection (the NF layers are only published as shapefiles, so
# setup_databases.py nf loads them into the NF database and the API serves them by bbox) or a
# TerraBrasilis WFS layer ('workspace:layer').

import json
import urllib.parse
import urllib.request

from qgis.core import (Qgis, QgsWkbTypes, QgsFeature, QgsFillSymbol, QgsGeometry,
                       QgsProject, QgsCategorizedSymbolRenderer, QgsRendererCategory,
                       QgsSingleSymbolRenderer)

from . import workers
from .api import geojson_to_wkt

WFS_URL = 'https://terrabrasilis.dpi.inpe.br/geoserver/ows'
MASK_PROP = 'sampledesign/mascara'   # marks the mask layer in the project
# bump when the processing or the layers change, so packages download the mask again
# (2: invalid TerraBrasilis polygons repaired before clipping; 3: NF reference layers)
MASK_VERSION = 8   # 4: NF increments and residue; 5: general hydrography and forest counter-mask;
                   # 6: Pantanal; 7: Pantanal counter-mask of the tile; 8: Pantanal from the API,
                   # separate layers plus the counter-mask (Pantanal 2023 re-downloads by 'ano')
_TIMEOUT = 180

# names shown in the legend for each origem
ORIGEM_NOMES = {
    'supressao_nf': 'Supressão da vegetação nativa não florestal (acumulada 2000)',
    'hidrografia_nf': 'Hidrografia em não floresta',
    'incremento_nf': 'Incrementos de supressão da vegetação nativa não florestal',
    'residuo_nf': 'Resíduo anual na supressão da vegetação nativa não florestal',
    'hidrografia': 'Hidrografia',
    'contramascara_floresta': 'Contramáscara das áreas florestais',
    'hidrografia_ptn': 'Hidrografia (Prodes Pantanal)',
    'supressao_ptn': 'Área acumulada de supressão de vegetação nativa até 2000 (Prodes Pantanal)',
    'incremento_ptn': 'Incremento anual na supressão da vegetação nativa de 2004 a 2023 (Prodes Pantanal)',
    'residuo_ptn': 'Resíduo anual na supressão da vegetação nativa até 2023 (Prodes Pantanal)',
    'marco_ue_ptn': 'Marco UE 2020 (Prodes Pantanal)',
    'contramascara_tile': 'Contramáscara do tile (fora do desmatamento Prodes)',
}
# what each mask is: tooltip of the layer in the Layers panel (separate masks)
ORIGEM_DESCRICAO = {
    'hidrografia_ptn': 'Corpos d\'água (rios, lagoas e áreas alagáveis) mapeados pelo Prodes Pantanal. '
                       'Não são áreas de desmatamento.',
    'supressao_ptn': 'Área de vegetação nativa já suprimida até o ano 2000, ponto de partida do '
                     'mapeamento anual do Prodes Pantanal.',
    'incremento_ptn': 'Supressão nova detectada a cada ano pelo Prodes Pantanal, de 2004 até 2023.',
    'marco_ue_ptn': 'Desmatamento do marco da União Europeia (corte em 31/12/2020), Prodes Pantanal.',
    'contramascara_tile': 'Cobre a parte do tile fora do desmatamento Prodes (supressão acumulada '
                          'até 2000, incremento anual de 2004 a 2023, resíduo até 2023 e marco UE), '
                          'deixando à vista só a área a ser analisada.',
    'residuo_ptn': 'Desmatamento de anos anteriores que não pôde ser visto no ano em que ocorreu '
                   '(por exemplo, por nuvens) e foi incluído depois, até 2023.',
}
MASK_GROUP = 'Máscaras de referência'
# origens drawn as a translucent fill (no outline) instead of an outline
FILLED = {'contramascara_floresta', 'contramascara_tile'}


def _fetch_wfs(typename, bbox):
    """GeoJSON features of a WFS layer inside bbox (lon/lat: xmin, ymin, xmax, ymax)."""
    params = {
        'service': 'WFS', 'version': '1.1.0', 'request': 'GetFeature',
        'typeName': typename, 'outputFormat': 'application/json',
        'BBOX': ','.join(f'{v:.6f}' for v in bbox) + ',EPSG:4326',
    }
    req = urllib.request.Request(f'{WFS_URL}?{urllib.parse.urlencode(params)}',
                                 headers={'User-Agent': 'SampleDesign-QGIS'})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return json.loads(resp.read().decode('utf-8')).get('features') or []


def _fetch_api(client, collection, bbox):
    """Features of an API collection intersecting bbox (lon/lat)."""
    if client is None:
        raise RuntimeError(f'API indisponível para ler {collection}')
    # bbox in the storage CRS (EPSG:4674, lon/lat): pygeoapi 0.21 swaps the axes when it
    # converts a CRS84 bbox to EPSG:4674 and then finds nothing; in the storage CRS the bbox
    # is used as is
    return client.list_items(collection, {
        'bbox': ','.join(f'{v:.6f}' for v in bbox),
        'bbox-crs': 'http://www.opengis.net/def/crs/EPSG/0/4674',
    })


# kept for older callers/tests
_fetch_layer = _fetch_wfs


def fetch_tile_mask(tile_geom, year, layers, log=None, client=None, counter=None):
    """
    Reference features of the tile: list of (origem, ano, classe, QgsGeometry), clipped to
    the tile. layers = [(source, origem, by_year)], by_year False (all years), True (up to
    year) or (first, last); source 'workspace:layer' is read
    from the TerraBrasilis WFS, any other name from the API collection of that name.
    counter = origens of interest: the rest of the tile becomes one 'contramascara_tile'
    feature (filled), so only those areas stay visible.
    """
    log = log or (lambda m: None)
    bb = tile_geom.boundingBox()
    bbox = (bb.xMinimum(), bb.yMinimum(), bb.xMaximum(), bb.yMaximum())
    out = []
    for source, origem, by_year in layers:
        nome = ORIGEM_NOMES.get(origem, origem)
        if ':' in source:
            log(f'Máscara: baixando {nome} do TerraBrasilis')
            feats = workers.call_wait(_fetch_wfs, source, bbox)
        else:
            log(f'Máscara: baixando {nome} da API')
            feats = workers.call_wait(_fetch_api, client, source, bbox)
        n = 0
        for f in feats:
            p = f.get('properties') or {}
            ano = p.get('year')
            if by_year and ano is not None:
                # True: up to the mask year; (first, last): only those years
                lo, hi = by_year if isinstance(by_year, (tuple, list)) else (None, year)
                if (lo is not None and int(ano) < lo) or (hi is not None and int(ano) > hi):
                    continue
            wkt = geojson_to_wkt(f.get('geometry'))
            if not wkt:
                continue
            g = QgsGeometry.fromWkt(wkt)
            if g.isEmpty():
                continue
            # many TerraBrasilis polygons are invalid (self-intersections): clipped as they
            # are they turn into broken shapes, so repair them first
            if not g.isGeosValid():
                g = g.makeValid()
            if not g.intersects(tile_geom):
                continue
            g = g.intersection(tile_geom)
            if QgsWkbTypes.flatType(g.wkbType()) == Qgis.WkbType.GeometryCollection:
                g.convertGeometryCollectionToSubclass(Qgis.GeometryType.Polygon)
            if g.isEmpty() or g.area() <= 0:
                continue
            try:
                ano = int(ano) if ano not in (None, '') else None
            except (TypeError, ValueError):
                ano = None
            out.append((origem, ano, str(p.get('class_name') or p.get('main_class') or ''), g))
            n += 1
        log(f'Máscara: {n} polígono(s) de {nome}.')
    if counter:
        keep = [g for o, _a, _c, g in out if o in counter]
        rest = tile_geom.difference(QgsGeometry.unaryUnion(keep)) if keep else QgsGeometry(tile_geom)
        if QgsWkbTypes.flatType(rest.wkbType()) == Qgis.WkbType.GeometryCollection:
            rest.convertGeometryCollectionToSubclass(Qgis.GeometryType.Polygon)
        if not rest.isEmpty() and rest.area() > 0:
            out.insert(0, ('contramascara_tile', None, '', rest))
        log('Máscara: contramáscara do tile pronta (fora do desmatamento Prodes).')
    return out


def write_mask(layer, features):
    """Replaces the content of the package mask layer."""
    pr = layer.dataProvider()
    pr.truncate()
    novos = []
    for origem, ano, classe, g in features:
        g = QgsGeometry(g)
        g.convertToMultiType()
        f = QgsFeature(layer.fields())
        f.setGeometry(g)
        f['origem'] = origem
        f['ano'] = ano
        f['classe'] = classe
        novos.append(f)
    if novos:
        pr.addFeatures(novos)
    layer.updateExtents()
    return len(novos)


MASK_FILL = '0,0,0,155'   # black, alpha 155: fill of every mask


def _outline_symbol(color, width=0.5):
    """Black translucent fill (alpha 155) with the coloured outline of the layer."""
    return QgsFillSymbol.createSimple({
        'style': 'solid', 'color': MASK_FILL,
        'outline_style': 'solid', 'outline_color': color, 'outline_width': str(width),
        'outline_width_unit': 'MM',
    })


def _fill_symbol(color):
    """Black translucent fill without outline (the forest counter-mask)."""
    return QgsFillSymbol.createSimple({'style': 'solid', 'color': color, 'outline_style': 'no'})


def style_mask(layer, colors, hollow=False):
    """
    Every mask: black fill (alpha 155) with one outline colour per origem (e.g. suppression
    yellow, hydrography blue); origens in FILLED (counter-masks) are fill only, no outline,
    drawn below the others. hollow: only the counter-masks are drawn (they already cover what
    is not to be looked at); the other layers stay in the package but have no symbol.
    """
    cats = []
    for origem, color in colors.items():
        filled = origem in FILLED
        if hollow and not filled:
            continue
        sym = _fill_symbol(color) if filled else _outline_symbol(color)
        sym.symbolLayer(0).setRenderingPass(0 if filled else 1)
        cats.append(QgsRendererCategory(origem, sym, ORIGEM_NOMES.get(origem, origem)))
    renderer = QgsCategorizedSymbolRenderer('origem', cats)
    renderer.setUsingSymbolLevels(True)
    layer.setRenderer(renderer)
    layer.setOpacity(1.0)
    layer.triggerRepaint()


def add_separate_masks(items, images_prop, color=MASK_FILL, group_name=MASK_GROUP):
    """
    One layer per mask (items = [(origem, layer)]), each with a translucent black fill and no
    outline, in a group right above the images, so each one can be switched off on its own.
    The layer name says what it is; the tooltip (abstract) explains it. group_name=None:
    the layers go straight above the images, without a group.
    """
    project = QgsProject.instance()
    root = project.layerTreeRoot()
    idx = len(root.children())
    for i, node in enumerate(root.children()):
        if node.customProperty(images_prop) is not None:
            idx = i
            break
    group = None
    if group_name:
        group = root.insertGroup(idx, group_name)
        group.setCustomProperty(MASK_PROP, '1')
    for i, (origem, layer) in enumerate(items):
        layer.setName(ORIGEM_NOMES.get(origem, origem))
        texto = ORIGEM_DESCRICAO.get(origem, '')
        if texto:
            props = getattr(layer, 'serverProperties', None)
            if props is not None and hasattr(props(), 'setAbstract'):
                props().setAbstract(texto)
            else:
                layer.setAbstract(texto)
        layer.setRenderer(QgsSingleSymbolRenderer(_fill_symbol(color)))
        layer.setOpacity(1.0)
        layer.setCustomProperty(MASK_PROP, '1')
        project.addMapLayer(layer, False)
        if group is not None:
            group.addLayer(layer)
        else:
            root.insertLayer(idx + i, layer)
    return group


def add_above_images(layer, images_prop):
    """Adds the mask layer right above the image group (below the sample layers)."""
    project = QgsProject.instance()
    root = project.layerTreeRoot()
    project.addMapLayer(layer, False)
    idx = len(root.children())
    for i, node in enumerate(root.children()):
        if node.customProperty(images_prop) is not None:
            idx = i
            break
    root.insertLayer(idx, layer)
    layer.setCustomProperty(MASK_PROP, '1')


def remove_masks():
    project = QgsProject.instance()
    ids = [lid for lid, lyr in project.mapLayers().items() if lyr.customProperty(MASK_PROP) is not None]
    if ids:
        project.removeMapLayers(ids)
    root = project.layerTreeRoot()
    for group in [g for g in root.findGroups(True) if g.customProperty(MASK_PROP) is not None]:
        parent = group.parent()
        if parent is not None:
            parent.removeChildNode(group)


# ===========================================================================
# terraclass
# ===========================================================================
#
# TerraClass Amazônia (Embrapa/INPE) as auxiliary layers of the task tile.
#
# Raster, not vector: the TerraClass GeoServer serves the maps as WCS coverages, so only
# the piece of the tile is downloaded (about 5-10 s and 14 MB per year, ~0.4 MB once
# stored compressed), while the vector data is only offered for the whole biome. The clip
# is requested at ~30 m (the native TerraClass resolution; the coverage is resampled to
# 10 m in EPSG:3857), reprojected to EPSG:4674 (the CRS of every other layer of the task),
# cut to the tile outline and kept in a temporary folder of the QGIS session (not in the
# workspace). The folder is deleted when the package or the plugin is closed, and folders
# left by earlier sessions (QGIS killed) are deleted the next time.

import glob
import os
import shutil
import tempfile
import urllib.parse
import urllib.request

from osgeo import gdal, ogr, osr
from qgis.core import (QgsColorRampShader, QgsPalettedRasterRenderer, QgsProject,
                       QgsRasterLayer)
from qgis.PyQt.QtGui import QColor

WCS_URL = 'https://www.terraclass.gov.br/geoserver/ows'
COVERAGE = 'TerraClass__tc_amazonia_{year}_raster'
SCALE = '0.3333'          # 10 m coverage -> ~30 m
_TC_TIMEOUT = 300
TC_PROP = 'sampledesign/terraclass'   # marks the TerraClass layers in the project
GROUP_NAME = 'TerraClass'

# official legend (same codes and colours in 2022 and 2024, from the GeoServer SLD)
LEGEND = [
    (1, '#005500', 'Vegetação Natural Florestal Primária'),
    (2, '#0fc80f', 'Vegetação Natural Florestal Secundária'),
    (9, '#a8a800', 'Silvicultura'),
    (10, '#e6a04b', 'Pastagem Arbustiva/Arbórea'),
    (11, '#ffec87', 'Pastagem Herbácea'),
    (12, '#ff8828', 'Cultura Agrícola Perene'),
    (13, '#996400', 'Cultura Agrícola Semiperene'),
    (14, '#ffe300', 'Cultura Agrícola Temporária de 1 Ciclo'),
    (15, '#ffff00', 'Cultura Agrícola Temporária de Mais de 1 Ciclo'),
    (16, '#ad89cd', 'Mineração'),
    (17, '#ffa8c0', 'Urbanizada'),
    (20, '#e1e1e1', 'Outros Usos'),
    (22, '#ff0000', 'Desflorestamento no Ano'),
    (23, '#0000ff', "Corpo D'Água"),
    (25, '#ffffff', 'Não Observado'),
    (51, '#b4d79e', 'Natural Não Florestal'),
]


_TMP_PREFIX = 'sampledesign_terraclass_'
_tmp_dir = None


def _session_dir():
    """Temporary folder of this QGIS session (created on first use)."""
    global _tmp_dir
    if _tmp_dir is None or not os.path.isdir(_tmp_dir):
        _remove_stale_dirs()
        _tmp_dir = tempfile.mkdtemp(prefix=_TMP_PREFIX)
    return _tmp_dir


def _remove_stale_dirs():
    """Folders of earlier sessions (a folder still in use is locked and stays)."""
    for d in glob.glob(os.path.join(tempfile.gettempdir(), _TMP_PREFIX + '*')):
        if d != _tmp_dir:
            shutil.rmtree(d, ignore_errors=True)


def tile_file(package_path, year):
    base = os.path.splitext(os.path.basename(package_path))[0]
    return os.path.join(_session_dir(), f'{base}_terraclass_{year}.tif')


def cleanup(package_path=None):
    """
    Removes the TerraClass layers and every temporary file they used (clips, .part,
    .aux.xml); with package_path, also clips stored next to the package by older versions.
    """
    global _tmp_dir
    remove_layers()
    if _tmp_dir:
        shutil.rmtree(_tmp_dir, ignore_errors=True)
        _tmp_dir = None
    if package_path:
        base = os.path.splitext(package_path)[0]
        for f in glob.glob(glob.escape(base) + '_terraclass_*'):
            try:
                os.remove(f)
            except OSError:
                pass


def download_tile(year, tile_wkt_4674, out_path, log=None):
    """Clip of TerraClass `year` for the tile (WKT in EPSG:4674), saved as a compressed GeoTIFF."""
    log = log or (lambda m: None)
    gdal.UseExceptions()
    src = osr.SpatialReference(); src.ImportFromEPSG(4674)
    dst = osr.SpatialReference(); dst.ImportFromEPSG(3857)
    for s in (src, dst):
        s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    geom = ogr.CreateGeometryFromWkt(tile_wkt_4674)
    geom.Transform(osr.CoordinateTransformation(src, dst))
    x0, x1, y0, y1 = geom.GetEnvelope()
    q = [('service', 'WCS'), ('version', '2.0.1'), ('request', 'GetCoverage'),
         ('coverageId', COVERAGE.format(year=year)), ('format', 'image/tiff'),
         ('subset', f'X({x0:.2f},{x1:.2f})'), ('subset', f'Y({y0:.2f},{y1:.2f})'),
         ('scaleFactor', SCALE)]
    log(f'TerraClass {year}: baixando o recorte do tile')
    req = urllib.request.Request(f'{WCS_URL}?{urllib.parse.urlencode(q)}',
                                 headers={'User-Agent': 'SampleDesign-QGIS'})
    with urllib.request.urlopen(req, timeout=_TC_TIMEOUT) as resp:
        data = resp.read()
    if not data.startswith((b'II*', b'MM\x00*')):
        raise RuntimeError(f'resposta inesperada do TerraClass: {data[:200]!r}')
    raw = f'/vsimem/tc_{year}_raw.tif'
    cut = f'/vsimem/tc_{year}_cut.shp'
    gdal.FileFromMemBuffer(raw, data)
    try:
        # cut to the tile outline (outside = no data)
        drv = ogr.GetDriverByName('ESRI Shapefile')
        ds_cut = drv.CreateDataSource(cut)
        lyr = ds_cut.CreateLayer('tile', dst, ogr.wkbPolygon)
        f = ogr.Feature(lyr.GetLayerDefn()); f.SetGeometry(geom); lyr.CreateFeature(f)
        f = None; ds_cut = None
        tmp = out_path + '.part'
        out = gdal.Warp(tmp, raw, options=gdal.WarpOptions(
            format='GTiff', dstSRS='EPSG:4674', cutlineDSName=cut, cropToCutline=True,
            dstNodata=0, resampleAlg='near',
            creationOptions=['COMPRESS=DEFLATE', 'TILED=YES']))
        out = None   # closes the file (written to disk only now)
        os.replace(tmp, out_path)
    finally:
        gdal.Unlink(raw)
        for ext in ('shp', 'shx', 'dbf', 'prj'):
            try:
                gdal.Unlink(cut[:-3] + ext)
            except RuntimeError:
                pass
    return out_path


def raster_layer(path, year):
    """TerraClass layer with the official classes and colours."""
    lyr = QgsRasterLayer(path, f'TerraClass {year}')
    if not lyr.isValid():
        return None
    classes = [QgsPalettedRasterRenderer.Class(v, QColor(c), label) for v, c, label in LEGEND]
    lyr.setRenderer(QgsPalettedRasterRenderer(lyr.dataProvider(), 1, classes))
    lyr.setCustomProperty(TC_PROP, str(year))
    return lyr


def add_layers(layers, below_prop):
    """
    Adds the layers in a "TerraClass" group placed right above the node marked with
    `below_prop` (the images group), so the reference outlines stay on top. The layers
    come unchecked: they are opaque and would hide the images.
    """
    project = QgsProject.instance()
    root = project.layerTreeRoot()
    idx = len(root.children())
    for i, node in enumerate(root.children()):
        if node.customProperty(below_prop) is not None:
            idx = i
            break
    group = root.insertGroup(idx, GROUP_NAME)
    group.setCustomProperty(TC_PROP, '1')
    for lyr in layers:
        project.addMapLayer(lyr, False)
        node = group.addLayer(lyr)
        node.setItemVisibilityChecked(False)
    group.setExpanded(False)
    return group


def remove_layers():
    project = QgsProject.instance()
    ids = [lid for lid, lyr in project.mapLayers().items() if lyr.customProperty(TC_PROP) is not None]
    if ids:
        project.removeMapLayers(ids)
    root = project.layerTreeRoot()
    for g in [g for g in root.findGroups(True) if g.customProperty(TC_PROP) is not None]:
        (g.parent() or root).removeChildNode(g)
