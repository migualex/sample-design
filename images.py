# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
"""
BDC images: Brazil Data Cube access token, Sentinel-2 composites (VRT) and the image navigator.

Sections: bdc_auth, bdc_images, connect_nav (merged in 0.8.7).
"""


# ===========================================================================
# bdc_auth
# ===========================================================================
#
# Access token of the BIG/BDC platform (https://data.inpe.br/docs/autenticacao/), mandatory
# from January 4, 2027 for the STAC, the WTSS and the image files.
#
# The token is always sent in the "Authorization: Bearer" header, never in the address, so it
# does not end up in layer names, VRTs, QGIS projects or log messages. The default one comes
# from db_secrets.py (BDC_TOKEN), which is not versioned; each user may set his own in the
# "Connect" tab (kept in the QGIS settings of this computer).

import threading
import urllib.request

from osgeo import gdal
from qgis.core import QgsSettings

try:
    from .db_secrets import BDC_TOKEN
except Exception:
    BDC_TOKEN = ''

HOST = 'https://data.inpe.br/'
_S_TOKEN = 'SampleDesign/bdc_token'

_lock = threading.Lock()
_user_token = None      # read once from the settings (QgsSettings only on the main thread)
_applied = None         # token already given to GDAL


def load():
    """Reads the user's token. Called on the main thread when the plugin starts."""
    global _user_token
    _user_token = str(QgsSettings().value(_S_TOKEN, '') or '').strip()
    configure_gdal()


def user_token():
    return _user_token or ''


def set_user_token(token):
    """Own token of this computer; empty goes back to the default one."""
    global _user_token
    _user_token = (token or '').strip()
    QgsSettings().setValue(_S_TOKEN, _user_token)
    configure_gdal()


def token():
    return _user_token or BDC_TOKEN or ''


def request(url, data=None, method=None, headers=None):
    """urllib Request to the platform, with the token."""
    h = {'User-Agent': 'SampleDesign-QGIS', 'Accept': 'application/json'}
    h.update(headers or {})
    if token() and url.startswith(HOST):
        h['Authorization'] = f'Bearer {token()}'
    return urllib.request.Request(url, data=data, method=method, headers=h)


def vsicurl(href):
    """GDAL path of an image file (the token goes in the header, see configure_gdal)."""
    configure_gdal()
    if token() and href.startswith(HOST) and not hasattr(gdal, 'SetPathSpecificOption'):
        # GDAL < 3.6 has no per-address options: the address is the only way to send it
        sep = '&' if '?' in href else '?'
        return f'/vsicurl/{href}{sep}access_token={token()}'
    return '/vsicurl/' + href


def configure_gdal():
    """
    Options of the remote reads, only for the BDC addresses (other layers of the user are not
    affected). The time limits matter most: without them GDAL waits for ever for a server that
    stops answering, and QGIS freezes with it.
    """
    global _applied
    setp = getattr(gdal, 'SetPathSpecificOption', None)     # GDAL >= 3.6
    if setp is None:
        return
    with _lock:
        if _applied == token():
            return
        prefix = '/vsicurl/' + HOST
        opts = {'GDAL_DISABLE_READDIR_ON_OPEN': 'EMPTY_DIR',
                'GDAL_HTTP_MULTIRANGE': 'YES',
                'GDAL_HTTP_MERGE_CONSECUTIVE_RANGES': 'YES',
                'GDAL_HTTP_CONNECTTIMEOUT': '10',
                'GDAL_HTTP_TIMEOUT': '60',
                'GDAL_HTTP_LOW_SPEED_TIME': '10',     # gives up after 10 s below 100 bytes/s
                'GDAL_HTTP_LOW_SPEED_LIMIT': '100',
                'GDAL_HTTP_MAX_RETRY': '1',
                'GDAL_HTTP_RETRY_DELAY': '1',
                'GDAL_HTTP_HEADERS': f'Authorization: Bearer {token()}' if token() else None}
        for k, v in opts.items():
            try:
                setp(prefix, k, v)
            except Exception:
                pass
        _applied = token()


def explain(error):
    """Message of an access error, with the way out when the token was refused."""
    txt = str(error)
    if '401' in txt or '403' in txt:
        return 'a plataforma BIG/BDC recusou o token de acesso. Informe um token válido em Connect → Token BIG/BDC.'
    return txt


# ===========================================================================
# bdc_images
# ===========================================================================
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
_configure_gdal = configure_gdal
bdc_request = request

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


# ===========================================================================
# connect_nav
# ===========================================================================
#
# Layer-group navigation (from the "Connect" plugin), used only in the
# API projects (Pantanal VS and Amazônia NF). The panel lives in the "Connect" tab:
#
#   • the BDC image year subgroups (2026, 2025, 2024) are added automatically;
#   • other groups can be added from the legend context menu;
#   • ↑ / ↓ show the previous/next group (one visible at a time);
#   • F9 switches to/from the "Connect" tab (on_f9 callback set by the dock).
#
# Keys are only captured with the QGIS main window active, no modal dialog
# open and focus outside text fields, lists and combo boxes, so the arrows
# keep working there.

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QEvent, QObject, Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QAbstractSpinBox, QApplication, QComboBox,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPlainTextEdit, QPushButton, QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
)
from qgis.core import Qgis, QgsLayerTreeGroup

# QAction lives in QtWidgets on Qt5 and in QtGui on Qt6 (QGIS 4)
try:
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction

# Sample Design palette (same values as sampler_dock.py)
C_ATIVO = '#7EB8D4'
C_INATIVO = '#A0AEC0'
C_ITEM_ATIVO = '#5B9BBF'

_TEXT_WIDGETS = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QComboBox,
                 QAbstractItemView)


class ConnectNav(QObject):

    def __init__(self, iface, btn_style='', parent=None):
        super().__init__(parent)
        self.iface = iface
        self._btn_style = btn_style
        self._groups = []  # QgsLayerTreeGroup, in navigation order
        self._current = -1
        self._enabled = False
        self._status = None
        self.on_f9 = None            # set by the dock: switches to the "Connect" tab
        self.panel = self._build_panel()
        # Only the widget with the focus (and the main window) is watched, and only while the
        # navigation is on. A filter on the whole application would run Python code for every
        # event of QGIS (each repaint, mouse move...), which slows everything down while worker
        # threads are busy.
        self._watched = []
        QApplication.instance().focusChanged.connect(self._watch_focus)
        try:
            iface.layerTreeView().contextMenuAboutToShow.connect(self._add_context_menu)
        except Exception:
            pass

    # ------------------------------------------------------------------ UI
    def _build_panel(self):
        box = QWidget()
        box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        head = QHBoxLayout()
        ttl = QLabel('Navegação de imagens')
        ttl.setStyleSheet('font-size:9.5pt; font-weight:700;')
        keys = QLabel('↑ ↓ alternam · F9 volta à Coleta')
        keys.setStyleSheet('color:#8A93A2; font-size:7.5pt;')
        head.addWidget(ttl)
        head.addStretch()
        head.addWidget(keys)
        lay.addLayout(head)

        self.list = QListWidget()
        self.list.setObjectName('lista_connect')
        self.list.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.setMinimumHeight(70)
        self.list.setMaximumHeight(120)
        self.list.setToolTip('Duplo clique mostra o grupo; arraste para reordenar.')
        self.list.setStyleSheet('QListWidget { border:1px solid #E2E8F0; border-radius:6px; padding:2px; }'
                                'QListWidget::item { padding:3px; font-size:8.5pt; }')
        self.list.itemDoubleClicked.connect(self._jump_to_item)
        self.list.model().rowsMoved.connect(self._order_from_list)
        lay.addWidget(self.list)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_prev = QPushButton('▲ Anterior')
        self.btn_next = QPushButton('▼ Próxima')
        self.btn_remove = QPushButton('Remover')
        for b in (self.btn_prev, self.btn_next, self.btn_remove):
            if self._btn_style:
                b.setStyleSheet(self._btn_style)
            row.addWidget(b)
        self.btn_prev.clicked.connect(lambda: self.navigate(-1))
        self.btn_next.clicked.connect(lambda: self.navigate(1))
        self.btn_remove.clicked.connect(self._remove_selected)
        lay.addLayout(row)

        dica = QLabel('Para incluir outro grupo: botão direito nele na legenda → '
                      '"Connect: Adicionar grupo".')
        dica.setWordWrap(True)
        dica.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        dica.setStyleSheet('color:#8A93A2; font-size:7.5pt;')
        lay.addWidget(dica)
        self.btn_token = QPushButton('Token BIG/BDC')
        self.btn_token.setToolTip('Token de acesso às imagens e séries do Brazil Data Cube. O plugin já vem '
                                  'com um; informe o seu se preferir ou se o padrão expirar.')
        if self._btn_style:
            self.btn_token.setStyleSheet(self._btn_style)
        self.btn_token.clicked.connect(self._ask_token)
        lay.addWidget(self.btn_token)
        self._paint_current()
        return box

    def _ask_token(self):
        txt, ok = QInputDialog.getText(
            self.panel, 'Token BIG/BDC',
            'Token de acesso da plataforma BIG/BDC (data.inpe.br).\n'
            'Deixe vazio para usar o token padrão do plugin.',
            QLineEdit.EchoMode.Password, user_token())
        if ok:
            set_user_token(txt)
            self.iface.messageBar().pushMessage(
                'Sample Design', 'Token BIG/BDC salvo neste computador.' if txt.strip()
                else 'Usando o token padrão do plugin.', level=Qgis.Success, duration=3)

    def _status_label(self):
        if self._status is None:
            self._status = QLabel('')
            try:
                self.iface.mainWindow().statusBar().insertWidget(0, self._status)
            except Exception:
                pass
        return self._status

    # ------------------------------------------------------------ state
    def set_enabled(self, enabled):
        """Turns navigation (keys, context menu, status label) on/off."""
        self._enabled = bool(enabled)
        self.panel.setEnabled(self._enabled)
        self._watch_focus(None, QApplication.focusWidget())
        if not self._enabled:
            self.clear()
        self._paint_current()

    def _prune(self):
        vivos = [g for g in self._groups if not sip.isdeleted(g) and g.parent() is not None]
        if len(vivos) != len(self._groups):
            atual = self._groups[self._current] if 0 <= self._current < len(self._groups) else None
            self._groups = vivos
            self._current = vivos.index(atual) if atual in vivos else -1
            self._refresh_list()
            self._paint_current()

    def set_groups(self, groups, show_first=True):
        """Replaces the list (e.g. image year subgroups) and shows the first one."""
        self._groups = [g for g in groups if g is not None and not sip.isdeleted(g)]
        self._current = -1
        for g in self._groups:
            g.setItemVisibilityChecked(False)
        if show_first and self._groups:
            self._current = 0
            self._groups[0].setItemVisibilityChecked(True)
        self._refresh_list()
        self._paint_current()

    def add_group(self, group):
        self._prune()
        if group in self._groups:
            return
        self._groups.append(group)
        group.setItemVisibilityChecked(False)
        self._refresh_list()
        self.iface.messageBar().pushMessage(
            'Sample Design', f"Grupo '{group.name()}' incluído na navegação.",
            level=Qgis.Success, duration=2)

    def remove_group(self, group):
        self._prune()
        if group not in self._groups:
            return
        idx = self._groups.index(group)
        self._groups.pop(idx)
        if idx == self._current:
            self._current = -1
        elif idx < self._current:
            self._current -= 1
        self._refresh_list()
        self._paint_current()

    def clear(self):
        self._groups = []
        self._current = -1
        self._refresh_list()
        self._paint_current()

    def navigate(self, direction):
        self._prune()
        if not self._groups:
            self.iface.messageBar().pushMessage(
                'Sample Design', 'Nenhum grupo na navegação de imagens.',
                level=Qgis.Warning, duration=2)
            return
        if 0 <= self._current < len(self._groups):
            self._groups[self._current].setItemVisibilityChecked(False)
        if self._current < 0:
            self._current = 0 if direction > 0 else len(self._groups) - 1
        else:
            self._current = (self._current + direction) % len(self._groups)
        self._show_current()

    def _show_current(self):
        g = self._groups[self._current]
        g.setItemVisibilityChecked(True)
        # the parent group ("Imagens BDC — Tile ...") must be visible too
        p = g.parent()
        while isinstance(p, QgsLayerTreeGroup) and p.parent() is not None:
            p.setItemVisibilityChecked(True)
            p = p.parent()
        self.iface.mapCanvas().refresh()
        self._refresh_list()
        self._paint_current()

    # ------------------------------------------------------------ list
    def _refresh_list(self):
        self.list.blockSignals(True)
        self.list.clear()
        for i, g in enumerate(self._groups):
            if sip.isdeleted(g):
                continue
            it = QListWidgetItem(('▶ ' if i == self._current else '   ') + self._label(g))
            it.setData(Qt.ItemDataRole.UserRole, i)
            if i == self._current:
                it.setForeground(QColor(C_ITEM_ATIVO))
            self.list.addItem(it)
        if 0 <= self._current < self.list.count():
            self.list.setCurrentRow(self._current)
        self.list.blockSignals(False)

    @staticmethod
    def _label(g):
        p = g.parent()
        if isinstance(p, QgsLayerTreeGroup) and p.parent() is not None:
            return f'{g.name()}  ·  {p.name()}'
        return g.name()

    def _order_from_list(self, *args):
        atual = self._groups[self._current] if 0 <= self._current < len(self._groups) else None
        nova = []
        for r in range(self.list.count()):
            i = self.list.item(r).data(Qt.ItemDataRole.UserRole)
            if isinstance(i, int) and 0 <= i < len(self._groups):
                nova.append(self._groups[i])
        if len(nova) == len(self._groups):
            self._groups = nova
            self._current = nova.index(atual) if atual in nova else -1
        self._refresh_list()

    def _jump_to_item(self, item):
        self._prune()
        i = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(i, int) or not 0 <= i < len(self._groups):
            return
        if 0 <= self._current < len(self._groups):
            self._groups[self._current].setItemVisibilityChecked(False)
        self._current = i
        self._show_current()

    def _remove_selected(self):
        it = self.list.currentItem()
        if it is None:
            return
        i = it.data(Qt.ItemDataRole.UserRole)
        if isinstance(i, int) and 0 <= i < len(self._groups):
            self.remove_group(self._groups[i])

    def _paint_current(self):
        # the active group is marked (▶) in the list and shown on the QGIS status bar
        ativo = 0 <= self._current < len(self._groups)
        if self._enabled and ativo:
            lbl = self._status_label()
            lbl.setText(f'  {self._label(self._groups[self._current])}  ')
            lbl.setStyleSheet(f'color:white; background:{C_ATIVO}; font-size:10px; '
                              'padding:2px 10px; border-radius:3px; font-weight:bold;')
            lbl.setVisible(True)
        elif self._status is not None:
            self._status.setVisible(False)

    # ------------------------------------------------------- legend
    def _add_context_menu(self, menu):
        if not self._enabled:
            return
        try:
            nodes = self.iface.layerTreeView().selectedNodes()
        except Exception:
            return
        self._prune()
        grupos = [n for n in nodes if isinstance(n, QgsLayerTreeGroup)]
        add = [g for g in grupos if g not in self._groups]
        rem = [g for g in grupos if g in self._groups]
        if not add and not rem:
            return
        menu.addSeparator()
        if add:
            a = QAction('Connect: Adicionar grupo' if len(add) == 1
                        else f'Connect: Adicionar {len(add)} grupos', menu)
            a.triggered.connect(lambda: [self.add_group(g) for g in add])
            menu.addAction(a)
        if rem:
            r = QAction('Connect: Remover grupo' if len(rem) == 1
                        else f'Connect: Remover {len(rem)} grupos', menu)
            r.triggered.connect(lambda: [self.remove_group(g) for g in rem])
            menu.addAction(r)

    # --------------------------------------------------------- keyboard
    def _watch_focus(self, _old=None, new=None):
        for w in self._watched:
            if not sip.isdeleted(w):
                w.removeEventFilter(self)
        self._watched = []
        if not self._enabled:
            return
        for w in (self.iface.mainWindow(), new):
            if w is not None and not sip.isdeleted(w) and w not in self._watched:
                w.installEventFilter(self)
                self._watched.append(w)

    def _keys_allowed(self):
        if not self._enabled or QApplication.activeModalWidget() is not None:
            return False
        if QApplication.activeWindow() is not self.iface.mainWindow():
            return False
        return not isinstance(QApplication.focusWidget(), _TEXT_WIDGETS)

    def eventFilter(self, obj, event):
        # a key not used by the focused widget goes up to the main window, also watched: it is
        # handled only once, by the first one
        if event.type() != QEvent.Type.KeyPress:
            return False
        key = event.key()
        if key not in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_F9):
            return False
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier |
                                Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.MetaModifier):
            return False
        if not self._keys_allowed():
            return False
        if key == Qt.Key.Key_F9:
            if self.on_f9 is not None:
                self.on_f9()
            return True
        if not self._groups:
            return False  # no groups: let QGIS handle the arrows
        self.navigate(1 if key == Qt.Key.Key_Down else -1)
        return True

    # ------------------------------------------------------------ teardown
    def unload(self):
        try:
            QApplication.instance().focusChanged.disconnect(self._watch_focus)
            self._enabled = False
            self._watch_focus()
        except Exception:
            pass
        try:
            self.iface.layerTreeView().contextMenuAboutToShow.disconnect(self._add_context_menu)
        except Exception:
            pass
        if self._status is not None:
            try:
                self.iface.mainWindow().statusBar().removeWidget(self._status)
                self._status.deleteLater()
            except Exception:
                pass
            self._status = None
