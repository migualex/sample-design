# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
#
# "Série temporal" tab: time series (indices and spectral bands) of the samples,
# read from the Brazil Data Cube WTSS (Web Time Series Service, same service as
# the BDC code-gallery wtss-introduction notebook), smoothed with a
# Savitzky-Golay filter and plotted with matplotlib.

import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime

from qgis.PyQt.QtCore import QDate, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QPalette
from qgis.PyQt.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDateEdit, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)
from .bdc_images import (read_band_values, raster_means, cube_items, LAYER_PROP as IMAGES_PROP,
                         REFLECTANCE_SCALE)
from qgis.core import (QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsGeometry, QgsProject,
                       QgsRasterLayer)
from qgis.PyQt import sip

try:
    import numpy as np
except ImportError:  # pragma: no cover - QGIS always ships numpy
    np = None
try:
    from scipy.signal import savgol_filter as _scipy_savgol
except Exception:
    _scipy_savgol = None
try:
    from matplotlib.figure import Figure
    try:
        from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
    except ImportError:
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
    import matplotlib.dates as mdates
    from matplotlib.lines import Line2D
    from matplotlib.transforms import ScaledTranslation
except Exception:
    Figure = FigureCanvas = mdates = Line2D = ScaledTranslation = None

WTSS_URL = 'https://data.inpe.br/bdc/wtss/v4'
COVERAGES = ['S2-16D-2', 'LANDSAT-16D-1', 'CBERS4-WFI-16D-2', 'mod13q1-6.1']
ATTRIBUTES = ['NDVI', 'EVI']
MAX_SAMPLES = 25
_TIMEOUT = 40
_WORKERS = 6                      # parallel WTSS queries (one per sample)
_PREFETCH = ('NDVI', 'EVI', 'NBR')  # indices fetched with the first query of each sample


# ═══════════════════════════════════════════════════════════════════════
# WTSS client
# ═══════════════════════════════════════════════════════════════════════
_RETRIES = (1.5, 3.0, 6.0)   # waits (s) before each new try when the WTSS fails


def _get_json(url):
    """GET with automatic retries: the WTSS often answers HTTP 500 for a few seconds."""
    for wait in _RETRIES + (None,):
        try:
            req = urllib.request.Request(url, headers={'Accept': 'application/json',
                                                       'User-Agent': 'SampleDesign-QGIS'})
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            if e.code < 500 or wait is None:
                raise
        except (urllib.error.URLError, TimeoutError, OSError):
            if wait is None:
                raise
        time.sleep(wait)


_nodata_cache = {}


def nodata_values(coverage):
    """{attribute: scaled nodata value} of a coverage (WTSS returns scaled values)."""
    if coverage not in _nodata_cache:
        out = {}
        try:
            for b in _get_json(f'{WTSS_URL}/{urllib.parse.quote(coverage)}').get('bands', []):
                if b.get('nodata') is not None:
                    out[str(b.get('name'))] = float(b['nodata']) * float(b.get('scale') or 1)
        except Exception:
            pass
        _nodata_cache[coverage] = out
    return _nodata_cache[coverage]


def fetch_series(coverage, lon, lat, start, end, attributes=ATTRIBUTES):
    """
    Time series of one location. start/end are date objects.
    Returns (dates, {attribute: [float | None]}); nodata becomes None.
    """
    params = {
        'attributes': ','.join(attributes),
        'geom': json.dumps({'type': 'Point', 'coordinates': [round(lon, 7), round(lat, 7)]}),
        'start_datetime': f'{start:%Y-%m-%d}T00:00:00Z',
        'end_datetime': f'{end:%Y-%m-%d}T23:59:59Z',
    }
    url = f'{WTSS_URL}/{urllib.parse.quote(coverage)}/timeseries?{urllib.parse.urlencode(params)}'
    js = _get_json(url)
    results = js.get('results') or []
    if not results:
        raise RuntimeError(js.get('description') or 'sem resultado do WTSS')
    ts = results[0].get('time_series') or {}
    dates = [datetime.strptime(d[:10], '%Y-%m-%d').date() for d in ts.get('timeline', [])]
    nodata = nodata_values(coverage)
    values = {}
    for attr, vals in (ts.get('values') or {}).items():
        nd = nodata.get(attr)
        clean = []
        for v in vals:
            bad = (v is None or (nd is not None and abs(v - nd) < 1e-6)
                   or not -1.0 <= v <= 1.0 or (isinstance(v, float) and math.isnan(v)))
            clean.append(None if bad else float(v))
        values[attr] = clean
    return dates, values


# ═══════════════════════════════════════════════════════════════════════
# Savitzky-Golay
# ═══════════════════════════════════════════════════════════════════════
def _fill_gaps(values):
    """Linear interpolation over missing values (ends take the nearest valid value)."""
    idx = [i for i, v in enumerate(values) if v is not None]
    if not idx:
        return None
    out = list(values)
    for i in range(len(out)):
        if out[i] is not None:
            continue
        left = max((k for k in idx if k < i), default=None)
        right = min((k for k in idx if k > i), default=None)
        if left is None:
            out[i] = values[right]
        elif right is None:
            out[i] = values[left]
        else:
            w = (i - left) / (right - left)
            out[i] = values[left] * (1 - w) + values[right] * w
    return out


def _savgol_numpy(y, window, order):
    """Savitzky-Golay by least-squares convolution (used if scipy is missing)."""
    half = window // 2
    x = np.arange(-half, half + 1, dtype=float)
    coeffs = np.linalg.pinv(np.vander(x, order + 1, increasing=True))[0]
    padded = np.concatenate([np.full(half, y[0]), y, np.full(half, y[-1])])
    return np.convolve(padded, coeffs[::-1], mode='valid')


def savitzky_golay(values, window=7, order=2):
    """
    Smoothed copy of `values` (None = missing, interpolated first). The window
    is forced odd and shrunk to the series length. Returns None if not possible.
    """
    filled = _fill_gaps(values)
    if filled is None or np is None:
        return None
    n = len(filled)
    window = min(window, n if n % 2 else n - 1)
    if window % 2 == 0:
        window -= 1
    order = min(order, window - 1)
    if window < 3 or order < 1:
        return filled
    y = np.asarray(filled, dtype=float)
    if _scipy_savgol is not None:
        return list(_scipy_savgol(y, window, order, mode='interp'))
    return list(_savgol_numpy(y, window, order))


# ═══════════════════════════════════════════════════════════════════════
# Coverage attributes
# ═══════════════════════════════════════════════════════════════════════
_INDICES = ('NDVI', 'EVI', 'NBR')
# bands checked by default in "Bandas" mode (Sentinel-2/CBERS names, Landsat/MODIS common names)
_DEFAULT_BANDS = {'NDVI', 'NBR'}   # the user ticks other bands/indices when needed
# attributes of S2-16D-2 shown before the WTSS answers (the list is refreshed from the WTSS later)
_S2_ATTRS = [('NDVI', 'NDVI'), ('EVI', 'EVI'), ('NBR', 'NBR'), ('B01', 'B01 (coastal)'), ('B02', 'B02 (blue)'),
             ('B04', 'B04 (red)'), ('B08', 'B08 (nir)'), ('B8A', 'B8A (nir08)'), ('B09', 'B09 (nir09)'),
             ('B03', 'B03 (green)'), ('B11', 'B11 (swir16)'), ('B12', 'B12 (swir22)'), ('B05', 'B05 (rededge)'),
             ('B06', 'B06 (rededge)'), ('B07', 'B07 (rededge)')]
_BAND_COLORS = ['#1f77b4', '#2ca02c', '#d62728', '#9467bd', '#ff7f0e', '#8c564b',
                '#e377c2', '#17becf', '#bcbd22', '#7f7f7f', '#393b79', '#637939']
_SKIP_COMMON = {'quality', 'clearob', 'totalob', 'provenance', 'dataset', ''}
# spectral signature: Sentinel-2 bands of 10 m and 20 m of the cube shown on the map, in wavelength
# order (name, central wavelength in nm, resolution in m)
SPECTRAL_COVERAGE = 'S2-16D-2'
SPECTRAL_BANDS = [('B02', 490, 10), ('B03', 560, 10), ('B04', 665, 10), ('B05', 705, 20),
                  ('B06', 740, 20), ('B07', 783, 20), ('B08', 842, 10), ('B8A', 865, 20),
                  ('B11', 1610, 20), ('B12', 2190, 20)]
SPECTRAL_INDICES = ('NDVI', 'NBR')   # shown in the legend of each sample
INDEX_COLORS = {'NDVI': '#1A9850', 'NBR': '#E66101'}   # fixed colour of each index square
_BAND_LABEL_PT = 34   # room (points) below the spectral chart for the vertical band names
_attr_cache = {}


def coverage_attributes(coverage):
    """
    [(name, label)] of the attributes worth plotting: vegetation indices first,
    then the spectral bands (quality/auxiliary bands are left out).
    """
    if coverage not in _attr_cache:
        out = []
        try:
            bands = _get_json(f'{WTSS_URL}/{urllib.parse.quote(coverage)}').get('bands', [])
            idx = [b for b in bands if str(b.get('name')).upper() in _INDICES]
            idx.sort(key=lambda b: _INDICES.index(str(b['name']).upper()))
            spec = [b for b in bands if b not in idx
                    and str(b.get('common_name') or '').lower() not in _SKIP_COMMON]
            for b in idx + spec:
                name, common = str(b['name']), str(b.get('common_name') or '')
                out.append((name, name if b in idx or common.lower() == name.lower()
                            else f'{name} ({common})'))
        except Exception:
            pass
        _attr_cache[coverage] = out or [(a, a) for a in ATTRIBUTES]
    return _attr_cache[coverage]


def _dark():
    app = QApplication.instance()
    return bool(app) and app.palette().color(QPalette.ColorRole.Window).lightness() < 128


def _theme_axes(fig, ax):
    """Chart colours that follow the QGIS light/dark theme."""
    if _dark():
        bg, fg, grid = '#2B2B2B', '#E8E8E8', '#555555'
    else:
        bg, fg, grid = '#FFFFFF', '#2D3142', '#CCCCCC'
    fig.patch.set_facecolor(bg)
    ax.set_facecolor(bg)
    ax.tick_params(colors=fg)
    ax.yaxis.label.set_color(fg)
    ax.xaxis.label.set_color(fg)
    for t in ax.texts:
        if t.get_gid() == 'banda':      # band names under the spectral chart
            t.set_color(fg)
    ax.title.set_color(fg)
    for sp in ax.spines.values():
        sp.set_color(grid)
    ax.grid(True, alpha=0.3, color=grid)
    leg = ax.get_legend()
    if leg is not None:
        leg.get_frame().set_facecolor(bg)
        leg.get_frame().set_edgecolor(grid)
        for t in leg.get_texts():
            t.set_color(fg)


def _br(iso):
    """'YYYY-MM-DD' -> 'DD/MM/YYYY'."""
    return f'{iso[8:10]}/{iso[5:7]}/{iso[:4]}'


def _index_floor(ax):
    """Lower limit of an index chart: -0.2, or lower when a series goes below it (water: NDVI ~ -0.5)."""
    low = 0.0
    for line in ax.get_lines():
        ys = [float(y) for y in line.get_ydata() if y is not None and y == y]
        if ys:
            low = min(low, min(ys))
    return max(-1.0, min(-0.2, low - 0.05))


def is_index(attr):
    return str(attr).upper() in _INDICES


# ═══════════════════════════════════════════════════════════════════════
# Panel
# ═══════════════════════════════════════════════════════════════════════
class TimeSeriesPanel(QWidget):
    """
    Time series of the samples. Samples are dicts {id, label, color, geom
    (QgsGeometry), crs, layer_id?, fid?}:
      samples_provider()  -> samples selected on the map
      on_focus(sample)    -> dock highlights the sample on the map
    Clicking a sample in the list shows only that sample; "Ver todas" shows the
    checked ones again.
    """

    def __init__(self, samples_provider=None, btn_style='', parent=None):
        super().__init__(parent)
        self.samples_provider = samples_provider or (lambda: [])
        self.on_focus = None
        self.analysis_date = None
        self._samples = []          # sample dicts, in list order
        self._series = {}           # sample id -> (dates, {attr: values})
        self._focus = None          # id of the sample shown alone (None = checked ones)
        self._cache = {}
        self._attrs_loaded = False  # coverage bands are read from the WTSS on first use
        self.viewed_image = None    # (tile, date) of the image shown on the map (spectral signature)
        self._from_images = 0       # series read from the image files (WTSS down)
        self._spec_bands = None     # [(band index, label)] of a user image (None = BDC bands)
        self._spectra = {}          # sample id -> (observation date, {band: reflectance})
        self._spec_cache = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 6, 4, 4)
        lay.setSpacing(6)

        hint = QLabel(('Série temporal das amostras (BDC/WTSS), suavizada com Savitzky-Golay. '
            'Clique numa amostra da lista para ver só ela.'))
        hint.setWordWrap(True)
        hint.setStyleSheet('color:#8A93A2; font-size:7.5pt;')
        lay.addWidget(hint)

        box = QGroupBox('Consulta')
        g = QGridLayout(box)
        g.setHorizontalSpacing(6)
        g.setVerticalSpacing(4)
        self.combo_cov = QComboBox()
        self.combo_cov.addItems(COVERAGES)
        self.combo_attr = QComboBox()
        for name in ATTRIBUTES:
            self.combo_attr.addItem(name, name)
        self.date_start = QDateEdit()
        self.date_end = QDateEdit()
        for d in (self.date_start, self.date_end):
            d.setCalendarPopup(True)
            d.setDisplayFormat('dd/MM/yyyy')
        self.set_analysis_date(None)
        g.addWidget(QLabel('Cubo:'), 0, 0)
        g.addWidget(self.combo_cov, 0, 1, 1, 3)
        self.combo_attr.setVisible(False)   # kept internally; the checkboxes below choose what to plot
        g.addWidget(QLabel('De:'), 2, 0)
        g.addWidget(self.date_start, 2, 1)
        g.addWidget(QLabel('até:'), 2, 2)
        g.addWidget(self.date_end, 2, 3)
        # single "Bandas e índices" mode: one checked attribute without a chosen sample compares
        # all samples; otherwise the checked bands/indices of one sample are plotted together
        lbl_b = QLabel('Bandas e índices:')
        g.addWidget(lbl_b, 3, 0, 1, 4)
        self.bands_box = QWidget()
        self.bands_grid = QGridLayout(self.bands_box)
        self.bands_grid.setContentsMargins(0, 0, 0, 0)
        self.bands_grid.setHorizontalSpacing(8)
        self.bands_grid.setVerticalSpacing(2)
        self.band_checks = {}
        g.addWidget(self.bands_box, 4, 0, 1, 4)
        self._build_checks(_S2_ATTRS)
        lay.addWidget(box)

        box_f = QGroupBox('Filtro Savitzky-Golay')
        f = QHBoxLayout(box_f)
        self.chk_raw = QCheckBox('Original')
        self.chk_raw.setChecked(False)   # only "Suavizada" at start; the user ticks "Original" if wanted
        self.chk_sg = QCheckBox('Suavizada')
        self.chk_sg.setChecked(True)
        self.spin_window = QSpinBox()
        self.spin_window.setRange(3, 31)
        self.spin_window.setSingleStep(2)
        self.spin_window.setValue(7)
        self.spin_window.setToolTip('Janela (número ímpar de observações)')
        self.spin_order = QSpinBox()
        self.spin_order.setRange(1, 5)
        self.spin_order.setValue(2)
        self.spin_order.setToolTip('Grau do polinômio')
        f.addWidget(self.chk_raw)
        f.addWidget(self.chk_sg)
        f.addStretch()
        f.addWidget(QLabel('Janela:'))
        f.addWidget(self.spin_window)
        f.addWidget(QLabel('Grau:'))
        f.addWidget(self.spin_order)
        lay.addWidget(box_f)

        row = QHBoxLayout()
        self.btn_load = QPushButton('Selecionadas no mapa')
        self.btn_load.setToolTip('Carrega as amostras selecionadas no mapa (pontos, quadrados e polígonos).')
        self.btn_clear = QPushButton('Limpar')
        for b in (self.btn_load, self.btn_clear):
            if btn_style:
                b.setStyleSheet(btn_style)
            row.addWidget(b)
        lay.addLayout(row)

        self.lbl_status = QLabel('')
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet('color:#8A93A2; font-size:8pt;')
        lay.addWidget(self.lbl_status)

        if FigureCanvas is not None:
            self.figure = Figure(figsize=(4, 3), tight_layout=True)
            self.canvas = FigureCanvas(self.figure)
            self.canvas.setMinimumHeight(260)
            lay.addWidget(self.canvas, 1)
        else:
            self.figure = self.canvas = None
            lay.addWidget(QLabel('matplotlib não está disponível nesta instalação do QGIS.'))

        row_img = QHBoxLayout()
        row_img.addWidget(QLabel('Assinatura espectral'))
        # image choice hidden: the signature always comes from the WTSS (BDC image date on the map)
        self.combo_img = QComboBox()
        self.combo_img.setVisible(False)
        lay.addLayout(row_img)
        self.lbl_spec = QLabel('Assinatura espectral da imagem em exibição: carregue amostras.')
        self.lbl_spec.setWordWrap(True)
        self.lbl_spec.setStyleSheet('color:#8A93A2; font-size:7.5pt;')
        lay.addWidget(self.lbl_spec)
        if FigureCanvas is not None:
            self.fig_spec = Figure(figsize=(4, 3.2), tight_layout=True)
            self.canvas_spec = FigureCanvas(self.fig_spec)
            self.canvas_spec.setMinimumHeight(290)
            lay.addWidget(self.canvas_spec, 1)
            # the band names are spaced by the chart width: redraw when the panel is resized
            self._spec_resize = QTimer(self)
            self._spec_resize.setSingleShot(True)
            self._spec_resize.setInterval(80)
            self._spec_resize.timeout.connect(self._redraw_spectral)
            self.canvas_spec.mpl_connect('resize_event', lambda _e: self._spec_resize.start())
        else:
            self.fig_spec = self.canvas_spec = None

        row_l = QHBoxLayout()
        self.lbl_list = QLabel('Amostras carregadas (clique para ver só uma):')
        self.lbl_list.setStyleSheet('color:#8A93A2; font-size:7.5pt;')
        self.btn_show_all = QPushButton('Ver todas')
        if btn_style:
            self.btn_show_all.setStyleSheet(btn_style)
        self.btn_show_all.setEnabled(False)
        row_l.addWidget(self.lbl_list, 1)
        row_l.addWidget(self.btn_show_all)
        lay.addLayout(row_l)
        self.list = QListWidget()
        self.list.setMaximumHeight(130)
        self.list.setToolTip('Clique para ver só esta amostra. Desmarque para escondê-la em "Ver todas".')
        lay.addWidget(self.list)

        self.btn_load.clicked.connect(lambda: self.load(self.samples_provider()))
        self.btn_clear.clicked.connect(self.clear)
        self.btn_show_all.clicked.connect(lambda: self.set_focus(None))
        self.list.itemChanged.connect(lambda _: (self.redraw(), self._redraw_spectral()))
        self.list.itemClicked.connect(self._on_item_clicked)
        self.combo_cov.currentIndexChanged.connect(self._on_coverage_changed)
        self.combo_attr.currentIndexChanged.connect(self._on_attr_changed)
        for w in (self.chk_raw, self.chk_sg):
            w.toggled.connect(lambda _: self.redraw())
        for w in (self.spin_window, self.spin_order):
            w.valueChanged.connect(lambda _: self.redraw())
        self._fill_images()
        self.combo_img.currentIndexChanged.connect(self._on_image_changed)
        prj = QgsProject.instance()
        for sig in (prj.layersAdded, prj.layersRemoved):
            sig.connect(self._fill_images)
        self.redraw()  # empty chart already in the theme colours
        self._redraw_spectral()

    # ------------------------------------------------------------------ state
    def set_analysis_date(self, value):
        """Analysis date of the package: default period = the two years before it."""
        if isinstance(value, str) and value:
            try:
                value = datetime.strptime(value[:10], '%Y-%m-%d').date()
            except ValueError:
                value = None
        self.analysis_date = value if isinstance(value, date) else None
        end = self.analysis_date or date.today()
        self.date_end.setDate(QDate(end.year, end.month, end.day))
        self.date_start.setDate(QDate(end.year - 2, end.month, min(end.day, 28)))

    def set_viewed_image(self, image):
        """(tile, 'YYYY-MM-DD') of the BDC image shown on the map: the spectral signature follows it."""
        image = tuple(image) if image else None
        if image == self.viewed_image:
            return
        self.viewed_image = image
        if self.combo_img.currentData() is None:   # following the BDC image
            self._spectra = {}
            self._fetch_spectral(self._samples)

    def unload(self):
        prj = QgsProject.instance()
        for sig in (prj.layersAdded, prj.layersRemoved):
            try:
                sig.disconnect(self._fill_images)
            except (TypeError, RuntimeError):
                pass

    def _fill_images(self, *_):
        """'BDC image on the map' + every other raster layer of the project."""
        if sip.isdeleted(self.combo_img):
            return
        atual = self.combo_img.currentData()
        self.combo_img.blockSignals(True)
        self.combo_img.clear()
        self.combo_img.addItem('Imagem do BDC ligada no mapa', None)
        for lyr in QgsProject.instance().mapLayers().values():
            if (isinstance(lyr, QgsRasterLayer) and lyr.isValid()
                    and lyr.customProperty(IMAGES_PROP) is None):
                self.combo_img.addItem(lyr.name(), lyr.id())
        i = self.combo_img.findData(atual)
        self.combo_img.setCurrentIndex(i if i >= 0 else 0)
        self.combo_img.blockSignals(False)
        if atual is not None and i < 0:
            self._on_image_changed()

    def _on_image_changed(self, *_):
        self._spectra = {}
        self._fetch_spectral(self._samples)

    def attribute(self):
        return self.combo_attr.currentData() or self.combo_attr.currentText()

    def clear(self):
        self._samples = []
        self._series = {}
        self._spectra = {}
        self._focus = None
        self.list.clear()
        self.btn_show_all.setEnabled(False)
        self.lbl_status.setText('')
        self.redraw()

    def _on_coverage_changed(self, _):
        self._fill_attributes()
        self._series = {}
        self._fetch(self._samples)

    def _fill_attributes(self):
        """Index/band list of the selected coverage, keeping the current choice."""
        current = self.attribute()
        self.combo_attr.blockSignals(True)
        self.combo_attr.clear()
        for name, label in coverage_attributes(self.combo_cov.currentText()):
            self.combo_attr.addItem(label, name)
        i = self.combo_attr.findData(current)
        self.combo_attr.setCurrentIndex(i if i >= 0 else 0)
        self.combo_attr.blockSignals(False)
        self._build_checks(coverage_attributes(self.combo_cov.currentText()))

    def _build_checks(self, attrs):
        """Checkboxes of the coverage: indices first (unchecked), then the spectral bands."""
        previous = {n for n, c in self.band_checks.items() if c.isChecked()} if self.band_checks else None
        while self.bands_grid.count():
            w = self.bands_grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.band_checks = {}
        for k, (name, label) in enumerate(attrs):
            chk = QCheckBox(label)
            chk.setChecked(name in previous if previous else name in _DEFAULT_BANDS)
            chk.toggled.connect(self._on_band_toggled)
            self.band_checks[name] = chk
            self.bands_grid.addWidget(chk, k // 4, k % 4)

    def _on_band_toggled(self, _):
        attrs = self.wanted_attributes()
        if all(a in self._series.get(s['id'], (None, {}))[1] for s in self._samples for a in attrs):
            self._refresh_list()   # data already loaded (indices come with the first query)
            self.redraw()
            return
        # several boxes ticked in a row become a single query
        if not hasattr(self, '_fetch_timer'):
            self._fetch_timer = QTimer(self)
            self._fetch_timer.setSingleShot(True)
            self._fetch_timer.timeout.connect(lambda: self._fetch(self._samples))
        self._fetch_timer.start(350)

    def wanted_attributes(self):
        """Checked bands/indices."""
        return [n for n, c in self.band_checks.items() if c.isChecked()]

    def _on_attr_changed(self, _):
        self._fetch(self._samples)

    # ------------------------------------------------------------------ data
    def load(self, samples):
        """Replaces the loaded samples."""
        if not samples:
            self.lbl_status.setText('Selecione amostras no mapa e clique em "Selecionadas no mapa".')
            return
        extra = len(samples) - MAX_SAMPLES
        self._samples = list(samples[:MAX_SAMPLES])
        self._series = {}
        self._spectra = {}
        self._focus = None
        self._fetch(self._samples)
        self._fetch_spectral(self._samples)
        if extra > 0:
            self.lbl_status.setText(self.lbl_status.text() +
                                    f' Mostrando as {MAX_SAMPLES} primeiras ({extra} ficaram de fora).')

    def _period(self):
        return self.date_start.date().toPyDate(), self.date_end.date().toPyDate()

    def _fetch(self, samples):
        """Fetches the current attribute for the samples that do not have it yet, then redraws."""
        if not self._attrs_loaded:
            self._attrs_loaded = True
            self._fill_attributes()
        cov, attrs = self.combo_cov.currentText(), self.wanted_attributes()
        attr = ', '.join(attrs) if attrs else '-'
        start, end = self._period()
        if start >= end:
            self.lbl_status.setText('A data inicial deve ser anterior à final.')
            return
        dst = QgsCoordinateReferenceSystem('EPSG:4326')
        erros = []
        def missing(s):
            have = self._series.get(s['id'], (None, {}))[1]
            return [a for a in attrs if a not in have]
        todo = [s for s in samples if missing(s)]
        if todo:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            # the indices come along with the first query of each sample, so ticking them
            # later needs no new request
            available = {n for n in self.band_checks} or set(_PREFETCH)
            prefetch = [a for a in _PREFETCH if a in available]
            jobs = []
            for s in todo:
                pt = s['geom'].centroid().asPoint()  # the point itself for point samples
                src = s.get('crs')
                if src is not None and src.isValid() and src != dst:
                    pt = QgsCoordinateTransform(src, dst, QgsProject.instance()).transform(pt)
                have = self._series.get(s['id'], (None, {}))[1]
                need = missing(s) + [a for a in prefetch if a not in have and a not in attrs]
                jobs.append((s, (cov, tuple(need), round(pt.x(), 6), round(pt.y(), 6), start, end)))
            nodata_values(cov)  # filled once here, read by the worker threads
            # samples are queried in parallel (network only in the threads; Qt stays here)
            pending = {}
            with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
                for s, key in jobs:
                    if key not in self._cache:
                        pending[s['id']] = pool.submit(fetch_series, cov, key[2], key[3], start, end,
                                                       list(key[1]))
                while any(not f.done() for f in pending.values()):
                    done = sum(1 for f in pending.values() if f.done())
                    self.lbl_status.setText(f'Consultando o WTSS ({cov}, {attr}): '
                                            f'{done} de {len(pending)} amostra(s)...')
                    QApplication.processEvents()
                    time.sleep(0.05)
            falhas = []
            for s, key in jobs:
                if key not in self._cache:
                    try:
                        self._cache[key] = pending[s['id']].result()
                    except Exception as e:
                        falhas.append((s, key, e))
            # WTSS still failing after the retries: the series is read from the image files of
            # the same cube shown on the map (S2-16D only)
            if falhas and cov == SPECTRAL_COVERAGE:
                self._series_from_images(falhas, start, end)
            for s, key in jobs:
                try:
                    if key not in self._cache:
                        e = next((x[2] for x in falhas if x[0] is s), 'sem dados')
                        raise RuntimeError(e)
                    dates, values = self._cache[key]
                except Exception as e:
                    erros.append(f'{s["id"]}: {e}')
                    continue
                old = self._series.get(s['id'])
                merged = dict(old[1]) if old and old[0] == dates else {}
                merged.update(values)
                self._series[s['id']] = (dates, merged)
        finally:
            if todo:
                QApplication.restoreOverrideCursor()
        self._refresh_list()
        n = sum(1 for s in self._samples if s['id'] in self._series)
        msg = f'{n} série(s) de {cov}, {start:%d/%m/%Y} a {end:%d/%m/%Y}.'
        if self._from_images:
            msg += (f' WTSS indisponível: {self._from_images} série(s) lida(s) direto das imagens '
                    'do BDC.')
            self._from_images = 0
        if erros:
            msg += f' {len(erros)} erro(s): {erros[0]}'
        self.lbl_status.setText(msg)
        self.redraw()

    def _fetch_spectral(self, samples):
        """Reflectance of the 10 m and 20 m bands of each sample in the image shown on the map."""
        if not samples:
            self._redraw_spectral()
            return
        if self.combo_img.currentData() is not None:
            return self._fetch_spectral_layer(samples, self.combo_img.currentData())
        self._spec_bands = None
        img = self.viewed_image
        if not img:
            self.lbl_spec.setText('Assinatura espectral: ligue uma imagem do BDC no mapa para escolher a data.')
            self._redraw_spectral()
            return
        tile, d = img
        dst = QgsCoordinateReferenceSystem('EPSG:4326')
        todo, wkts, pts = [], [], []
        for s in samples:
            key = (tile, d, s['id'])
            if key in self._spec_cache:
                self._spectra[s['id']] = self._spec_cache[key]
                continue
            geom = QgsGeometry(s['geom'])
            src = s.get('crs')
            if src is not None and src.isValid() and src != dst:
                geom.transform(QgsCoordinateTransform(src, dst, QgsProject.instance()))
            todo.append(s)
            wkts.append(geom.asWkt())
            pt = geom.centroid().asPoint()
            pts.append((round(pt.x(), 6), round(pt.y(), 6)))
        erros = []
        bands = [b for b, _, _ in SPECTRAL_BANDS] + list(SPECTRAL_INDICES)
        da = date.fromisoformat(d)
        via_imagem = 0
        if todo:
            # 1) WTSS, the same service of the temporal series: one light query per sample
            #    (the pixel of the centroid, on the date of the image shown on the map)
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                nodata_values(SPECTRAL_COVERAGE)   # filled here, read by the threads
                pending = {}
                with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
                    for s, (lon, lat) in zip(todo, pts):
                        pending[s['id']] = pool.submit(fetch_series, SPECTRAL_COVERAGE, lon, lat,
                                                       da, da, bands)
                    while any(not f.done() for f in pending.values()):
                        done = sum(1 for f in pending.values() if f.done())
                        self.lbl_spec.setText(f'Assinatura espectral: consultando o WTSS ({_br(d)}), '
                                              f'{done} de {len(pending)} amostra(s)...')
                        QApplication.processEvents()
                        time.sleep(0.05)
                resto, resto_wkts = [], []
                for s, w in zip(todo, wkts):
                    sp = None
                    try:
                        dates, vals = pending[s['id']].result()
                        if da in dates:
                            i = dates.index(da)
                            sp = {b: (vals.get(b) or [None] * len(dates))[i] for b in bands}
                    except Exception as e:
                        erros.append(f'WTSS: {e}')
                    if sp and any(sp.get(b) is not None for b, _, _ in SPECTRAL_BANDS):
                        self._spec_cache[(tile, d, s['id'])] = (d, sp, 1)
                        self._spectra[s['id']] = (d, sp, 1)
                    else:
                        resto.append(s); resto_wkts.append(w)
            finally:
                QApplication.restoreOverrideCursor()
            todo, wkts = resto, resto_wkts
            via_imagem = len(todo)
        if todo:
            # 2) WTSS unavailable: read the image files (slower)
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                pending = {}
                # one thread per band: each opens the band COG and reads the sample pixels
                with ThreadPoolExecutor(max_workers=len(bands)) as pool:
                    for b in bands:
                        pending[b] = pool.submit(read_band_values, tile, d, b, wkts)
                    while any(not f.done() for f in pending.values()):
                        done = sum(1 for f in pending.values() if f.done())
                        self.lbl_spec.setText(f'Assinatura espectral: lendo a imagem de {_br(d)} '
                                              f'({done} de {len(bands)} arquivos)...')
                        QApplication.processEvents()
                        time.sleep(0.05)
                values = {}
                for b, f in pending.items():
                    try:
                        values[b] = f.result()
                    except Exception as e:
                        erros.append(f'{b}: {e}')
                        values[b] = [(None, 0)] * len(todo)
                for i, s in enumerate(todo):
                    sp = {b: values[b][i][0] for b in bands}
                    npx = max(values[b][i][1] for b, _, _ in SPECTRAL_BANDS)
                    if any(sp.get(b) is not None for b, _, _ in SPECTRAL_BANDS):
                        self._spec_cache[(tile, d, s['id'])] = (d, sp, npx)
                        self._spectra[s['id']] = (d, sp, npx)
            finally:
                QApplication.restoreOverrideCursor()
        msg = (f'Assinatura espectral (WTSS) da data da imagem em exibição: S2-16D de {_br(d)}, '
               'bandas de 10 m e 20 m, no pixel do centro de cada amostra.')
        if via_imagem:
            msg += (f' WTSS indisponível: {via_imagem} amostra(s) lida(s) direto da imagem '
                    '(média dos pixels dentro da amostra).')
            erros = [e for e in erros if not e.startswith('WTSS')]
        if erros:
            msg += f' {len(erros)} erro(s): {erros[0]}'
        self.lbl_spec.setText(msg)
        self._redraw_spectral()

    def _fetch_spectral_layer(self, samples, layer_id):
        """Spectral signature in a raster layer chosen by the user: every band of the image."""
        lyr = QgsProject.instance().mapLayer(layer_id)
        if lyr is None or not lyr.isValid():
            self.lbl_spec.setText('A imagem escolhida não está mais no projeto.')
            self._spec_bands = []
            self._redraw_spectral()
            return
        if lyr.providerType() != 'gdal':
            self.lbl_spec.setText(f'"{lyr.name()}" não é um arquivo de imagem (GDAL): escolha um '
                                  'GeoTIFF, VRT ou outro raster em arquivo.')
            self._spec_bands = []
            self._redraw_spectral()
            return
        path = lyr.source().split('|')[0]
        n = lyr.bandCount()
        self._spec_bands = [(i, lyr.bandName(i)) for i in range(1, n + 1)]
        dst = QgsCoordinateReferenceSystem('EPSG:4326')
        todo, wkts = [], []
        for s in samples:
            key = (layer_id, s['id'])
            if key in self._spec_cache:
                self._spectra[s['id']] = self._spec_cache[key]
                continue
            geom = QgsGeometry(s['geom'])
            src = s.get('crs')
            if src is not None and src.isValid() and src != dst:
                geom.transform(QgsCoordinateTransform(src, dst, QgsProject.instance()))
            todo.append(s)
            wkts.append(geom.asWkt())
        erros = []
        if todo:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                with ThreadPoolExecutor(max_workers=min(8, n)) as pool:
                    fut = {i: pool.submit(raster_means, path, i, wkts, None, None, lyr.crs().toWkt())
                           for i, _ in self._spec_bands}
                    while any(not f.done() for f in fut.values()):
                        done = sum(1 for f in fut.values() if f.done())
                        self.lbl_spec.setText(f'Assinatura espectral: lendo "{lyr.name()}" '
                                              f'({done} de {n} bandas)...')
                        QApplication.processEvents()
                        time.sleep(0.05)
                values = {}
                for i, f in fut.items():
                    try:
                        values[i] = f.result()
                    except Exception as e:
                        erros.append(f'banda {i}: {e}')
                        values[i] = [(None, 0)] * len(todo)
                for j, s in enumerate(todo):
                    sp = {i: values[i][j][0] for i, _ in self._spec_bands}
                    npx = max(values[i][j][1] for i, _ in self._spec_bands)
                    if any(v is not None for v in sp.values()):
                        self._spec_cache[(layer_id, s['id'])] = (lyr.name(), sp, npx)
                        self._spectra[s['id']] = (lyr.name(), sp, npx)
            finally:
                QApplication.restoreOverrideCursor()
        fora = [s['id'] for s in samples if s['id'] not in self._spectra]
        msg = (f'Assinatura espectral de "{lyr.name()}" ({n} banda(s)). Quadrados e polígonos: média '
               'dos pixels com centro dentro da amostra; pontos: o pixel do ponto.')
        if fora:
            msg += f' Fora da imagem ou sem dado: {", ".join(str(x) for x in fora)}.'
        if erros:
            msg += f' {len(erros)} erro(s): {erros[0]}'
        self.lbl_spec.setText(msg)
        self._redraw_spectral()

    def _series_from_images(self, falhas, start, end):
        """
        Time series of the samples the WTSS did not answer, read from the S2-16D image files
        (one file per date and band, only the pixel of each sample is downloaded).
        """
        restantes = list(falhas)
        while restantes:
            s0, key0, _ = restantes[0]
            try:
                self.lbl_status.setText('WTSS indisponível: buscando as imagens do BDC do período...')
                QApplication.processEvents()
                items = cube_items(key0[2], key0[3], start, end)
            except Exception:
                return
            if not items:
                return
            x0, y0, x1, y1 = items[0][2] or (-180, -90, 180, 90)
            grupo = [r for r in restantes if x0 <= r[1][2] <= x1 and y0 <= r[1][3] <= y1] or restantes[:1]
            restantes = [r for r in restantes if r not in grupo]
            # only the checked bands/indices (each one is a file per date)
            wanted = set(self.wanted_attributes())
            attrs = sorted({a for _, k, _ in grupo for a in k[1] if a in wanted} or
                           {a for _, k, _ in grupo for a in k[1]})
            wkts = [f'POINT({k[2]} {k[3]})' for _, k, _ in grupo]
            jobs = [(i, a, it[3].get(a)) for i, it in enumerate(items) for a in attrs if it[3].get(a)]
            res = {}
            with ThreadPoolExecutor(max_workers=16) as pool:
                fut = {(i, a): pool.submit(raster_means, '/vsicurl/' + href, 1, wkts, REFLECTANCE_SCALE, 0.0)
                       for i, a, href in jobs}
                while any(not f.done() for f in fut.values()):
                    done = sum(1 for f in fut.values() if f.done())
                    self.lbl_status.setText(f'WTSS indisponível: lendo as imagens do BDC '
                                            f'({done} de {len(fut)} arquivos)...')
                    QApplication.processEvents()
                    time.sleep(0.05)
                for k, f in fut.items():
                    try:
                        res[k] = f.result()
                    except Exception:
                        res[k] = [(None, 0)] * len(grupo)
            dates = [date(int(it[0][:4]), int(it[0][5:7]), int(it[0][8:10])) for it in items]
            for j, (s, key, _) in enumerate(grupo):
                values = {}
                for a in attrs:
                    vals = []
                    for i in range(len(items)):
                        v = res.get((i, a), [(None, 0)] * len(grupo))[j][0]
                        vals.append(v if v is not None and -1.0 <= v <= 1.0 else None)
                    values[a] = vals
                if any(v is not None for vs in values.values() for v in vs):
                    self._cache[key] = (dates, values)
                    self._from_images += 1

    # ------------------------------------------------------------------ selection
    def _refresh_list(self):
        checked = {self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())
                   if self.list.item(i).checkState() == Qt.CheckState.Checked}
        first = self.list.count() == 0
        attr = (self.wanted_attributes() or [self.attribute()])[0]
        self.list.blockSignals(True)
        self.list.clear()
        for s in self._samples:
            vals = self._series.get(s['id'], (None, {}))[1].get(attr, [])
            n = sum(v is not None for v in vals)
            prefix = '▶ ' if s['id'] == self._focus else '● '
            it = QListWidgetItem(f'{prefix}{s["id"]} · {s["label"]} ({n} obs.)')
            it.setData(Qt.ItemDataRole.UserRole, s['id'])
            it.setForeground(QColor(s['color'] if QColor(s['color']).lightness() < 235 else '#888888'))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if first or s['id'] in checked or s['id'] == self._focus
                             else Qt.CheckState.Unchecked)
            self.list.addItem(it)
            if s['id'] == self._focus:
                it.setSelected(True)
        self.list.blockSignals(False)

    def _on_item_clicked(self, item):
        sid = item.data(Qt.ItemDataRole.UserRole)
        self.set_focus(None if sid == self._focus else sid)

    def set_focus(self, sample_id):
        """Shows only this sample (None: every checked sample)."""
        self._focus = sample_id
        self.btn_show_all.setEnabled(sample_id is not None)
        self._refresh_list()
        self.redraw()
        self._redraw_spectral()
        if sample_id is not None and self.on_focus is not None:
            s = next((x for x in self._samples if x['id'] == sample_id), None)
            if s is not None:
                self.on_focus(s)

    def _visible_samples(self):
        if self._focus is not None:
            return [s for s in self._samples if s['id'] == self._focus]
        checked = {self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())
                   if self.list.item(i).checkState() == Qt.CheckState.Checked}
        return [s for s in self._samples if s['id'] in checked]

    # ------------------------------------------------------------------ plot
    def redraw(self):
        if self.figure is None:
            return
        wanted = self.wanted_attributes()
        # one attribute and no sample chosen: compare that attribute across the samples
        if len(wanted) != 1 or self._focus is not None or len(self._visible_samples()) < 2:
            return self._redraw_bands()
        self.figure.clear()
        ax = self.figure.add_subplot(111)
        attr = wanted[0]
        label_attr = self.band_checks[attr].text() if attr in self.band_checks else attr
        window, order = self.spin_window.value(), self.spin_order.value()
        if window % 2 == 0:
            window += 1
        sozinha = self._focus is not None
        shown = 0
        for s in self._visible_samples():
            dates, values = self._series.get(s['id'], (None, {}))
            vals = values.get(attr) or []
            if not vals:
                continue
            color = s['color'] if QColor(s['color']).lightness() < 235 else '#888888'
            label = f'{s["id"]} · {s["label"]}'
            if self.chk_raw.isChecked():
                xs = [d for d, v in zip(dates, vals) if v is not None]
                ys = [v for v in vals if v is not None]
                ax.plot(xs, ys, color=color, alpha=0.45 if self.chk_sg.isChecked() else 0.9,
                        linewidth=1.0 if sozinha else 0.8, marker='o',
                        markersize=3.5 if sozinha else 2.5,
                        label=('original' if sozinha else None) if self.chk_sg.isChecked() else label)
            if self.chk_sg.isChecked():
                smooth = savitzky_golay(vals, window, order)
                if smooth is not None:
                    ax.plot(dates, smooth, color=color, linewidth=2.4 if sozinha else 1.8,
                            label=f'Savitzky-Golay ({window}, {order})' if sozinha else label)
            shown += 1
        if self.analysis_date:
            ax.axvline(self.analysis_date, color='#DC2626', linestyle='--', linewidth=1)
            ax.text(self.analysis_date, 0.98, 'data de análise ', color='#DC2626', fontsize=7,
                    va='top', ha='right', transform=ax.get_xaxis_transform())
        if sozinha:
            s = next((x for x in self._samples if x['id'] == self._focus), None)
            if s is not None:
                ax.set_title(f'{s["id"]} · {s["label"]}', fontsize=8, color='#888888')
        ax.set_ylabel(label_attr, fontsize=8)
        if is_index(attr):
            ax.set_ylim(_index_floor(ax), 1.0)
        else:
            ax.set_ylim(bottom=0)
        ax.grid(True, alpha=0.3)
        ax.tick_params(labelsize=7)
        if mdates is not None:
            ax.xaxis.set_major_formatter(mdates.DateFormatter('%m/%Y'))
        if shown:
            ax.legend(fontsize=6, loc='lower left', ncol=1 if sozinha else 2)
        else:
            ax.text(0.5, 0.5, 'Nenhuma série carregada', ha='center', va='center',
                    transform=ax.transAxes, color='#8A93A2', fontsize=9)
        self.figure.autofmt_xdate()
        _theme_axes(self.figure, ax)
        self.canvas.draw_idle()

    def _redraw_bands(self):
        """Several spectral bands of one sample (the one clicked, else the first visible)."""
        self.figure.clear()
        ax = self.figure.add_subplot(111)
        window, order = self.spin_window.value(), self.spin_order.value()
        if window % 2 == 0:
            window += 1
        vis = self._visible_samples()
        s = vis[0] if vis else None
        dates, values = self._series.get(s['id'], (None, {})) if s else (None, {})
        shown = 0
        for k, name in enumerate(self.wanted_attributes()):
            vals = values.get(name) or []
            if not vals or not dates:
                continue
            color = _BAND_COLORS[k % len(_BAND_COLORS)]
            label = self.band_checks[name].text() if name in self.band_checks else name
            if self.chk_raw.isChecked():
                xs = [d for d, v in zip(dates, vals) if v is not None]
                ys = [v for v in vals if v is not None]
                ax.plot(xs, ys, color=color, alpha=0.35 if self.chk_sg.isChecked() else 0.9,
                        linewidth=0.8, marker='o', markersize=2.5,
                        label=None if self.chk_sg.isChecked() else label)
            if self.chk_sg.isChecked():
                smooth = savitzky_golay(vals, window, order)
                if smooth is not None:
                    ax.plot(dates, smooth, color=color, linewidth=1.8, label=label)
            shown += 1
        if self.analysis_date:
            ax.axvline(self.analysis_date, color='#DC2626', linestyle='--', linewidth=1)
            ax.text(self.analysis_date, 0.02, 'data de análise ', color='#DC2626', fontsize=7,
                    va='bottom', ha='right', transform=ax.get_xaxis_transform())
        if s is not None:
            extra = '' if self._focus is not None or len(vis) == 1 else ' (clique numa amostra da lista para trocar)'
            ax.set_title(f'{s["id"]} · {s["label"]}{extra}', fontsize=8, color='#888888')
        com_indice = any(is_index(n) for n in self.wanted_attributes())
        ax.set_ylabel('Reflectância / índice' if com_indice else 'Reflectância', fontsize=8)
        if com_indice:
            ax.set_ylim(_index_floor(ax), 1.0)
        else:
            ax.set_ylim(bottom=0)
        ax.grid(True, alpha=0.3)
        ax.tick_params(labelsize=7)
        if mdates is not None:
            ax.xaxis.set_major_formatter(mdates.DateFormatter('%m/%Y'))
        if shown:
            ax.legend(fontsize=6, loc='upper left', ncol=3)
        else:
            ax.text(0.5, 0.5, 'Carregue amostras e marque as bandas', ha='center', va='center',
                    transform=ax.transAxes, color='#8A93A2', fontsize=9)
        self.figure.autofmt_xdate()
        _theme_axes(self.figure, ax)
        self.canvas.draw_idle()

    def _band_labels(self, ax, xs):
        """
        Band names under the spectral chart, vertical. Close bands (red edge, B08/B8A) are
        spread apart in screen pixels, from the real chart width, and tied to their true
        wavelength by a thin line. Offsets are in points, so they do not depend on the height.
        """
        fig = self.fig_spec
        try:
            fig.tight_layout()
        except Exception:
            pass
        w_px = max(ax.get_position().width * fig.get_figwidth() * fig.dpi, 50.0)
        px_nm = w_px / (2260 - 420)
        nome_px = 6 * 1.3 * fig.dpi / 72 + 2      # a vertical 6 pt name is ~1.3 lines wide
        # positions in pixels from the left of the chart
        alvo = [(x - 420) * px_nm for x in xs]
        pos = []
        for a in alvo:
            pos.append(max(a, pos[-1] + nome_px) if pos else a)
        excesso = pos[-1] - min(alvo[-1], w_px - nome_px / 2)
        if excesso > 0:
            pos = [p - excesso for p in pos]
            for i in range(len(pos) - 1, 0, -1):
                pos[i - 1] = min(pos[i - 1], pos[i] - nome_px)
        pt_por_px = 72 / fig.dpi
        for x, a, p, (b, nm, _) in zip(xs, alvo, pos, SPECTRAL_BANDS):
            dx = (p - a) * pt_por_px
            ax.annotate(f'{b} {nm}', xy=(x, 0), xycoords=('data', 'axes fraction'),
                        xytext=(dx, -4), textcoords='offset points',
                        fontsize=6, ha='center', va='top', rotation=90, annotation_clip=False, gid='banda',
                        arrowprops=None if abs(dx) < 0.5 else
                        dict(arrowstyle='-', color='#999999', linewidth=0.6, shrinkA=0, shrinkB=0))

    def _redraw_spectral(self):
        """Spectral signature: bands on the x axis, one line per visible sample."""
        if getattr(self, 'fig_spec', None) is None:
            return
        self.fig_spec.clear()
        ax = self.fig_spec.add_subplot(111)
        custom = self._spec_bands is not None
        if custom:
            keys = [i for i, _ in self._spec_bands]
            labels = [lb for _, lb in self._spec_bands]
        else:
            keys = [b for b, _, _ in SPECTRAL_BANDS]
            labels = [f'{b}\n{nm}' for b, nm, _ in SPECTRAL_BANDS]
        # BDC: x in nanometres (spacing proportional to the wavelength); user image: band order
        xs = list(range(len(keys))) if custom else [nm for _, nm, _ in SPECTRAL_BANDS]
        shown = 0
        h_amostra, h_idx = [], {i: [] for i in SPECTRAL_INDICES}
        for s in self._visible_samples():
            sp = self._spectra.get(s['id'])
            if not sp:
                continue
            ys = [sp[1].get(k) for k in keys]
            if all(v is None for v in ys):
                continue
            if not custom:
                ys = [v * 100 if v is not None else None for v in ys]   # reflectance in %
            color = s['color'] if QColor(s['color']).lightness() < 235 else '#888888'
            px = [x for x, v in zip(xs, ys) if v is not None]
            py = [v for v in ys if v is not None]
            npx = sp[2] if len(sp) > 2 else 1
            line, = ax.plot(px, py, color=color, linewidth=1.8, marker='o', markersize=3.5,
                            label=f'{s["id"]} · {s["label"]} ({npx} px)')
            h_amostra.append(line)
            if not custom:
                for idx in SPECTRAL_INDICES:
                    v = sp[1].get(idx)
                    txt = f'{v:.2f}'.replace('.', ',') if v is not None else 'sem dado'
                    h_idx[idx].append(Line2D([], [], linestyle='None', marker='s', markersize=7,
                                             markerfacecolor=INDEX_COLORS[idx], markeredgecolor=INDEX_COLORS[idx],
                                             label=f'{idx}: {txt}'))
            shown += 1
        if not custom:
            # 20 m bands shaded, so the two resolutions are told apart
            for x, (_, _, res) in zip(xs, SPECTRAL_BANDS):
                if res == 20:
                    ax.axvspan(x - 15, x + 15, color='#8A93A2', alpha=0.18, linewidth=0)
            ax.set_xlim(420, 2260)
            ax.set_xticks(xs)
            ax.set_xticklabels([])
            ax.tick_params(axis='x', length=3)
            # band names are placed later (_band_labels), once the chart width is known; below
            # them, at fixed distances in points: axis title, then the legend
            ax.set_xlabel('Comprimento de onda (nm)', fontsize=7, labelpad=_BAND_LABEL_PT + 4)
        elif xs:
            passo = max(1, len(xs) // 12)
            ax.set_xticks(xs[::passo])
            ax.set_xticklabels([str(lb)[:14] for lb in labels[::passo]], fontsize=6.5,
                               rotation=0 if not custom or len(xs) <= 6 else 45,
                               ha='center' if not custom or len(xs) <= 6 else 'right')
            ax.set_xlim(-0.5, len(xs) - 0.5)
        if not custom:
            ax.set_ylim(bottom=0)
        ax.set_ylabel('Valor do pixel' if custom else 'Reflectância (%)', fontsize=8)
        ax.tick_params(labelsize=7)
        if custom:
            ax.set_title(self.combo_img.currentText(), fontsize=8, color='#888888')
        elif self.viewed_image:
            ax.set_title(f'Imagem de {_br(self.viewed_image[1])} (faixa cinza = bandas de 20 m)',
                         fontsize=8, color='#888888', wrap=True)   # wraps in a narrow panel
        if not custom:
            if shown:
                # legend below the axis title, at a fixed distance (points) from the chart bottom:
                # samples only (NDVI and NBR are in the boxes)
                desce = ScaledTranslation(0, -(_BAND_LABEL_PT + 3 + 4 + 12) / 72, self.fig_spec.dpi_scale_trans)
                ax.legend(handles=h_amostra, fontsize=6, loc='upper center', bbox_to_anchor=(0.5, 0),
                          bbox_transform=ax.transAxes + desce, ncol=2, frameon=False,
                          handletextpad=0.4, columnspacing=1.2)
            self._band_labels(ax, xs)
        if shown and not custom:
            # NDVI and NBR of each sample in coloured boxes inside the chart (top left). The
            # layout is settled first, so the boxes are sized from the real chart area.
            fig = self.fig_spec
            try:
                fig.tight_layout()
            except Exception:
                pass
            pos = ax.get_position()
            w_ax = max(pos.width * fig.get_figwidth() * fig.dpi, 60.0)
            h_ax = max(pos.height * fig.get_figheight() * fig.dpi, 60.0)
            fs = 7.5
            char_px = fs * 0.62 * fig.dpi / 72          # bold digits/letters, a bit generous
            max_chars = max(int(w_ax * 0.93 / char_px), 14)
            vis = [s for s in self._visible_samples() if self._spectra.get(s['id'])]
            textos = []
            for idx in SPECTRAL_INDICES:
                partes = []
                for s in vis:
                    v = self._spectra[s['id']][1].get(idx)
                    txt = f'{v:.2f}'.replace('.', ',') if v is not None else 's/d'
                    partes.append(txt if len(vis) == 1 else f'{s["id"]}: {txt}')
                # several samples: break the line before it leaves the chart
                linhas, atual = [], f'{idx}: '
                for i, p in enumerate(partes):
                    cand = atual + ('' if i == 0 else '   ') + p
                    if i and len(cand) > max_chars:
                        linhas.append(atual)
                        atual = ' ' * (len(idx) + 2) + p
                    else:
                        atual = cand
                linhas.append(atual)
                textos.append('\n'.join(linhas))
            # free space on top for the boxes, so they never cover the lines
            linha_px = fs * 1.2 * fig.dpi / 72
            pad_px = fs * 0.35 * 2 * fig.dpi / 72 + 4
            if len(vis) == 1:
                caixas_px = linha_px + pad_px
            else:
                caixas_px = sum(t.count('\n') + 1 for t in textos) * linha_px + len(textos) * pad_px
            frac = min((caixas_px + 0.04 * h_ax + 6) / h_ax, 0.75)
            top = max((max(l.get_ydata()) for l in ax.get_lines() if len(l.get_ydata())), default=1.0)
            ax.set_ylim(0, top / (1 - frac))
            prev = None
            for k, (idx, txt) in enumerate(zip(SPECTRAL_INDICES, textos)):
                box = dict(boxstyle='round,pad=0.35', facecolor=INDEX_COLORS[idx], edgecolor='none', alpha=0.95)
                kw = dict(fontsize=fs, fontweight='bold', color='white', ha='left', bbox=box)
                if prev is None:
                    prev = ax.text(0.02, 0.96, txt, transform=ax.transAxes, va='top', **kw)
                elif len(vis) == 1:
                    # one sample: NBR box right next to the NDVI box
                    prev = ax.annotate(txt, xy=(1, 0.5), xycoords=prev, xytext=(8, 0),
                                       textcoords='offset points', va='center', **kw)
                else:
                    # several samples: right below the previous box, whatever its height
                    prev = ax.annotate(txt, xy=(0, 0), xycoords=prev, xytext=(0, -6),
                                       textcoords='offset points', va='top', **kw)
        elif shown:
            ax.legend(fontsize=6, loc='upper center', bbox_to_anchor=(0.5, -0.24 if len(xs) <= 6
                      else -0.38), ncol=2, frameon=False)
        else:
            ax.text(0.5, 0.5, 'Carregue amostras para ver a assinatura espectral', ha='center',
                    va='center', transform=ax.transAxes, color='#8A93A2', fontsize=9)
        _theme_axes(self.fig_spec, ax)
        self.canvas_spec.draw_idle()
