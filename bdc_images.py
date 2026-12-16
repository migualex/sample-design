# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
#
# BDC Sentinel-2 images (S2-16D-2 cube, R11 G08 B04 composite) for the tile
# of the Pantanal Secondary Vegetation task.
#
# Nothing is written to disk: each year is a VRT in GDAL memory (/vsimem/)
# pointing to the BDC COGs over HTTP (/vsicurl/), so QGIS reads only the
# visible blocks. VRTs and layers are removed when the package is
# submitted, on logout and when the plugin is unloaded.

import json
import math
import time
import urllib.error
import urllib.request
from datetime import date, timedelta

import numpy as np
from osgeo import gdal, ogr, osr

from xml.sax.saxutils import escape

from qgis.core import QgsContrastEnhancement, QgsProject, QgsRasterLayer, QgsLayerTreeGroup

from . import workers
from .bdc_auth import configure_gdal as _configure_gdal, explain, request as bdc_request, vsicurl

STAC_URL = 'https://data.inpe.br/bdc/stac/v1/search'
DATA_URL = 'https://data.inpe.br/bdc/data/s2-16d/v2'
COLLECTION = 'S2-16D-2'
BANDS = ('B11', 'B08', 'B04')           # R, G, B
IMAGE_YEARS = (2026, 2025, 2024)
REF_MONTH, REF_DAY = 7, 28  # always the July 28 image of each year

GROUP_PREFIX = 'Imagens BDC'
VSIMEM_DIR = '/vsimem/sampledesign_bdc'
LAYER_PROP = 'sampledesign/bdc_image'  # marks the layers/groups created here
DATE_PROP = 'sampledesign/data_imagem'   # composite date (YYYY-MM-DD) of each image layer

_TIMEOUT = 30

# Fixed contrast of the mapping image (S2-16D_V2_..._B11B08B04_contraste.tif): raw reflectance
# mapped to 0 and 255 per band, measured by fitting that image against the raw BDC bands.
# The VRT is written as 8-bit RGB with this stretch, so QGIS shows it as is (no auto-stretch)
# and every year and tile look alike.
STRETCH = {'B11': (1198, 4630), 'B08': (-1477, 5830), 'B04': (121, 1738)}


def _unlink(path):
    """
    Deletes a /vsimem file, ignoring a missing one. QGIS enables
    gdal.UseExceptions(), and then gdal.Unlink() on a missing file raises.
    """
    try:
        gdal.Unlink(path)
    except Exception:
        pass


DEFAULT_REF = (REF_MONTH, REF_DAY)


def _ddmm(ref):
    return f'{ref[1]:02d}/{ref[0]:02d}'


def vrt_name(tile, year, ref=DEFAULT_REF):
    """
    Same name as option 1 of the BDC Downloader for the reference day:
    S2-16D_V2_<tile>_<YYYYMMDD>.vrt (e.g. ..._20240728.vrt, whose cube starts on July 27).
    """
    return f'S2-16D_V2_{tile}_{year}{ref[0]:02d}{ref[1]:02d}.vrt'


def composite_date(year, ref=DEFAULT_REF):
    """
    Start date of the 16-day cube containing the reference day. Cubes start on
    January 1 and step 16 days (in 2024 the cube with July 28 starts on July 27).
    """
    doy = date(year, ref[0], ref[1]).timetuple().tm_yday
    return date(year, 1, 1) + timedelta(days=((doy - 1) // 16) * 16)


def _stac_item(tile, year, ref=DEFAULT_REF):
    """STAC item whose period contains the reference day of the year (or None)."""
    body = json.dumps({
        'collections': [COLLECTION],
        'datetime': f'{year}-{ref[0]:02d}-{ref[1]:02d}T12:00:00Z',
        'query': {'bdc:tile': {'eq': tile}},
        'limit': 5,
    }).encode('utf-8')
    req = bdc_request(STAC_URL, data=body, method='POST', headers={
        'Content-Type': 'application/json', 'Accept': 'application/geo+json'})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        feats = json.loads(resp.read().decode('utf-8')).get('features') or []
    for f in feats:
        assets = f.get('assets') or {}
        if all(b in assets for b in BANDS):
            d = str((f.get('properties') or {}).get('datetime') or '')[:10]
            return d, [assets[b]['href'] for b in BANDS]
    return None


def _fallback_hrefs(tile, year, ref=DEFAULT_REF):
    """URLs built from the BDC naming pattern, used if STAC fails."""
    d = composite_date(year, ref)
    ds = d.strftime('%Y%m%d')
    base = f'{DATA_URL}/{tile[:3]}/{tile[3:]}/{d:%Y}/{d:%m}/{d:%d}/S2-16D_V2_{tile}_{ds}'
    return d.isoformat(), [f'{base}_{b}.tif' for b in BANDS]


def find_image(tile, year, ref=DEFAULT_REF):
    """(iso_date, [href_R, href_G, href_B], source) of the image of the reference day."""
    try:
        hit = _stac_item(tile, year, ref)
        if hit:
            return hit[0], hit[1], 'STAC'
    except Exception:
        pass
    d, hrefs = _fallback_hrefs(tile, year, ref)
    return d, hrefs, 'padrão de URL'


def build_vrt(tile, year, ref=DEFAULT_REF):
    """
    Builds the RGB VRT in memory (/vsimem). Returns (path, iso_date, error).
    """
    _configure_gdal()
    d, hrefs, origem = find_image(tile, year, ref)
    path = f'{VSIMEM_DIR}/{vrt_name(tile, year, ref)}'
    _unlink(path)
    err = write_rgb_vrt(path, hrefs)
    if err:
        return None, d, f'{err} (fonte: {origem})'
    return path, d, None


# ═══════════════════════════════════════════════════════════════════════
# Spectral signature of the composite shown on the map
# ═══════════════════════════════════════════════════════════════════════
REFLECTANCE_SCALE = 0.0001   # S2-16D bands are Int16 reflectance x 10000, nodata 0


def band_href(tile, iso_date, band):
    """URL of one band of the composite (BDC naming pattern)."""
    d = iso_date.replace('-', '')
    return (f'{DATA_URL}/{tile[:3]}/{tile[3:]}/{d[:4]}/{d[4:6]}/{d[6:8]}/'
            f'S2-16D_V2_{tile}_{d}_{band}.tif')


MAX_WINDOW_PIXELS = 1000000   # larger samples are read at a reduced resolution (memory)


def raster_medians(path, band_index, wkts, scale=None, offset=None, srs_wkt=None):
    """
    Value of one band of any GDAL raster for each sample (WKT in WGS84/SIRGAS degrees):
      point            -> the pixel that contains it;
      square, polygon  -> median of the pixels whose centre is inside the sample (if none, the
                          pixel of the centroid, for samples smaller than a pixel).
    Only the blocks of the samples are read (COGs over HTTP download just those).
    scale/offset: from the band metadata when not given. srs_wkt: CRS when the file has none.
    Returns [(value | None, number of pixels)]; None = outside the image or no data.
    """
    _configure_gdal()
    ds = gdal.Open(path)
    if ds is None:
        raise RuntimeError('não foi possível abrir a imagem')
    rb = ds.GetRasterBand(band_index)
    nodata = rb.GetNoDataValue()
    scale = scale if scale is not None else (rb.GetScale() or 1.0)
    offset = offset if offset is not None else (rb.GetOffset() or 0.0)
    gt = ds.GetGeoTransform()
    dst = osr.SpatialReference(wkt=ds.GetProjection() or srs_wkt or '')
    src = osr.SpatialReference()
    src.ImportFromEPSG(4326)
    for sr in (src, dst):
        sr.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    ct = osr.CoordinateTransformation(src, dst)
    nx, ny = ds.RasterXSize, ds.RasterYSize

    def valid(arr):
        ok = arr == arr                                  # not NaN
        if nodata is not None:
            ok &= arr != nodata
        return ok

    out = []
    for wkt in wkts:
        workers.check()
        g = ogr.CreateGeometryFromWkt(wkt)
        g.Transform(ct)
        if g.GetGeometryType() in (ogr.wkbPoint, ogr.wkbPoint25D) or g.GetArea() == 0:
            c = g.Centroid()
            px, py = int((c.GetX() - gt[0]) / gt[1]), int((c.GetY() - gt[3]) / gt[5])
            if not (0 <= px < nx and 0 <= py < ny):
                out.append((None, 0))
                continue
            arr = rb.ReadAsArray(px, py, 1, 1)
            ok = valid(arr)
            out.append((float(arr[0, 0]) * scale + offset, 1) if ok[0, 0] else (None, 0))
            continue
        x0, x1, y0, y1 = g.GetEnvelope()
        cols = sorted((int((x0 - gt[0]) / gt[1]), int((x1 - gt[0]) / gt[1])))
        rows = sorted((int((y0 - gt[3]) / gt[5]), int((y1 - gt[3]) / gt[5])))
        c0, c1 = max(0, cols[0]), min(nx - 1, cols[1])
        r0, r1 = max(0, rows[0]), min(ny - 1, rows[1])
        if c1 < c0 or r1 < r0:
            out.append((None, 0))
            continue
        w, h = c1 - c0 + 1, r1 - r0 + 1
        red = max(1, math.ceil(math.sqrt(w * h / MAX_WINDOW_PIXELS)))
        bw, bh = max(1, w // red), max(1, h // red)        # 1 = full resolution
        arr = rb.ReadAsArray(c0, r0, w, h, buf_xsize=bw, buf_ysize=bh)
        # pixels whose centre falls inside the sample (GDAL rasterize default rule)
        mem = gdal.GetDriverByName('MEM').Create('', bw, bh, 1, gdal.GDT_Byte)
        mem.SetGeoTransform((gt[0] + c0 * gt[1], gt[1] * w / bw, 0, gt[3] + r0 * gt[5], 0, gt[5] * h / bh))
        mem.SetProjection(dst.ExportToWkt())
        vdrv = ogr.GetDriverByName('MEM') or ogr.GetDriverByName('Memory')
        lds = vdrv.CreateDataSource('m')
        lyr = lds.CreateLayer('s', dst, ogr.wkbUnknown)
        f = ogr.Feature(lyr.GetLayerDefn())
        f.SetGeometry(g)
        lyr.CreateFeature(f)
        gdal.RasterizeLayer(mem, [1], lyr, burn_values=[1])
        mask = mem.GetRasterBand(1).ReadAsArray() == 1
        if not mask.any():
            c = g.Centroid()
            mask[min(bh - 1, max(0, int(((c.GetY() - gt[3]) / gt[5] - r0) * bh / h))),
                 min(bw - 1, max(0, int(((c.GetX() - gt[0]) / gt[1] - c0) * bw / w)))] = True
        vals = arr[mask & valid(arr)]
        n = int(round(vals.size * (w / bw) * (h / bh)))
        out.append((float(np.median(vals)) * scale + offset, n) if vals.size else (None, 0))
        f = lyr = lds = mem = None
    ds = None
    return out


def read_band_values(tile, iso_date, band, wkts):
    """Reflectance of one band of the BDC composite for each sample (see raster_medians)."""
    return raster_medians(vsicurl(band_href(tile, iso_date, band)), 1, wkts,
                          scale=REFLECTANCE_SCALE, offset=0.0)


def cube_items(lon, lat, start, end):
    """
    Composites of the S2-16D cube over a point in a period, from the STAC:
    [(iso_date, tile, bbox(lon/lat), {asset: href})], one per date, all of the same tile.
    """
    body = json.dumps({
        'collections': [COLLECTION],
        'intersects': {'type': 'Point', 'coordinates': [lon, lat]},
        'datetime': f'{start:%Y-%m-%d}T00:00:00Z/{end:%Y-%m-%d}T23:59:59Z',
        'limit': 500,
    }).encode('utf-8')
    for attempt in (0, 1):             # the catalogue sometimes answers 500 to one request
        req = bdc_request(STAC_URL, data=body, method='POST', headers={
            'Content-Type': 'application/json', 'Accept': 'application/geo+json'})
        try:
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                feats = json.loads(resp.read().decode('utf-8')).get('features') or []
            break
        except urllib.error.HTTPError as e:
            if attempt or e.code < 500:
                raise
            time.sleep(1.5)
    out, tile = {}, None
    for f in feats:
        props = f.get('properties') or {}
        t = str(props.get('bdc:tiles') or props.get('bdc:tile') or '').strip("[]' ")
        d = str(props.get('start_datetime') or props.get('datetime') or '')[:10]
        if not d:
            continue
        tile = tile or t
        if t != tile or d in out:
            continue
        out[d] = (d, t, f.get('bbox'), {k: v.get('href') for k, v in (f.get('assets') or {}).items()})
    return [out[d] for d in sorted(out)]


# ═══════════════════════════════════════════════════════════════════════
# Least-cloud composites of a month (Prodes protocol)
# ═══════════════════════════════════════════════════════════════════════
def month_composites(tile, year, month=7):
    """
    16-day composites of the tile that START in the month: [{date, slot, cloud, hrefs}],
    slot = position of the composite in the year (same slot = nearly the same dates every year).
    """
    last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
    body = json.dumps({
        'collections': [COLLECTION],
        'datetime': f'{year}-{month:02d}-01T00:00:00Z/{year}-{month:02d}-{last:02d}T23:59:59Z',
        'query': {'bdc:tile': {'eq': tile}},
        'limit': 20,
    }).encode('utf-8')
    req = bdc_request(STAC_URL, data=body, method='POST', headers={
        'Content-Type': 'application/json', 'Accept': 'application/geo+json'})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        feats = json.loads(resp.read().decode('utf-8')).get('features') or []
    out = []
    for f in feats:
        props = f.get('properties') or {}
        assets = f.get('assets') or {}
        start = str(props.get('start_datetime') or props.get('datetime') or '')[:10]
        if not start or int(start[5:7]) != month or not all(b in assets for b in BANDS):
            continue
        d = date(int(start[:4]), int(start[5:7]), int(start[8:10]))
        out.append({'date': start, 'slot': (d - date(d.year, 1, 1)).days // 16,
                    'cloud': float(props.get('eo:cloud_cover') if props.get('eo:cloud_cover') is not None else 100),
                    'hrefs': [assets[b]['href'] for b in BANDS]})
    return sorted(out, key=lambda c: c['date'])


def best_aligned_composites(tile, years, month=7):
    """
    One composite per year, all in the same 16-day slot of the month (dates stay
    close across years), choosing the slot with the lowest total cloud cover. If no
    slot exists in every year, each year takes its own least-cloud composite.
    Returns {year: composite | None}.
    """
    by_year = {}
    got, _ = workers.run_wait({y: (month_composites, tile, y, month) for y in years})
    for y in years:
        by_year[y] = got.get(y, [])
    slots = None
    for comps in by_year.values():
        s = {c['slot'] for c in comps}
        slots = s if slots is None else slots & s
    if slots:
        def total(slot):
            return sum(next(c['cloud'] for c in by_year[y] if c['slot'] == slot) for y in years)
        best = min(sorted(slots), key=total)
        return {y: next(c for c in by_year[y] if c['slot'] == best) for y in years}
    return {y: (min(by_year[y], key=lambda c: c['cloud']) if by_year[y] else None) for y in years}


def write_rgb_vrt(path, hrefs, rgb=None):
    """
    8-bit RGB VRT reading the BDC COGs directly (hrefs in BANDS order), with the fixed
    mapping contrast (STRETCH) applied by each source (ScaleOffset/ScaleRatio; GDAL clips
    to 0-255). rgb = band names for R, G, B (default BANDS: R=B11, G=B08, B=B04).
    Nothing is written to disk. Returns an error message or None.
    """
    by_band = dict(zip(BANDS, hrefs))
    rgb = tuple(rgb or BANDS)
    try:
        src = gdal.Open(vsicurl(by_band[rgb[0]]))
    except Exception as e:
        return explain(e)
    if src is None:
        return f'imagem não encontrada no BDC: {gdal.GetLastErrorMsg()}'
    xs, ys = src.RasterXSize, src.RasterYSize
    gt = ', '.join(repr(v) for v in src.GetGeoTransform())
    srs = escape(src.GetProjection())
    src = None
    bands = []
    for i, (name, interp) in enumerate(zip(rgb, ('Red', 'Green', 'Blue')), 1):
        href = by_band[name]
        lo, hi = STRETCH[name]
        ratio = 255.0 / (hi - lo)
        bands.append(f'''  <VRTRasterBand dataType="Byte" band="{i}">
    <ColorInterp>{interp}</ColorInterp>
    <ComplexSource>
      <SourceFilename relativeToVRT="0">{escape(vsicurl(href))}</SourceFilename>
      <SourceBand>1</SourceBand>
      <ScaleOffset>{-lo * ratio!r}</ScaleOffset>
      <ScaleRatio>{ratio!r}</ScaleRatio>
      <NODATA>0</NODATA>
    </ComplexSource>
  </VRTRasterBand>''')
    xml = (f'<VRTDataset rasterXSize="{xs}" rasterYSize="{ys}">\n  <SRS>{srs}</SRS>\n'
           f'  <GeoTransform>{gt}</GeoTransform>\n' + '\n'.join(bands) + '\n</VRTDataset>\n')
    gdal.FileFromMemBuffer(path, xml.encode('utf-8'))
    return None


def raster_layer(path, name):
    """Raster layer of an 8-bit RGB VRT shown without any automatic contrast stretch."""
    lyr = QgsRasterLayer(path, name, 'gdal')
    if lyr.isValid():
        lyr.setContrastEnhancement(QgsContrastEnhancement.NoEnhancement)
    return lyr


def build_vrt_from(tile, iso_date, hrefs, rgb=None):
    """RGB VRT in memory for an explicit composite (rgb: see write_rgb_vrt). Returns (path, error)."""
    _configure_gdal()
    path = f'{VSIMEM_DIR}/S2-16D_V2_{tile}_{iso_date.replace("-", "")}{_rgb_suffix(rgb)}.vrt'
    _unlink(path)
    err = write_rgb_vrt(path, hrefs, rgb)
    return (None, err) if err else (path, None)


def _rgb_suffix(rgb):
    """'' for the default composition, else e.g. '_B08B11B04' (other VRT path and layer name)."""
    return '' if not rgb or tuple(rgb) == BANDS else '_' + ''.join(rgb)


MESES = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez']


def least_cloud_by_month(tile, years, months):
    """
    One composite per month of each year, in the given order (e.g. 2024 jul, ago, set,
    then 2023, then 2022): the 16-day composite of that month with the lowest cloud cover
    (ties: the earlier date). Returns {(year, month): composite | None}.
    """
    got, _ = workers.run_wait({(y, m): (month_composites, tile, y, m) for y in years for m in months})
    picks = {}
    for y in years:
        for m in months:
            comps = got.get((y, m)) or []
            picks[(y, m)] = min(comps, key=lambda c: (c['cloud'], c['date'])) if comps else None
    return picks


def pick_label(key):
    """'2024' for a year key, '2024 jul' for a (year, month) key."""
    return f'{key[0]} {MESES[key[1] - 1]}' if isinstance(key, tuple) else str(key)


def months_label(months):
    """'jul', 'jul a set' (consecutive months) or 'jul, set'."""
    meses = MESES
    months = sorted(months)
    if len(months) == 1:
        return meses[months[0] - 1]
    if months == list(range(months[0], months[-1] + 1)):
        return f'{meses[months[0] - 1]} a {meses[months[-1] - 1]}'
    return ', '.join(meses[m - 1] for m in months)


def load_tile_composites(tile, picks, log=None, month=7, months=None, rgb=None):
    """
    Loads the chosen composites ({year: composite}) into an "Imagens BDC — Tile X"
    group, one subgroup per year named with the date and cloud cover. rgb = band names
    for R, G, B (default BANDS, 11/8/4). Returns (group, subgroups).
    """
    log = log or (lambda m: None)
    remove_images()
    project = QgsProject.instance()
    rotulo = months_label(months or (month,))
    group = project.layerTreeRoot().addGroup(f'{GROUP_PREFIX} — Tile {tile} ({rotulo}, menor nuvem)')
    group.setCustomProperty(LAYER_PROP, tile)
    subgroups = []
    vrts, errs = workers.run_wait({y: (build_vrt_from, tile, c['date'], c['hrefs'], rgb)
                                   for y, c in picks.items() if c}, 'gdal')
    for key, comp in picks.items():
        year = pick_label(key)
        onde = MESES[key[1] - 1] if isinstance(key, tuple) else rotulo
        sub = group.addGroup(year)
        sub.setCustomProperty(LAYER_PROP, tile)
        subgroups.append(sub)
        if not comp:
            log(f'Imagem {year} do tile {tile}: nenhuma composição em {onde} no BDC.')
            sub.setName(f'{year} (indisponível)')
            continue
        d = comp['date']
        path, err = vrts.get(key) or (None, str(errs.get(key)))
        lyr = raster_layer(path, f'S2-16D_V2_{tile}_{d.replace("-", "")}{_rgb_suffix(rgb)}.vrt') if path else None
        if err or lyr is None or not lyr.isValid():
            log(f'Imagem {year} do tile {tile}: {err or "o QGIS não conseguiu abrir o VRT."}')
            if path:
                _unlink(path)
            sub.setName(f'{year} (indisponível)')
            continue
        lyr.setCustomProperty(LAYER_PROP, tile)
        lyr.setCustomProperty(DATE_PROP, d)
        project.addMapLayer(lyr, False)
        sub.addLayer(lyr)
        sub.setName(f'{year} ({d[8:10]}/{d[5:7]}, {comp["cloud"]:.0f}% nuvem)')
        log(f'Imagem {year} carregada: composição de {d[8:10]}/{d[5:7]}/{d[:4]} '
            f'({comp["cloud"]:.1f}% de nuvem no tile)')
    return group, subgroups


# ═══════════════════════════════════════════════════════════════════════
# Project layers
# ═══════════════════════════════════════════════════════════════════════
def _group_name(tile, ref=DEFAULT_REF):
    return f'{GROUP_PREFIX} — Tile {tile} ({_ddmm(ref)})'


def load_tile_images(tile, log=None, years=IMAGE_YEARS, ref=DEFAULT_REF):
    """
    Loads the images of the reference day (month, day) of the given years into an
    "Imagens BDC — Tile XXXXXX" group with one subgroup per year. Returns (group, subgroups).
    """
    log = log or (lambda m: None)
    remove_images()
    project = QgsProject.instance()
    root = project.layerTreeRoot()
    group = root.addGroup(_group_name(tile, ref))  # bottom of the legend: samples stay on top
    group.setCustomProperty(LAYER_PROP, tile)
    subgroups = []
    vrts, errs = workers.run_wait({y: (build_vrt, tile, y, ref) for y in years}, 'gdal')
    for year in years:
        sub = group.addGroup(str(year))
        sub.setCustomProperty(LAYER_PROP, tile)
        subgroups.append(sub)
        try:
            _load_year(project, sub, tile, year, vrts.get(year) or (None, None, str(errs.get(year))), log, ref)
        except Exception as e:  # one failing year does not stop the others
            log(f'Imagem {year} do tile {tile}: {e}')
            sub.setName(f'{year} (indisponível)')
    return group, subgroups


def _load_year(project, sub, tile, year, vrt, log, ref=DEFAULT_REF):
    """RGB VRT (R11 G08 B04) of the reference day of the year, as a layer in the subgroup."""
    path, d, err = vrt
    if err:
        log(f'Imagem {year} do tile {tile}: {err}')
        sub.setName(f'{year} (indisponível)')
        return
    lyr = raster_layer(path, vrt_name(tile, year, ref))
    if not lyr.isValid():
        log(f'Imagem {year} do tile {tile}: o QGIS não conseguiu abrir o VRT.')
        _unlink(path)
        sub.setName(f'{year} (indisponível)')
        return
    lyr.setCustomProperty(LAYER_PROP, tile)
    lyr.setCustomProperty(DATE_PROP, d)
    project.addMapLayer(lyr, False)
    sub.addLayer(lyr)
    dia = f'{d[8:10]}/{d[5:7]}/{d[0:4]}'
    nota = '' if d.endswith(f'-{ref[0]:02d}-{ref[1]:02d}') else \
        f' (cubo de 16 dias iniciado em {dia}, que contém {_ddmm(ref)})'
    log(f'Imagem {year} carregada: {lyr.name()}{nota}')


def stop_rendering():
    try:
        from qgis.utils import iface
        iface.mapCanvas().stopRendering()
    except Exception:
        pass


def remove_images():
    """Removes the image layers/groups from the project and the VRTs from memory."""
    project = QgsProject.instance()
    ids = [lid for lid, lyr in project.mapLayers().items()
           if lyr.customProperty(LAYER_PROP) is not None]
    if ids:
        stop_rendering()     # no drawing thread may be reading a VRT that is about to go
        project.removeMapLayers(ids)
    root = project.layerTreeRoot()
    # top-level groups only: year subgroups go with their parent
    topo = [n for n in root.findGroups(True)
            if n.customProperty(LAYER_PROP) is not None
            and not (isinstance(n.parent(), QgsLayerTreeGroup)
                     and n.parent().customProperty(LAYER_PROP) is not None)]
    for g in topo:
        g.parent().removeChildNode(g)
    _clear_vsimem()


def _clear_vsimem():
    try:
        files = gdal.ReadDirRecursive(VSIMEM_DIR) or []
    except Exception:
        files = []
    for f in files:
        _unlink(f'{VSIMEM_DIR}/{f}')
    try:
        gdal.RmdirRecursive(VSIMEM_DIR)
    except Exception:
        pass
