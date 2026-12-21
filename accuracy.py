# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
"""
Accuracy assessment: Olofsson et al. (2014) estimators and reading R models/samples (RDS).

Sections: olofsson, rds (merged in 0.8.7).
"""


# ===========================================================================
# olofsson
# ===========================================================================
#
# Map validation by the method of Olofsson et al. (2013, 2014): sampling design, stratified
# random selection and area-weighted accuracy. No Qt here: everything may run in a worker.
#
# Same methodology and formulas of the Prodes Amazônia scripts (BiomasBR/prodes-amazonia,
# 07_validation_samples_stratification.R and 08_validation_accuracy_measurement.R), which use
# sits_sampling_design(), sits_stratified_sampling() and sits_accuracy() of the R package sits.

import csv
import json
import math
import os
import re

import numpy as np
from osgeo import gdal, ogr, osr

from . import workers

FULLMAP, DESMAT = 'fullmap', 'desmat'
TYPE_NAMES = {FULLMAP: 'Mapa completo (fullmap): todas as classes do mapa',
              DESMAT: 'Desmatamento Prodes (desmat): Deforestation e Other Classes'}

DEFORESTATION, OTHER = 'Deforestation', 'Other Classes'
DESMAT_CLASSES = [DEFORESTATION, OTHER]

# parameters of the reference script for each type of validation
DEFAULTS = {
    FULLMAP: {'std_err': 0.01, 'rare': 0.015, 'options': [120, 100, 75, 50, 30],
              'alloc': 'alloc_100', 'overhead': 1.2},
    DESMAT: {'std_err': 0.01, 'rare': 0.05, 'options': [120, 100],
             'alloc': 'alloc_100', 'overhead': 1.2},
}
EXPECTED_UA = {DEFORESTATION: 0.70, OTHER: 0.95, 'Corpo_Dagua': 0.95, 'Floresta': 0.95}
DEFAULT_UA = 0.70

RASTER_RES_M = 10      # polygons are rasterised at 10 m (Sentinel-2), as in the script
RASTER_NODATA = 255
_CHUNK = 512           # raster rows read at a time

F_ORIGINAL, F_VALIDATION = 'original_label', 'validation_label'
F_ANALYST, F_DATE, F_TILE = 'analista', 'data_rotulo', 'tile'
META_KEY = 'SAMPLE_DESIGN_VALIDACAO'


# ═══════════════════════════════════════════════════════════════════════
# Names
# ═══════════════════════════════════════════════════════════════════════
def guess_type(path):
    """Type of validation from the file name (None when the name does not say)."""
    n = os.path.basename(path or '').lower().replace('_', '-')
    if 'desmat' in n or 'grouped' in n or 'agrupado' in n:
        return DESMAT
    if 'fullmap' in n or 'full-map' in n or 'all-classes' in n:
        return FULLMAP
    return None


def class_key(name):
    """Class name for comparisons: "Other Classes" = "Other_Classes". The long names of the
    Amazônia NF map ("Supressao_de_Vegetacao_Natural_Nao_Florestal_...") do not fit in a list of
    values of PostgreSQL (63 characters), where they are "Supressao_Nao_Florestal_..."."""
    n = re.sub(r'[\s_]+', ' ', str(name or '')).strip().lower()
    return n.replace('supressao de vegetacao natural nao florestal', 'supressao nao florestal')


# answers of the analyst that are not a class: the point cannot be interpreted
NOT_CLASS = ('border', 'borda', 'cloud', 'nuvem', 'shadow', 'sombra', 'erro segmentacao')


def pick_fields(names):
    """(map class, analyst label) among the fields of a points layer; None when missing."""
    f = {n.lower(): n for n in names}
    label = f.get(F_VALIDATION)
    orig = next((f[n] for n in (F_ORIGINAL, 'sits_label', 'label', 'class', 'classe') if n in f), None)
    if label is None and orig is not None and orig.lower() == F_ORIGINAL:
        label = f.get('label')       # tables with original_label + label
    return orig, label


def default_group(name):
    """Group of a map class in the "desmat" validation: recent clear cuts are deforestation, old
    ones (already in the Prodes mask) and everything else are Other Classes."""
    n = (name or '').lower().replace(' ', '_')
    if n.startswith('deforestation') or n.startswith('desmatamento'):
        return DEFORESTATION
    return DEFORESTATION if n.startswith('corte_raso') and 'antigo' not in n else OTHER


def expected_ua(name):
    return EXPECTED_UA.get(name, EXPECTED_UA.get((name or '').replace('_', ' '), DEFAULT_UA))


# ═══════════════════════════════════════════════════════════════════════
# Classified map
# ═══════════════════════════════════════════════════════════════════════
def is_vector(path):
    return os.path.splitext(path)[1].lower() in ('.gpkg', '.shp', '.geojson', '.json', '.fgb')


def _srs(ds_or_layer):
    """Spatial reference with x, y = lon, lat order."""
    ref = ds_or_layer.GetSpatialRef()
    if ref is None:
        raise RuntimeError('o mapa não tem sistema de coordenadas definido')
    ref = ref.Clone()
    ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return ref


def _wgs84():
    s = osr.SpatialReference()
    s.ImportFromEPSG(4326)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def _ident(name):
    return '"' + name.replace('"', '""') + '"'


def _lit(value):
    return "'" + str(value).replace("'", "''") + "'"


def _polygon_layer(ds):
    for i in range(ds.GetLayerCount()):
        lyr = ds.GetLayer(i)
        if ogr.GT_Flatten(lyr.GetGeomType()) in (ogr.wkbPolygon, ogr.wkbMultiPolygon, ogr.wkbUnknown,
                                                 ogr.wkbCurvePolygon, ogr.wkbMultiSurface):
            return lyr
    raise RuntimeError('o arquivo não tem camada de polígonos')


def vector_fields(path):
    """(fields usable as class, suggested one) of the polygons layer."""
    ds = gdal.OpenEx(path, gdal.OF_VECTOR)
    defn = _polygon_layer(ds).GetLayerDefn()
    names = [defn.GetFieldDefn(i).GetName() for i in range(defn.GetFieldCount())]
    text = [n for i, n in enumerate(names)
            if defn.GetFieldDefn(i).GetType() in (ogr.OFTString, ogr.OFTInteger, ogr.OFTInteger64)]
    best = next((n for w in ('class', 'classe', 'original_label', 'sits_label', 'label')
                 for n in text if n.lower() == w), text[0] if text else None)
    return text, best


def _distinct(ds, lyr, field):
    res = ds.ExecuteSQL(f'SELECT DISTINCT {_ident(field)} AS v FROM {_ident(lyr.GetName())}')
    out = sorted({str(f.GetField(0)) for f in res if f.GetField(0) not in (None, '')})
    ds.ReleaseResultSet(res)
    return out


def _pixel_m2(gt, srs, row, nrows):
    """Area of one pixel in m² (in degrees, at the latitude of the middle of these rows)."""
    if srs.IsGeographic():
        lat = math.radians(gt[3] + (row + nrows / 2) * gt[5])
        return abs(gt[1] * gt[5]) * 111320.0 * math.cos(lat) * 110574.0
    return abs(gt[1] * gt[5]) * srs.GetLinearUnits() ** 2


def _rasterize(path, field, codes, out):
    """Polygons -> raster of class codes (10 m, Int16, all touched), as in the script."""
    ds = gdal.OpenEx(path, gdal.OF_VECTOR)
    lyr = _polygon_layer(ds)
    srs = _srs(lyr)
    x0, x1, y0, y1 = lyr.GetExtent()
    res = RASTER_RES_M / 111320.0 if srs.IsGeographic() else RASTER_RES_M / srs.GetLinearUnits()
    w, h = max(1, int(round((x1 - x0) / res))), max(1, int(round((y1 - y0) / res)))
    if w * h > 4e9:
        raise RuntimeError('o mapa é grande demais para ser rasterizado a 10 m; use o mapa em GeoTIFF')
    case = ' '.join(f'WHEN {_lit(n)} THEN {c}' for n, c in codes.items())
    geom = lyr.GetGeometryColumn() or 'geometry'
    dialect = '' if ds.GetDriver().ShortName == 'GPKG' else 'SQLITE'
    res_lyr = ds.ExecuteSQL(f'SELECT {_ident(geom)}, CASE CAST({_ident(field)} AS TEXT) {case} END AS cod '
                            f'FROM {_ident(lyr.GetName())} WHERE {_ident(field)} IS NOT NULL',
                            dialect=dialect)
    dst = gdal.GetDriverByName('GTiff').Create(
        out, w, h, 1, gdal.GDT_Int16, ['COMPRESS=DEFLATE', 'ZLEVEL=1', 'TILED=YES', 'BIGTIFF=IF_SAFER'])
    dst.SetGeoTransform((x0, res, 0, y1, 0, -res))
    dst.SetProjection(srs.ExportToWkt())
    band = dst.GetRasterBand(1)
    band.SetNoDataValue(RASTER_NODATA)
    band.Fill(RASTER_NODATA)

    def go_on(*_):
        return 0 if workers.cancelled() else 1
    gdal.RasterizeLayer(dst, [1], res_lyr, options=['ATTRIBUTE=cod', 'ALL_TOUCHED=TRUE'], callback=go_on)
    ds.ReleaseResultSet(res_lyr)
    dst.FlushCache()
    dst = None
    workers.check()


def _raster_names(path):
    """({value: name}, {value: '#colour'}) from the .qml next to it, the category names or the
    attribute table of the raster."""
    names, colors = {}, {}
    qml = os.path.splitext(path)[0] + '.qml'
    if os.path.exists(qml):
        import xml.etree.ElementTree as ET
        try:
            for e in ET.parse(qml).iter('paletteEntry'):
                v = int(float(e.get('value')))
                if (e.get('label') or '').strip():
                    names[v] = e.get('label').strip()
                if e.get('color'):
                    colors[v] = e.get('color')[:7]
        except (ET.ParseError, ValueError, TypeError):
            pass
    if names:
        return names, colors
    ds = gdal.Open(path)
    band = ds.GetRasterBand(1)
    for i, n in enumerate(band.GetCategoryNames() or []):
        if n.strip():
            names[i] = n.strip()
    rat = band.GetDefaultRAT()
    if not names and rat is not None:
        cols = {rat.GetUsageOfCol(c): c for c in range(rat.GetColumnCount())}
        cv = cols.get(gdal.GFU_MinMax, cols.get(gdal.GFU_Min))
        cn = cols.get(gdal.GFU_Name)
        if cv is not None and cn is not None:
            for r in range(rat.GetRowCount()):
                names[rat.GetValueAsInt(r, cv)] = rat.GetValueAsString(r, cn)
    return names, colors


def _names_from_twin(path):
    """
    Names of the raster values read from the polygons file with the same name (the sits output
    has both): each class is compared with the raster at some of its polygons.
    """
    twin = next((p for p in (os.path.splitext(path)[0] + e for e in ('.gpkg', '.shp'))
                 if os.path.exists(p)), None)
    if twin is None:
        return {}
    ds = gdal.OpenEx(twin, gdal.OF_VECTOR)
    lyr = _polygon_layer(ds)
    _, field = vector_fields(twin)
    if field is None:
        return {}
    rds = gdal.Open(path)
    gt, rb = rds.GetGeoTransform(), rds.GetRasterBand(1)
    tr = osr.CoordinateTransformation(_srs(lyr), _srs(rds))
    votes = {}
    for name in _distinct(ds, lyr, field):
        workers.check()
        lyr.SetAttributeFilter(f'{_ident(field)} = {_lit(name)}')
        lyr.ResetReading()
        for _ in range(25):
            f = lyr.GetNextFeature()
            if f is None:
                break
            g = f.GetGeometryRef()
            p = g.PointOnSurface() if g is not None else None
            if p is None or p.IsEmpty():
                continue
            x, y = tr.TransformPoint(p.GetX(), p.GetY())[:2]
            c, r = int((x - gt[0]) / gt[1]), int((y - gt[3]) / gt[5])
            if 0 <= c < rds.RasterXSize and 0 <= r < rds.RasterYSize:
                v = int(rb.ReadAsArray(c, r, 1, 1)[0, 0])
                votes.setdefault(v, {}).setdefault(name, 0)
                votes[v][name] += 1
    lyr.SetAttributeFilter(None)
    out = {v: max(n, key=n.get) for v, n in votes.items()}
    return out if len(set(out.values())) == len(out) else {}


class ClassMap:
    """
    Classified map, in one or more files of the same classes (tiles):
      names   {code: class name}     colors {code: '#hex'}
      pixels  {code: pixels}         area   {code: area in m²}
    """

    def __init__(self):
        self.sources, self.rasters, self.masks = [], [], []
        self.names, self.colors, self.pixels, self.area = {}, {}, {}, {}
        self.field = None

    def names_found(self):
        return all(c in self.names for c in self.pixels)


def open_map(paths, field, tmp_dir, mask=None, progress=None):
    """
    Opens the map: polygons are converted to raster, then the area of each class is measured.
    mask: optional file that limits the validation (polygons: only inside them; raster: only
    where it has a value other than 0, as in the Prodes "contra-máscara").
    """
    gdal.UseExceptions()
    say = progress or (lambda m: None)
    m = ClassMap()
    m.sources = list(paths)
    if len({is_vector(p) for p in paths}) > 1:
        raise RuntimeError('escolha só polígonos ou só GeoTIFF, não os dois juntos')
    if is_vector(paths[0]):
        m.field = field
        all_names = set()
        for p in paths:
            ds = gdal.OpenEx(p, gdal.OF_VECTOR)
            lyr = _polygon_layer(ds)
            if lyr.GetLayerDefn().GetFieldIndex(field) < 0:
                raise RuntimeError(f'{os.path.basename(p)} não tem o campo "{field}"')
            all_names |= set(_distinct(ds, lyr, field))
        if not all_names:
            raise RuntimeError(f'o campo "{field}" está vazio')
        if len(all_names) > 200:
            raise RuntimeError(f'o campo "{field}" tem {len(all_names)} valores diferentes; escolha o campo da classe')
        # codes in alphabetical order, skipping the no data value
        codes = {n: i + 1 if i + 1 < RASTER_NODATA else i + 2 for i, n in enumerate(sorted(all_names))}
        m.names = {c: n for n, c in codes.items()}
        for i, p in enumerate(paths):
            say(f'Convertendo os polígonos em raster de 10 m ({i + 1} de {len(paths)})')
            out = os.path.join(tmp_dir, f'mapa_{i}.tif')
            _rasterize(p, field, codes, out)
            m.rasters.append(out)
    else:
        m.rasters = list(paths)
        for p in paths:
            names, colors = _raster_names(p)
            m.names.update(names)
            m.colors.update(colors)
    for i, p in enumerate(m.rasters):
        m.masks.append(_align_mask(mask, p, os.path.join(tmp_dir, f'mascara_{i}.tif')) if mask else None)
    say('Medindo a área de cada classe')
    for i in range(len(m.rasters)):
        for row, arr, px in _blocks(m, i):
            vals = arr[arr >= 0]
            if vals.size:
                count = np.bincount(vals)
                for v in np.flatnonzero(count):
                    m.pixels[int(v)] = m.pixels.get(int(v), 0) + int(count[v])
                    m.area[int(v)] = m.area.get(int(v), 0.0) + float(count[v]) * px
    if not m.pixels:
        raise RuntimeError('o mapa não tem nenhum pixel com classe')
    if len(m.pixels) > 200:
        raise RuntimeError(f'o raster tem {len(m.pixels)} valores diferentes; não parece um mapa de classes')
    if not m.names_found():
        for p in m.sources:
            if not is_vector(p):
                for c, n in _names_from_twin(p).items():
                    m.names.setdefault(c, n)
    return m


def _align_mask(mask, raster, out):
    """Mask on the same grid of the raster (1 = valid)."""
    ref = gdal.Open(raster)
    dst = gdal.GetDriverByName('GTiff').Create(out, ref.RasterXSize, ref.RasterYSize, 1, gdal.GDT_Byte,
                                               ['COMPRESS=DEFLATE', 'ZLEVEL=1', 'TILED=YES'])
    dst.SetGeoTransform(ref.GetGeoTransform())
    dst.SetProjection(_srs(ref).ExportToWkt())
    if is_vector(mask):
        mem = gdal.GetDriverByName('MEM')      # holds vectors since GDAL 3.11; before, 'Memory' does
        tmp = gdal.VectorTranslate('', mask, options=gdal.VectorTranslateOptions(
            format='MEM' if mem.GetMetadataItem('DCAP_VECTOR') == 'YES' else 'Memory',
            dstSRS=_srs(ref).ExportToWkt(), geometryType='MULTIPOLYGON'))
        gdal.RasterizeLayer(dst, [1], tmp.GetLayer(0), burn_values=[1])
    else:
        gdal.Warp(dst, mask, options=gdal.WarpOptions(
            resampleAlg='near', warpOptions=['INIT_DEST=0']))     # no nodata here: GDAL would turn 0 into 1
        band = dst.GetRasterBand(1)
        for r in range(0, ref.RasterYSize, _CHUNK):
            n = min(_CHUNK, ref.RasterYSize - r)
            a = band.ReadAsArray(0, r, ref.RasterXSize, n)
            band.WriteArray((a != 0).astype(np.uint8), 0, r)
    dst.FlushCache()
    dst = None
    return out


def _blocks(m, i):
    """Yields (first row, int32 array with -1 = no data, pixel area in m²) of raster i."""
    ds = gdal.Open(m.rasters[i])
    band = ds.GetRasterBand(1)
    if gdal.GetDataTypeName(band.DataType).startswith(('Float', 'CFloat', 'CInt')):
        raise RuntimeError(f'{os.path.basename(m.rasters[i])} não é um mapa de classes (valores decimais)')
    nodata, gt, srs = band.GetNoDataValue(), ds.GetGeoTransform(), _srs(ds)
    mds = gdal.Open(m.masks[i]) if m.masks[i] else None
    for row in range(0, ds.RasterYSize, _CHUNK):
        workers.check()
        n = min(_CHUNK, ds.RasterYSize - row)
        arr = band.ReadAsArray(0, row, ds.RasterXSize, n).astype(np.int32)
        if nodata is not None:
            arr[arr == int(nodata)] = -1
        if mds is not None:
            arr[mds.GetRasterBand(1).ReadAsArray(0, row, ds.RasterXSize, n) == 0] = -1
        arr[arr > 65535] = -1
        yield row, arr, _pixel_m2(gt, srs, row, n)


# ═══════════════════════════════════════════════════════════════════════
# Sampling design
# ═══════════════════════════════════════════════════════════════════════
def strata_areas(area, groups):
    """{stratum: area} from {code: area} and {code: stratum or None (left out)}."""
    out = {}
    for c, a in area.items():
        s = groups.get(c)
        if s:
            out[s] = out.get(s, 0.0) + a
    return out


def sampling_design(areas, ua, std_err=0.01, rare=0.1, options=(100, 75, 50)):
    """
    sits_sampling_design(): areas and ua are {class: value}. Returns (rows, sample size):
    rows = [{'class', 'area', 'prop', 'expected_ua', 'std_dev', 'equal', 'alloc_X'..., 'alloc_prop'}].
    """
    total = sum(areas.values())
    prop = {c: a / total for c, a in areas.items()}
    std = {c: float(f'{math.sqrt(ua[c] * (1 - ua[c])):.3g}') for c in areas}
    n = round((sum(prop[c] * std[c] for c in areas) / std_err) ** 2)
    rares = [c for c in areas if prop[c] <= rare]
    common = 1.0 - sum(prop[c] for c in rares)
    rows = []
    for c in areas:
        row = {'class': c, 'area': areas[c], 'prop': prop[c], 'expected_ua': ua[c], 'std_dev': std[c],
               'equal': round(n / len(areas))}
        for x in options:
            row[f'alloc_{x}'] = x if c in rares else round(prop[c] / common * (n - x * len(rares)))
        row['alloc_prop'] = round(prop[c] * n)
        rows.append(row)
    return rows, n


def with_overhead(n, overhead):
    return int(math.ceil(n * overhead))


# ═══════════════════════════════════════════════════════════════════════
# Stratified random selection
# ═══════════════════════════════════════════════════════════════════════
def select_points(m, groups, amounts, seed=None):
    """
    Random pixels of each stratum, without replacement (sits_stratified_sampling). groups is
    {code: stratum}, amounts {stratum: points}. Returns [(lon, lat, stratum, file index)], with
    the centre of each pixel, in the order of `amounts`.
    """
    rng = np.random.default_rng(seed)
    strata = [s for s, n in amounts.items() if n > 0]
    index = {s: i for i, s in enumerate(strata)}
    lut = np.full(max(max(m.pixels) + 2, 2), -1, dtype=np.int32)      # last position: no data (-1)
    size = np.zeros(len(strata), dtype=np.int64)
    for c, px in m.pixels.items():
        if groups.get(c) in index:
            lut[c] = index[groups[c]]
            size[index[groups[c]]] += px
    # positions (1st, 2nd... pixel of the stratum, in reading order) drawn for each stratum
    ranks = [np.sort(rng.choice(size[i], min(amounts[s], int(size[i])), replace=False))
             for i, s in enumerate(strata)]
    seen = np.zeros(len(strata), dtype=np.int64)
    found = [[] for _ in strata]
    for i, path in enumerate(m.rasters):
        ds = gdal.Open(path)
        gt = ds.GetGeoTransform()
        tr = osr.CoordinateTransformation(_srs(ds), _wgs84())
        for row, arr, _px in _blocks(m, i):
            st = lut[arr].ravel()
            count = np.bincount(st[st >= 0], minlength=len(strata))
            for k in np.flatnonzero(count):
                a, b = np.searchsorted(ranks[k], (seen[k], seen[k] + count[k]))
                if b > a:
                    pos = np.flatnonzero(st == k)[ranks[k][a:b] - seen[k]]
                    rows, cols = np.divmod(pos, arr.shape[1])
                    for r, c in zip(rows, cols):
                        x = gt[0] + (c + 0.5) * gt[1]
                        y = gt[3] + (row + r + 0.5) * gt[5]
                        lon, lat = tr.TransformPoint(float(x), float(y))[:2]
                        found[k].append((lon, lat, strata[k], i))
            seen += count
    return [p for group in found for p in group]


# ═══════════════════════════════════════════════════════════════════════
# Files
# ═══════════════════════════════════════════════════════════════════════
def write_points(path, points, meta, tiles=None, labels=None, fids=None):
    """Validation points (GeoPackage, EPSG:4326). Without `labels` the label of the analyst is
    still empty; labels and fids (copy of a table of the database) follow the order of points."""
    gdal.UseExceptions()
    drv = ogr.GetDriverByName('GPKG')
    if os.path.exists(path):
        drv.DeleteDataSource(path)
    ds = drv.CreateDataSource(path)
    name = os.path.splitext(os.path.basename(path))[0]
    lyr = ds.CreateLayer(name, _wgs84(), ogr.wkbPoint)
    for f, w in ((F_ORIGINAL, 80), (F_VALIDATION, 80), (F_TILE, 12), (F_ANALYST, 80), (F_DATE, 25)):
        fd = ogr.FieldDefn(f, ogr.OFTString)
        fd.SetWidth(w)
        lyr.CreateField(fd)
    ds.StartTransaction()
    for k, (lon, lat, label, i) in enumerate(points):
        f = ogr.Feature(lyr.GetLayerDefn())
        if fids:
            f.SetFID(int(fids[k]))
        if labels and labels[k]:
            f[F_VALIDATION] = labels[k]
        f[F_ORIGINAL] = label
        if tiles and tiles[i]:
            f[F_TILE] = tiles[i]
        g = ogr.Geometry(ogr.wkbPoint)
        g.AddPoint_2D(lon, lat)
        f.SetGeometry(g)
        lyr.CreateFeature(f)
    ds.CommitTransaction()
    lyr.SetMetadataItem(META_KEY, json.dumps(meta, ensure_ascii=False))
    lyr = None
    ds = None


def read_meta(path, layer=None):
    """Data of the validation (type, classes, areas...) stored in the metadata of the layer."""
    try:
        ds = gdal.OpenEx(path, gdal.OF_VECTOR)
        lyr = ds.GetLayerByName(layer) if layer else ds.GetLayer(0)
        return json.loads(lyr.GetMetadataItem(META_KEY) or '{}')
    except Exception:
        return {}


def write_meta(path, meta, layer=None):
    ds = gdal.OpenEx(path, gdal.OF_VECTOR | gdal.OF_UPDATE)
    lyr = ds.GetLayerByName(layer) if layer else ds.GetLayer(0)
    lyr.SetMetadataItem(META_KEY, json.dumps(meta, ensure_ascii=False))
    lyr = None
    ds = None


def write_polygons(path, points, sources, prodes=None):
    """
    Polygons of the map that contain the points, with the class of the point and, if a Prodes
    file is given, the percentage of each polygon covered by it (field "prodes").
    """
    gdal.UseExceptions()
    drv = ogr.GetDriverByName('GPKG')
    if os.path.exists(path):
        drv.DeleteDataSource(path)
    out = drv.CreateDataSource(path)
    dst = None
    pds = gdal.OpenEx(prodes, gdal.OF_VECTOR) if prodes else None
    n = 0
    for i, src in enumerate(sources):
        ds = gdal.OpenEx(src, gdal.OF_VECTOR)
        lyr = _polygon_layer(ds)
        srs = _srs(lyr)
        tr = osr.CoordinateTransformation(_wgs84(), srs)
        defn = lyr.GetLayerDefn()
        fields = [defn.GetFieldDefn(k) for k in range(defn.GetFieldCount())]
        if dst is None:
            dst = out.CreateLayer(os.path.splitext(os.path.basename(path))[0], srs, ogr.wkbMultiPolygon)
            for fd in fields:
                dst.CreateField(fd)
            dst.CreateField(ogr.FieldDefn(F_ORIGINAL, ogr.OFTString))
            if pds is not None:
                dst.CreateField(ogr.FieldDefn('prodes', ogr.OFTReal))
            out.StartTransaction()
        pl = to_map = to_prodes = None
        if pds is not None:
            pl = _polygon_layer(pds)
            to_map = osr.CoordinateTransformation(_srs(pl), srs)
            to_prodes = osr.CoordinateTransformation(srs, _srs(pl))
        for lon, lat, label, k in points:
            if k != i:
                continue
            workers.check()
            x, y = tr.TransformPoint(lon, lat)[:2]
            pt = ogr.Geometry(ogr.wkbPoint)
            pt.AddPoint_2D(x, y)
            lyr.SetSpatialFilter(pt)
            for f in lyr:
                g = f.GetGeometryRef()
                if g is None or not g.Intersects(pt):
                    continue
                g = g.Clone()
                o = ogr.Feature(dst.GetLayerDefn())
                for fd in fields:
                    o[fd.GetName()] = f[fd.GetName()]
                o[F_ORIGINAL] = label
                if pl is not None:
                    o['prodes'] = _cover(g, pl, to_map, to_prodes)
                o.SetGeometry(ogr.ForceToMultiPolygon(g))
                dst.CreateFeature(o)
                n += 1
        lyr.SetSpatialFilter(None)
    out.CommitTransaction()
    dst = None
    out = None
    return n


def _cover(g, pl, to_map, to_prodes):
    """% of the polygon g inside the Prodes polygons."""
    box = g.Clone()
    box.Transform(to_prodes)
    pl.SetSpatialFilter(box)
    total = g.GetArea()
    inside = 0.0
    for f in pl:
        pg = f.GetGeometryRef()
        if pg is None:
            continue
        pg = pg.Clone()
        pg.Transform(to_map)
        if not pg.IsValid():
            pg = pg.MakeValid()
        inter = g.Intersection(pg) if pg is not None else None
        if inter is not None:      # touching polygons share only a line or a point
            parts = [inter] if inter.GetGeometryCount() == 0 or inter.GetDimension() == 2 and \
                ogr.GT_Flatten(inter.GetGeometryType()) != ogr.wkbGeometryCollection else \
                [inter.GetGeometryRef(k) for k in range(inter.GetGeometryCount())]
            inside += sum(q.GetArea() for q in parts if q.GetDimension() == 2)
    pl.SetSpatialFilter(None)
    return round(100.0 * inside / total, 2) if total else 0.0


def write_tables(path, sheets):
    """
    Saves [(sheet, header, rows)] in one .xlsx (OGR driver). Without the driver, one .csv per
    sheet. Returns the files written.
    """
    if gdal.GetDriverByName('XLSX') is not None:
        if os.path.exists(path):
            os.remove(path)
        ds = ogr.GetDriverByName('XLSX').CreateDataSource(path)
        for name, header, rows in sheets:
            lyr = ds.CreateLayer(name[:31])
            for j, h in enumerate(header):
                col = [r[j] for r in rows if r[j] is not None]
                num = bool(col) and all(isinstance(v, (int, float)) for v in col)
                inteiro = num and all(isinstance(v, int) for v in col)
                lyr.CreateField(ogr.FieldDefn(str(h), ogr.OFTInteger64 if inteiro else
                                              ogr.OFTReal if num else ogr.OFTString))
            for r in rows:
                f = ogr.Feature(lyr.GetLayerDefn())
                for j, v in enumerate(r):
                    if v is not None:
                        f.SetField(j, v)
                lyr.CreateFeature(f)
            lyr = None
        ds = None
        return [path]
    out = []
    for name, header, rows in sheets:
        p = f'{os.path.splitext(path)[0]}_{name}.csv'
        with open(p, 'w', newline='', encoding='utf-8-sig') as fh:
            w = csv.writer(fh, delimiter=';')
            w.writerow(header)
            w.writerows(rows)
        out.append(p)
    return out


def design_table(rows, alloc, overhead, generated):
    """Summary of the design with the same columns of the script (sampling-design_*.xlsx)."""
    header = ['class', 'area_ha', 'prop', 'expected_ua', 'std_dev', alloc, f'overhead_{overhead:g}',
              'total_generated']
    return header, [[r['class'], r['area'] / 1e4, r['prop'], r['expected_ua'], r['std_dev'], int(r[alloc]),
                     with_overhead(r[alloc], overhead) - int(r[alloc]), int(generated.get(r['class'], 0))]
                    for r in rows]


# ═══════════════════════════════════════════════════════════════════════
# Accuracy
# ═══════════════════════════════════════════════════════════════════════
def accuracy(pairs, areas):
    """
    Area-weighted accuracy of Olofsson et al. (2013), as in sits_accuracy(): pairs is
    [(map class, reference class)] and areas {map class: area in m²}. Values that cannot be
    calculated (class without points) are None.
    """
    classes = list(areas)
    spell = {class_key(c): c for c in classes}

    def name(c):                           # same class with another spelling
        return c if c in areas else spell.setdefault(class_key(c), c)
    pairs = [(name(a), name(b)) for a, b in pairs]
    for p in pairs:
        for c in p:
            if c not in classes:
                classes.append(c)          # only in the reference: area 0 in the map
    k = {c: i for i, c in enumerate(classes)}
    mat = np.zeros((len(classes), len(classes)), dtype=np.int64)
    for a, b in pairs:
        mat[k[a], k[b]] += 1
    area = np.array([float(areas.get(c, 0.0)) for c in classes])
    weight = area / area.sum()
    n = mat.sum(axis=1).astype(float)
    with np.errstate(divide='ignore', invalid='ignore'):
        prop = weight[:, None] * mat / n[:, None]
        prop[np.isnan(prop)] = 0.0
        adjusted = prop.sum(axis=0) * area.sum()
        # classes without points do not take part in the variance
        var = (weight[:, None] * prop - prop ** 2) / (n[:, None] - 1)
        var[n == 0] = 0.0
        se = np.sqrt(var.sum(axis=0))
        ua = np.diag(prop) / prop.sum(axis=1)
        pa = np.diag(prop) / prop.sum(axis=0)
        f1 = 2 * ua * pa / (ua + pa)

    def clean(v):
        return [float(x) if np.isfinite(x) else None for x in v]
    return {'classes': classes, 'matrix': mat.tolist(), 'n': int(mat.sum()),
            'area': area.tolist(), 'adjusted_area': clean(adjusted),
            'stderr_prop': clean(se), 'stderr_area': clean(se * area.sum()),
            'ci_area': clean(1.96 * se * area.sum()),
            'user': clean(ua), 'producer': clean(pa), 'f1': clean(f1),
            'overall': float(np.trace(prop)),
            'sem_pontos': [c for c in classes if n[k[c]] == 0 and area[k[c]] > 0]}


def accuracy_tables(acc):
    """Sheets of the accuracy report."""
    cs = acc['classes']
    m = acc['matrix']
    return [
        ('matriz_confusao', ['mapa \\ referencia'] + cs + ['total'],
         [[c] + [int(v) for v in m[i]] + [int(sum(m[i]))] for i, c in enumerate(cs)] +
         [['total'] + [int(sum(r[j] for r in m)) for j in range(len(cs))] + [acc['n']]]),
        ('acuracia', ['classe', 'acuracia_usuario', 'acuracia_produtor', 'f1_score'],
         [[c, acc['user'][i], acc['producer'][i], acc['f1'][i]] for i, c in enumerate(cs)] +
         [['Acurácia global', acc['overall'], None, None]] +
         [[f'Fora da conta: {c.replace("_", " ")} (pontos)', k, None, None] for c, k in acc.get('fora', {}).items()]),
        ('areas_ha', ['classe', 'area_mapeada_ha', 'area_ajustada_ha', 'erro_padrao_ha', 'ic95_ha'],
         [[c] + [None if v is None else v / 1e4 for v in (acc['area'][i], acc['adjusted_area'][i],
                                                         acc['stderr_area'][i], acc['ci_area'][i])]
          for i, c in enumerate(cs)]),
    ]


# ===========================================================================
# rds
# ===========================================================================
#
# Class names of a classification model saved by R (saveRDS), read without R.
#
# The R serialization format (XDR, versions 2 and 3, compressed with gzip, bzip2 or xz) is read
# into plain Python objects. A sits model is a function whose environment keeps the vector
# "labels" (and the training "samples"); a sits samples table has the column "label".

import bz2
import gzip
import lzma
import struct

import numpy as np

# types of the R serialization (src/main/serialize.c)
_NIL, _SYM, _LIST, _CLO, _ENV, _PROM, _LANG, _SPECIAL, _BUILTIN, _CHAR = 0, 1, 2, 3, 4, 5, 6, 7, 8, 9
_LGL, _INT, _REAL, _CPLX, _STR, _DOT, _VEC, _EXPR, _BCODE, _EXTPTR, _WEAKREF, _RAW, _S4 = (
    10, 13, 14, 15, 16, 17, 19, 20, 21, 22, 23, 24, 25)
_REF, _NILVALUE, _GLOBALENV, _UNBOUND, _MISSING, _BASENS = 255, 254, 253, 252, 251, 250
_NAMESPACE, _PACKAGE, _PERSIST, _CLASSREF, _GENERICREF, _BCREPDEF, _BCREPREF = 249, 248, 247, 246, 245, 244, 243
_EMPTYENV, _BASEENV, _ATTRLANG, _ATTRLIST, _ALTREP = 242, 241, 240, 239, 238
_PAIRS = (_LIST, _LANG, _CLO, _PROM, _DOT, _ATTRLANG, _ATTRLIST)


class Sym(str):
    """R symbol."""


class Pairs:
    """Pairlist (also calls and functions): items [(tag, value)], env of a function."""
    __slots__ = ('kind', 'items', 'attr', 'env')

    def __init__(self, kind):
        self.kind, self.items, self.attr, self.env = kind, [], None, None


class Env:
    __slots__ = ('frame', 'hashtab', 'enclos', 'attr')

    def __init__(self):
        self.frame = self.hashtab = self.enclos = self.attr = None

    def bindings(self):
        """{name: value} of the variables of the environment."""
        out = {}
        tables = [self.frame] + (list(self.hashtab.values) if isinstance(self.hashtab, Vec) else [])
        for t in tables:
            if isinstance(t, Pairs):
                for tag, val in t.items:
                    if tag is not None:
                        out[str(tag)] = val
        return out


class Vec:
    """Vector or list; attr = {name: value}."""
    __slots__ = ('kind', 'values', 'attr')

    def __init__(self, kind, values):
        self.kind, self.values, self.attr = kind, values, None


class _Reader:
    def __init__(self, data):
        self.b, self.i, self.refs = data, 0, []

    def int(self):
        v = struct.unpack_from('>i', self.b, self.i)[0]
        self.i += 4
        return v

    def bytes(self, n):
        v = self.b[self.i:self.i + n]
        self.i += n
        return v

    def length(self):
        n = self.int()
        if n == -1:                      # long vector
            hi, lo = self.int(), self.int()
            n = (hi << 32) + lo
        return n

    def strings(self):
        self.int()
        return [self.item() for _ in range(self.int())]

    def attrs(self):
        a = self.item()
        if isinstance(a, Pairs):
            return {str(t): v for t, v in a.items if t is not None}
        return None

    def item(self):
        flags = self.int()
        t = flags & 0xFF
        has_attr, has_tag = bool(flags & (1 << 9)), bool(flags & (1 << 10))
        if t == _REF:
            i = flags >> 8
            return self.refs[(i or self.int()) - 1]
        if t in (_NILVALUE, _EMPTYENV, _BASEENV, _GLOBALENV, _UNBOUND, _MISSING, _BASENS):
            return None
        if t == _PERSIST:
            v = self.strings()
            self.refs.append(v)
            return v
        if t == _SYM:
            v = Sym(self.item() or '')
            self.refs.append(v)
            return v
        if t in (_PACKAGE, _NAMESPACE):
            v = self.strings()
            self.refs.append(v)
            return v
        if t == _ENV:
            self.int()                   # locked
            e = Env()
            self.refs.append(e)
            e.enclos, e.frame, e.hashtab = self.item(), self.item(), self.item()
            a = self.item()
            e.attr = {str(k): v for k, v in a.items if k is not None} if isinstance(a, Pairs) else None
            return e
        if t in _PAIRS:
            return self._pairs(flags)
        if t in (_EXTPTR, _WEAKREF):
            v = Vec(t, None)
            self.refs.append(v)
            if t == _EXTPTR:
                self.item(), self.item()
        elif t in (_SPECIAL, _BUILTIN):
            v = Vec(t, self.bytes(self.int()).decode('latin-1'))
        elif t == _CHAR:
            n = self.int()
            return None if n == -1 else self.bytes(n).decode('utf-8', 'replace')
        elif t in (_LGL, _INT):
            n = self.length()
            v = Vec(t, np.frombuffer(self.bytes(4 * n), '>i4'))
        elif t == _REAL:
            n = self.length()
            v = Vec(t, np.frombuffer(self.bytes(8 * n), '>f8'))
        elif t == _CPLX:
            n = self.length()
            v = Vec(t, np.frombuffer(self.bytes(16 * n), '>f8'))
        elif t == _RAW:
            v = Vec(t, self.bytes(self.length()))
        elif t in (_STR, _VEC, _EXPR):
            v = Vec(t, [self.item() for _ in range(self.length())])
        elif t == _BCODE:
            reps = [None] * self.int()
            v = Vec(t, self._bc(reps))
        elif t == _S4:
            v = Vec(t, None)
        elif t == _ALTREP:
            self.item()                  # class of the compact representation
            state = self.item()
            self.item()                  # its attributes
            return state
        else:
            raise ValueError(f'tipo de objeto do R não suportado ({t})')
        if has_attr:
            v.attr = self.attrs()
        return v

    def _pairs(self, flags):
        """Pairlist read in a loop (they may be long: no recursion on the tail)."""
        head = None
        while True:
            t = flags & 0xFF
            p = Pairs(t)
            if head is None:
                head = p
            if flags & (1 << 9):
                p.attr = self.attrs()
            tag = self.item() if flags & (1 << 10) else None
            val = self.item()
            if t == _CLO:                # closure: environment, arguments, body
                head.env = tag if isinstance(tag, Env) else None
                self.item()
                return head
            head.items.append((tag, val))
            flags = self.int()
            if flags & 0xFF not in (_LIST, _ATTRLIST) or head.kind not in (_LIST, _ATTRLIST, _LANG, _ATTRLANG, _DOT):
                self.i -= 4
                tail = self.item()
                if isinstance(tail, Pairs):
                    head.items.extend(tail.items)
                return head

    # ---------------------------------------------------------------- byte code
    def _bc(self, reps):
        self.item()                      # instructions
        for _ in range(self.int()):
            t = self.int()
            if t == _BCODE:
                self._bc(reps)
            elif t in (_LANG, _LIST, _BCREPDEF, _BCREPREF, _ATTRLANG, _ATTRLIST):
                self._bclang(t, reps)
            else:
                self.item()

    def _bclang(self, t, reps):
        if t == _BCREPREF:
            return reps[self.int()]
        if t in (_BCREPDEF, _LANG, _LIST, _ATTRLANG, _ATTRLIST):
            pos = -1
            if t == _BCREPDEF:
                pos, t = self.int(), self.int()
            p = Pairs(t)
            if pos >= 0:
                reps[pos] = p
            if t in (_ATTRLANG, _ATTRLIST):
                self.item()
            self.item()                  # tag
            p.items.append((None, self._bclang(self.int(), reps)))
            self._bclang(self.int(), reps)
            return p
        return self.item()


def read(path):
    """Object saved by saveRDS (XDR binary format)."""
    with open(path, 'rb') as f:
        head = f.read(6)
    opener = (gzip.open if head[:2] == b'\x1f\x8b' else bz2.open if head[:3] == b'BZh'
              else lzma.open if head[:6] == b'\xfd7zXZ\x00' else open)
    with opener(path, 'rb') as f:
        data = f.read()
    if data[:2] != b'X\n':
        raise ValueError('formato não suportado: salve o modelo com saveRDS (formato binário)')
    r = _Reader(data)
    r.i = 2
    version = r.int()
    r.int(), r.int()
    if version == 3:
        r.bytes(r.int())                 # native encoding
    elif version != 2:
        raise ValueError(f'versão {version} do formato do R não suportada')
    return r.item()


def _texts(v):
    return [x for x in (v.values if isinstance(v, Vec) and v.kind == _STR else []) if x]


def _column(table, name):
    """Column of a data frame / tibble."""
    if not isinstance(table, Vec) or table.kind != _VEC or not table.attr:
        return None
    names = _texts(table.attr.get('names'))
    return table.values[names.index(name)] if name in names else None


def labels(path):
    """
    Class names of a sits model (or of a sits samples table) saved as .rds, in the order of
    the model. Raises ValueError when the file has none.
    """
    obj = read(path)
    if isinstance(obj, Pairs) and obj.env is not None:
        b = obj.env.bindings()
        out = _texts(b.get('labels'))
        if out:
            return list(dict.fromkeys(out))
        obj = b.get('samples')
    col = _column(obj, 'label')
    out = _texts(col)
    if out:
        return sorted(set(out))
    raise ValueError('o arquivo não tem os nomes das classes (nem um modelo do sits, nem amostras com "label")')
