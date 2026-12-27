# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
#
# "Validação" tab: draws the validation points (method of Olofsson, see accuracy.py), shows each
# one on the reference images, records the label given by the analyst and measures the accuracy.
#
# The points live in one GeoPackage. Each label is written to it as soon as it is chosen, so the
# work may stop at any time and go on later ("Continuar"), also on another computer. Files made
# by the R scripts (original_label or sits_label + validation_label) are opened too.
#
# The validation tables of the project's PostgreSQL are opened in the same way ("Pontos do
# banco"): each label goes straight to the table, never over the one written by someone else.
# Each table is worked by one analyst and then audited, like the cells of the collection
# (public.validation_tasks). The tab has its own login and the map scale stays at 1:10.000.

import json
import os
import re
import shutil
import tempfile
import time
from datetime import date, datetime

from qgis.PyQt import sip
from qgis.PyQt.QtCore import (QAbstractTableModel, QMetaType, QModelIndex, QRectF, QSortFilterProxyModel, Qt,
                              QTimer)
from qgis.PyQt.QtGui import QColor, QFont, QFontMetricsF, QIcon, QImage, QKeySequence, QPainter, QPixmap
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSpinBox, QTableView, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)
# QShortcut lives in QtWidgets on Qt5 and in QtGui on Qt6 (QGIS 4)
try:
    from qgis.PyQt.QtGui import QShortcut
except ImportError:
    from qgis.PyQt.QtWidgets import QShortcut
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsField, QgsGeometry, QgsMarkerSymbol,
    QgsPointXY, QgsProject, QgsRuleBasedRenderer, QgsSettings, QgsVectorDataProvider, QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgsVertexMarker

from . import accuracy
from . import accuracy as olo   # Olofsson estimators
from . import workers
from .db_config import VALIDATION_SCALE

_S = 'SampleDesign/validacao/'
_MAP_FILTER = 'Mapa classificado (*.gpkg *.tif *.tiff *.shp);;Todos os arquivos (*)'
_OUT = '(fora da validação)'
_DB = 'banco:'         # prefix of a database table in the last validation opened
_PALETTE = ['#4E79A7', '#F28E2B', '#59A14F', '#E15759', '#76B7B2', '#EDC948', '#B07AA1', '#9C755F',
            '#FF9DA7', '#1B9E77', '#7570B3', '#66A61E', '#A6761D', '#E7298A', '#666666']
_FIXED = {'deforestation': '#E4572E', 'other classes': '#3B8C5A'}


_norm = olo.class_key


def _text(v):
    """Field value as text ('' for NULL)."""
    if v is None or (hasattr(v, 'isNull') and v.isNull()):
        return ''
    s = str(v).strip()
    return '' if s in ('NULL', 'NA') else s


def _num(v, dec=2):
    """Brazilian number format."""
    if v is None:
        return '–'
    return f'{v:,.{dec}f}'.replace(',', '§').replace('.', ',').replace('§', '.')


def _tile_of(text):
    m = re.search(r'(?<!\d)(\d{6})(?!\d)', os.path.basename(text or ''))
    return m.group(1) if m else ''


def _date_of(text):
    """Last date in a file name (end of the period of the map)."""
    out = None
    for y, m, d in re.findall(r'(?<!\d)(20\d\d)-(\d\d)-(\d\d)(?!\d)', os.path.basename(text or '')):
        try:
            out = date(int(y), int(m), int(d))
        except ValueError:
            pass
    return out


# ═══════════════════════════════════════════════════════════════════════
# List of points
# ═══════════════════════════════════════════════════════════════════════
class _Point:
    __slots__ = ('fid', 'original', 'label', 'tile', 'xy')

    def __init__(self, fid, original, label, tile, xy):
        self.fid, self.original, self.label, self.tile, self.xy = fid, original, label, tile, xy


class _Model(QAbstractTableModel):
    HEAD = ('ID', 'Classe do mapa', 'Rótulo')

    def __init__(self, parent=None):
        super().__init__(parent)
        self.points = []
        self.colors = {}

    def set_points(self, points):
        self.beginResetModel()
        self.points = points
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.points)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEAD)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.HEAD[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        p, c = self.points[index.row()], index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return p.fid if c == 0 else p.original if c == 1 else (p.label or 'pendente')
        if role == Qt.ItemDataRole.ForegroundRole and c == 2:
            return QColor('#C2740B' if not p.label else '#16A34A')
        if role == Qt.ItemDataRole.ToolTipRole:
            return f'Ponto {p.fid}\nClasse do mapa: {p.original}\nRótulo: {p.label or "pendente"}'
        return None

    def changed(self, row):
        self.dataChanged.emit(self.index(row, 0), self.index(row, len(self.HEAD) - 1))


class _Filter(QSortFilterProxyModel):
    """Filters by map class, assigned label and interpretation status."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.original = self.label = self.status = None
        self.keep = None       # row just labelled: stays in the list until another one is chosen

    def filterAcceptsRow(self, row, _parent):
        p = self.sourceModel().points[row]
        if row == self.keep:
            return True
        if self.original and p.original != self.original:
            return False
        if self.label and p.label != self.label:
            return False
        if self.status == 'pendente' and p.label:
            return False
        if self.status == 'interpretado' and not p.label:
            return False
        return not (self.status == 'diferente' and (not p.label or _norm(p.label) == _norm(p.original)))


# ═══════════════════════════════════════════════════════════════════════
# Dialog: classified map + sampling design
# ═══════════════════════════════════════════════════════════════════════
class DesignDialog(QDialog):
    """
    mode 'amostra': reads the map, shows the design and draws the points (self.result_path).
    mode 'areas'  : reads only the areas of the classes, for points drawn elsewhere (self.meta).
    """

    def __init__(self, parent=None, mode='amostra', vtype=None, file_classes=None):
        super().__init__(parent)
        self.mode, self.file_classes = mode, list(file_classes or [])
        self.map = None
        self.meta = self.result_path = None
        self._rows, self._n = [], 0
        self._say = ''
        self._filling = False
        self._tmp = tempfile.mkdtemp(prefix='sample_design_val_')
        self.setWindowTitle('Gerar pontos de validação (Olofsson)' if mode == 'amostra'
                            else 'Mapa classificado dos pontos')
        self.resize(760, 680 if mode == 'amostra' else 480)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        lay.addLayout(form)

        self.combo_type = QComboBox()
        for k, n in olo.TYPE_NAMES.items():
            self.combo_type.addItem(n, k)
        if vtype:
            self.combo_type.setCurrentIndex(self.combo_type.findData(vtype))
        self._type_chosen = bool(vtype)      # chosen by the user: the file name does not change it
        self.combo_type.activated.connect(lambda *_: setattr(self, '_type_chosen', True))
        form.addRow('Tipo de validação', self.combo_type)

        self.edit_map, row = self._file_row(self._choose_map)
        self.edit_map.setPlaceholderText('polígonos (.gpkg, .shp) ou raster (.tif) do mapa classificado')
        form.addRow('Mapa classificado', row)
        self.combo_field = QComboBox()
        self.combo_field.setEnabled(False)
        self.combo_field.activated.connect(lambda _=0: self._read_map())
        form.addRow('Campo da classe', self.combo_field)
        self.edit_mask, row = self._file_row(self._choose_mask, clear=True)
        self.edit_mask.setToolTip('Só na validação do Prodes, na estratificação: a área fora da máscara não entra '
                                  'em Deforestation nem em Other Classes. Polígonos: vale a área dentro deles. '
                                  'Raster (contra-máscara): vale onde o valor é diferente de 0.')
        self.edit_mask.setPlaceholderText('opcional: estratifica só dentro desta área')
        self._mask_label, self._mask_row = QLabel('Contra-máscara'), row
        form.addRow(self._mask_label, row)
        self.edit_prodes, row = self._file_row(self._choose_prodes, clear=True)
        self.edit_prodes.setPlaceholderText('opcional: calcula a % de Prodes em cada polígono sorteado')
        if mode == 'amostra':
            form.addRow('Prodes de referência', row)

        self.combo_type.currentIndexChanged.connect(self._type_changed)
        self._show_mask()

        self.tbl_classes = QTableWidget(0, 4)
        self.tbl_classes.setHorizontalHeaderLabels(['Valor', 'Classe do mapa', 'Área (ha)', 'Classe na validação'])
        self.tbl_classes.verticalHeader().setVisible(False)
        self.tbl_classes.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tbl_classes.setColumnWidth(3, 240)
        self.tbl_classes.itemChanged.connect(self._class_renamed)
        lay.addWidget(self.tbl_classes, 2)

        self.box_design = QWidget()
        bl = QVBoxLayout(self.box_design)
        bl.setContentsMargins(0, 0, 0, 0)
        par = QHBoxLayout()
        self.spin_err = self._dspin(0.001, 0.2, 0.001, 3)
        self.spin_rare = self._dspin(0.0, 0.5, 0.005, 3)
        self.spin_over = self._dspin(1.0, 3.0, 0.1, 2)
        self.spin_seed = QSpinBox()
        self.spin_seed.setRange(0, 999999)
        self.spin_seed.setSpecialValueText('aleatória')
        self.spin_seed.setToolTip('Com uma semente, o mesmo mapa e os mesmos parâmetros dão sempre os mesmos pontos.')
        self.combo_alloc = QComboBox()
        for text, w, tip in (
                ('Erro padrão', self.spin_err, 'Erro padrão esperado da acurácia global.'),
                ('Classe rara até', self.spin_rare, 'Proporção da área abaixo da qual a classe é rara e recebe '
                                                   'um número fixo de pontos.'),
                ('Alocação', self.combo_alloc, 'alloc_100: 100 pontos por classe rara e o resto proporcional à área. '
                                               'equal: igual para todas. alloc_prop: tudo proporcional.'),
                ('Sobreamostra', self.spin_over, '1,2 = 20% de pontos a mais (overhead).'),
                ('Semente', self.spin_seed, None)):
            c = QVBoxLayout()
            c.addWidget(QLabel(text))
            c.addWidget(w)
            if tip:
                w.setToolTip(tip)
            par.addLayout(c)
        bl.addLayout(par)
        self.tbl_design = QTableWidget(0, 5)
        self.tbl_design.setHorizontalHeaderLabels(['Classe', '% da área', 'Acurácia esperada', 'Pontos',
                                                   'Com sobreamostra'])
        self.tbl_design.verticalHeader().setVisible(False)
        self.tbl_design.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_design.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_design.itemChanged.connect(self._ua_edited)
        bl.addWidget(self.tbl_design)
        lay.addWidget(self.box_design, 2)
        self.box_design.setVisible(mode == 'amostra')

        self.lbl = QLabel('Escolha o mapa classificado.')
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.btn_ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.btn_ok.setText('Gerar pontos' if mode == 'amostra' else 'Usar este mapa')
        self.btn_ok.setEnabled(False)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Cancelar')
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)

        self._ua = {}
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(lambda: self._say and self.lbl.setText(self._say))
        self._load_defaults()
        for w in (self.spin_err, self.spin_rare, self.spin_over):
            w.valueChanged.connect(self._compute)
        self.combo_alloc.currentIndexChanged.connect(self._compute)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _dspin(lo, hi, step, dec):
        s = QDoubleSpinBox()
        s.setDecimals(dec)
        s.setRange(lo, hi)
        s.setSingleStep(step)
        return s

    @staticmethod
    def _file_row(slot, clear=False):
        e = QLineEdit()
        e.setReadOnly(True)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(e, 1)
        b = QPushButton('Escolher')
        b.setAutoDefault(False)
        b.clicked.connect(lambda: slot())
        h.addWidget(b)
        if clear:
            x = QPushButton('Limpar')
            x.setAutoDefault(False)
            x.clicked.connect(lambda: slot(True))
            h.addWidget(x)
        return e, row

    @staticmethod
    def _folder():
        return QgsSettings().value(_S + 'pasta', '') or ''

    def vtype(self):
        return self.combo_type.currentData()

    def paths(self):
        return [p for p in (self.edit_map.property('paths') or [])]

    def done(self, r):
        self.map = None
        shutil.rmtree(self._tmp, ignore_errors=True)
        super().done(r)

    # ------------------------------------------------------------------ files
    def _choose_map(self):
        paths, _ = QFileDialog.getOpenFileNames(self, 'Mapa classificado (um ou mais tiles)', self._folder(), _MAP_FILTER)
        if paths:
            self.set_map(paths)

    def set_map(self, paths):
        QgsSettings().setValue(_S + 'pasta', os.path.dirname(paths[0]))
        self.edit_map.setText('; '.join(os.path.basename(p) for p in paths))
        self.edit_map.setToolTip('\n'.join(paths))
        self.edit_map.setProperty('paths', list(paths))
        guess = olo.guess_type(paths[0])
        if guess and not self._type_chosen:
            self.combo_type.setCurrentIndex(self.combo_type.findData(guess))
        self.combo_field.clear()
        vec = olo.is_vector(paths[0])
        self.combo_field.setEnabled(vec)
        if vec:
            try:
                fields, best = workers.call_wait(olo.vector_fields, paths[0], pool='gdal')
            except Exception as e:
                self.lbl.setText(f'Não foi possível abrir o mapa: {e}')
                return
            self.combo_field.addItems(fields)
            self.combo_field.setCurrentText(best or '')
        self._read_map()

    def _choose_mask(self, clear=False):
        p = '' if clear else QFileDialog.getOpenFileName(self, 'Contra-máscara', self._folder(), _MAP_FILTER)[0]
        if clear or p:
            self.edit_mask.setText(p)
            if self.paths():
                self._read_map()

    def _choose_prodes(self, clear=False):
        p = '' if clear else QFileDialog.getOpenFileName(self, 'Polígonos do Prodes', self._folder(),
                                                         'Polígonos (*.gpkg *.shp)')[0]
        if clear or p:
            self.edit_prodes.setText(p)

    def _progress(self, msg):       # called by the worker: only stores the text
        self._say = msg

    def _run(self, fn, *args):
        """One step in the background, with its progress in the label."""
        self._say = ''
        self._timer.start()
        self.setEnabled(False)
        try:
            return workers.call_wait(fn, *args, pool='gdal')
        finally:
            self._timer.stop()
            self.setEnabled(True)

    def _read_map(self):
        self.map = None
        self.btn_ok.setEnabled(False)
        self.lbl.setText('Lendo o mapa')
        try:
            self.map = self._run(olo.open_map, self.paths(), self.combo_field.currentText() or None, self._tmp,
                                 self.mask(), self._progress)
        except Exception as e:
            self.tbl_classes.setRowCount(0)
            self.tbl_design.setRowCount(0)
            self.lbl.setText(f'Não foi possível ler o mapa: {e}')
            return
        for c in self.map.pixels:
            self.map.names.setdefault(c, f'Classe {c}')
        self._fill_classes()

    # ------------------------------------------------------------------ classes
    def mask(self):
        """The mask only enters the stratification of the Prodes validation, never the full map."""
        return (self.edit_mask.text() or None) if self.vtype() == olo.DESMAT else None

    def _show_mask(self):
        for w in (self._mask_label, self._mask_row):
            w.setVisible(self.vtype() == olo.DESMAT)

    def _type_changed(self):
        self._load_defaults()
        self._show_mask()
        if self.map is not None and self.edit_mask.text():
            self._read_map()          # the mask applies (Prodes) or not (full map): other areas
        elif self.map is not None:
            self._fill_classes()

    def _load_defaults(self):
        d = olo.DEFAULTS[self.vtype()]
        self._filling = True
        self.spin_err.setValue(d['std_err'])
        self.spin_rare.setValue(d['rare'])
        self.spin_over.setValue(d['overhead'])
        self.combo_alloc.clear()
        self.combo_alloc.addItems([f'alloc_{x}' for x in d['options']] + ['alloc_prop', 'equal'])
        self.combo_alloc.setCurrentText(d['alloc'])
        self._filling = False

    def _groups_available(self, name):
        if self.file_classes:        # classes the points already have
            spell = {_norm(c): c for c in self.file_classes}
            other = spell.get(_norm(olo.OTHER))
            g = olo.default_group(name)
            best = spell.get(_norm(name))
            if best is None and _norm(name).startswith('degrada') and 'degradation' in spell:
                best = spell['degradation']
            if best is None and g == olo.DEFORESTATION:
                best = spell.get(_norm(g))
            extra = [] if best or other else [name]
            return self.file_classes + extra + [_OUT], best or other or name
        if self.vtype() == olo.DESMAT:
            return olo.DESMAT_CLASSES + [_OUT], olo.default_group(name)
        return [name, _OUT], name

    def _fill_classes(self):
        m = self.map
        self._filling = True
        self.tbl_classes.setRowCount(0)
        named = all(not n.startswith('Classe ') for n in m.names.values())
        for c in sorted(m.pixels):
            r = self.tbl_classes.rowCount()
            self.tbl_classes.insertRow(r)
            it = QTableWidgetItem(str(c))
            it.setData(Qt.ItemDataRole.UserRole, c)
            ar = QTableWidgetItem(_num(m.area[c] / 1e4))
            ar.setTextAlignment(int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
            nm = QTableWidgetItem(m.names[c])
            for x in (it, ar) + ((nm,) if m.field else ()):
                x.setFlags(x.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl_classes.setItem(r, 0, it)
            self.tbl_classes.setItem(r, 1, nm)
            self.tbl_classes.setItem(r, 2, ar)
            combo = QComboBox()
            opts, best = self._groups_available(m.names[c])
            combo.addItems(opts)
            combo.setCurrentText(best)
            combo.currentIndexChanged.connect(self._compute)
            self.tbl_classes.setCellWidget(r, 3, combo)
        self._filling = False
        self._hint = '' if named else (' O raster não traz o nome das classes: escreva o nome de cada valor na '
                                       'coluna "Classe do mapa".')
        self._compute()

    def _class_renamed(self, item):
        if self._filling or item.column() != 1 or self.map is None:
            return
        c = self.tbl_classes.item(item.row(), 0).data(Qt.ItemDataRole.UserRole)
        name = item.text().strip()
        if not name:
            return
        self.map.names[c] = name
        self._hint = ''
        combo = self.tbl_classes.cellWidget(item.row(), 3)
        opts, best = self._groups_available(name)
        self._filling = True
        combo.clear()
        combo.addItems(opts)
        combo.setCurrentText(best)
        self._filling = False
        self._compute()

    def groups(self):
        """{code of the map: class in the validation, or None when left out}."""
        out = {}
        for r in range(self.tbl_classes.rowCount()):
            g = self.tbl_classes.cellWidget(r, 3).currentText()
            out[self.tbl_classes.item(r, 0).data(Qt.ItemDataRole.UserRole)] = None if g == _OUT else g
        return out

    def areas(self):
        areas = olo.strata_areas(self.map.area, self.groups())
        order = olo.DESMAT_CLASSES if self.vtype() == olo.DESMAT else sorted(areas)
        areas = {c: areas[c] for c in order if c in areas}
        if self.file_classes:            # same spelling of the classes of the points file
            spell = {_norm(c): c for c in self.file_classes}
            areas = {spell.get(_norm(c), c): a for c, a in areas.items()}
        return areas

    # ------------------------------------------------------------------ design
    def _ua_edited(self, item):
        if self._filling or item.column() != 2:
            return
        try:
            v = float(item.text().replace(',', '.'))
            if 0 < v < 1:
                self._ua[self.tbl_design.item(item.row(), 0).text()] = v
        except ValueError:
            pass
        self._compute()

    def _compute(self, *_):
        if self._filling or self.map is None:
            return
        areas = self.areas()
        if self.mode == 'areas':
            missing = [c for c in self.file_classes if c not in areas]
            self.btn_ok.setEnabled(bool(areas))
            self.lbl.setText(f'Área total: {_num(sum(areas.values()) / 1e4)} ha em {len(areas)} classe(s).{self._hint}' +
                             (f'\nAtenção: classes dos pontos que não estão no mapa: {", ".join(missing)}.' if missing else ''))
            return
        if len(areas) < 2:
            self.tbl_design.setRowCount(0)
            self.btn_ok.setEnabled(False)
            self.lbl.setText('É preciso haver ao menos duas classes na validação.')
            return
        ua = {c: self._ua.get(c, olo.expected_ua(c)) for c in areas}
        opts = [int(self.combo_alloc.itemText(i)[6:]) for i in range(self.combo_alloc.count())
                if re.fullmatch(r'alloc_\d+', self.combo_alloc.itemText(i))]
        self._rows, self._n = olo.sampling_design(areas, ua, self.spin_err.value(), self.spin_rare.value(), opts)
        alloc, over = self.combo_alloc.currentText(), self.spin_over.value()
        self._filling = True
        self.tbl_design.setRowCount(len(self._rows))
        right = int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        total = 0
        for r, row in enumerate(self._rows):
            n = olo.with_overhead(max(0, row[alloc]), over)
            total += n
            for c, t in enumerate((row['class'], _num(100 * row['prop'], 3), _num(row['expected_ua']),
                                   str(int(row[alloc])), str(n))):
                it = QTableWidgetItem(t)
                if c:
                    it.setTextAlignment(right)
                if c != 2:
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                else:
                    it.setToolTip('Acurácia do usuário esperada (entre 0 e 1). Clique duas vezes para mudar.')
                self.tbl_design.setItem(r, c, it)
        self._filling = False
        bad = any(row[alloc] < 0 for row in self._rows)
        self.btn_ok.setEnabled(not bad)
        if bad:
            self.lbl.setText(f'A amostra calculada ({self._n}) é menor que os pontos fixos das classes raras. '
                             'Escolha uma alocação menor ou diminua o erro padrão.')
        else:
            self.lbl.setText(f'Tamanho da amostra: {self._n}. Pontos a gerar, com a sobreamostra: {total}.{self._hint}')

    # ------------------------------------------------------------------ finish
    def _base_meta(self):
        g = self.groups()
        colors = {}
        for c, color in self.map.colors.items():
            if g.get(c) and self.vtype() == olo.FULLMAP:
                colors[g[c]] = color
        end = _date_of(self.paths()[0])
        return {'tipo': self.vtype(), 'areas': self.areas(), 'mapa': [os.path.basename(p) for p in self.paths()],
                'campo': self.map.field, 'grupos': {self.map.names[c]: v for c, v in g.items()},
                'mascara': os.path.basename(self.mask()) if self.mask() else None,
                'cores': colors, 'data_imagem': end.isoformat() if end else None}

    def _accept(self):
        if self.map is None:
            return
        self.meta = self._base_meta()
        if self.mode == 'areas':
            self.accept()
            return
        tiles = [_tile_of(p) for p in self.paths()]
        stem = '_'.join([self.vtype()] + (['-'.join(dict.fromkeys(t for t in tiles if t))] if any(tiles) else []) +
                        [f'{date.today():%Y-%m-%d}'])
        path, _ = QFileDialog.getSaveFileName(
            self, 'Salvar pontos de validação',
            os.path.join(self._folder(), f'validation-samples_points_{stem}.gpkg'), 'GeoPackage (*.gpkg)')
        if not path:
            return
        if not path.lower().endswith('.gpkg'):
            path += '.gpkg'
        alloc, over = self.combo_alloc.currentText(), self.spin_over.value()
        seed = self.spin_seed.value() or int.from_bytes(os.urandom(4), 'little') % 999999 + 1
        self.meta.update({'desenho': self._rows, 'n': self._n, 'alocacao': alloc, 'sobreamostra': over,
                          'erro_padrao': self.spin_err.value(), 'classe_rara': self.spin_rare.value(),
                          'semente': seed, 'criado_em': datetime.now().isoformat(timespec='seconds')})
        try:
            n, warn = self._run(self._generate, path, alloc, over, seed, tiles, self.groups(),
                                self.edit_prodes.text() or None)
        except Exception as e:
            QMessageBox.warning(self, 'Gerar pontos', f'Os pontos não foram gerados: {e}')
            return
        self.result_path = path
        self.generated, self.warning = n, warn
        self.accept()

    def _generate(self, path, alloc, over, seed, tiles, groups, prodes):
        """Runs in the worker: selection and files of the reference script."""
        amounts = {r['class']: olo.with_overhead(r[alloc], over) for r in self._rows}
        self._progress('Sorteando os pontos')
        pts = olo.select_points(self.map, groups, amounts, seed)
        self._progress('Salvando os arquivos')
        olo.write_points(path, pts, self.meta, tiles)
        count = {}
        for p in pts:
            count[p[2]] = count.get(p[2], 0) + 1
        folder, name = os.path.split(os.path.splitext(path)[0])
        short = name.replace('validation-samples_points_', '')
        warn = ''
        try:
            olo.write_tables(os.path.join(folder, f'sampling-design_{short}.xlsx'),
                             [('sampling_design',) + olo.design_table(self._rows, alloc, over, count)])
            if self.map.field:
                self._progress('Salvando os polígonos dos pontos sorteados')
                olo.write_polygons(os.path.join(folder, f'validation-samples_polygons_{short}.gpkg'), pts,
                                   self.map.sources, prodes)
        except workers.Cancelled:
            raise
        except Exception as e:      # the points are already saved: the extra files do not stop the work
            warn = f'Os pontos foram salvos, mas um arquivo complementar falhou: {e}'
        return len(pts), warn


# ═══════════════════════════════════════════════════════════════════════
# Accuracy report
# ═══════════════════════════════════════════════════════════════════════
def _blend(a, b, t):
    ca, cb = QColor(a), QColor(b)
    return QColor(*(int(round(x + (y - x) * t)) for x, y in zip(ca.getRgb()[:3], cb.getRgb()[:3])))


def _good_bad(v):
    """Red -> yellow -> green for an accuracy between 0 and 1."""
    if v is None:
        return QColor('#F1F3F5')
    v = min(1.0, max(0.0, v))
    return _blend('#F4A582', '#FFF3B8', v * 2) if v < 0.5 else _blend('#FFF3B8', '#8CCB9B', v * 2 - 1)


def draw_table(title, corner, cols, rows, cells, colors, note='', scale=2.0):
    """Table as an image (same figure on the screen and in the exported .png)."""
    f, fb = QFont('Arial', 9), QFont('Arial', 9)
    fb.setBold(True)
    ft = QFont('Arial', 12)
    ft.setBold(True)
    probe = QImage(8, 8, QImage.Format.Format_RGB32)
    fm, fmb, fmt = (QFontMetricsF(x, probe) for x in (f, fb, ft))
    wrap = [c.replace('_', ' ') for c in cols]
    w0 = max([fmb.horizontalAdvance(r) for r in rows] + [fmb.horizontalAdvance(corner)]) + 20
    wc = [max([fmb.horizontalAdvance(p) for p in wrap[j].split()] + [fm.horizontalAdvance(r[j]) for r in cells]) + 20
          for j in range(len(cols))]
    wc = [max(x, 62) for x in wc]
    head = max(fmb.boundingRect(QRectF(0, 0, wc[j] - 10, 1000), int(Qt.TextFlag.TextWordWrap), wrap[j]).height()
               for j in range(len(cols))) + 12
    hr, top = fm.height() + 12, fmt.height() + 18
    w = max(w0 + sum(wc), fmt.horizontalAdvance(title)) + 24
    nh = fm.boundingRect(QRectF(0, 0, w - 24, 1000), int(Qt.TextFlag.TextWordWrap), note).height() + 14 if note else 0
    h = top + head + hr * len(rows) + nh + 14
    img = QImage(int(w * scale), int(h * scale), QImage.Format.Format_RGB32)
    img.fill(QColor('#FFFFFF'))
    p = QPainter(img)
    p.scale(scale, scale)
    # the fonts are in points: they must not follow the resolution of the image twice
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QColor('#1F2933'))
    p.setFont(ft)
    center = int(Qt.AlignmentFlag.AlignCenter)
    left = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    p.drawText(QRectF(12, 8, w - 24, fmt.height() + 4), left, title)
    p.setFont(fb)
    x, y = 12, top
    p.drawText(QRectF(x + 4, y, w0 - 8, head), left, corner)
    x += w0
    for j in range(len(cols)):
        p.drawText(QRectF(x + 5, y, wc[j] - 10, head), center | int(Qt.TextFlag.TextWordWrap), wrap[j])
        x += wc[j]
    y += head
    for i, r in enumerate(rows):
        p.setPen(QColor('#1F2933'))
        p.setFont(fb)
        p.drawText(QRectF(16, y, w0 - 8, hr), left, r)
        p.setFont(f)
        x = 12 + w0
        for j, t in enumerate(cells[i]):
            box = QRectF(x + 1, y + 1, wc[j] - 2, hr - 2)
            col = colors[i][j]
            p.fillRect(box, col)
            p.setPen(QColor('#FFFFFF') if col.lightness() < 130 else QColor('#1F2933'))
            p.drawText(box, center, t)
            x += wc[j]
        y += hr
    if note:
        p.setPen(QColor('#52606D'))
        p.drawText(QRectF(12, y + 8, w - 24, nh), int(Qt.TextFlag.TextWordWrap), note)
    p.end()
    img.setDevicePixelRatio(scale)
    return img


def accuracy_images(acc):
    """The three figures of the reference script: {file name: image}."""
    cs, m = acc['classes'], acc['matrix']
    names = [c.replace('_', ' ') for c in cs]
    top = max(max(r) for r in m) or 1
    white, gray = QColor('#FFFFFF'), QColor('#F1F3F5')
    one = draw_table('Matriz de confusão', 'Mapa \\ Referência', cs + ['Total'], names,
                     [[str(v) for v in r] + [str(sum(r))] for r in m],
                     [[_blend('#F7FBFF', '#2F7FBC', (v / top) ** 0.5) for v in r] + [gray] for r in m],
                     f'{acc["n"]} pontos interpretados. Linhas: classe do mapa. Colunas: classe dada pelo analista.')
    cols = ('user', 'producer', 'f1')
    two = draw_table(f'Acurácias (global: {_num(acc["overall"], 3)})', 'Classe', ['Usuário', 'Produtor', 'F1-score'],
                     names, [[_num(acc[k][i], 3) for k in cols] for i in range(len(cs))],
                     [[_good_bad(acc[k][i]) for k in cols] for i in range(len(cs))],
                     'Ponderadas pela área de cada classe do mapa (Olofsson et al., 2013).')

    def ha(v):
        return _num(None if v is None else v / 1e4)
    three = draw_table('Áreas (ha)', 'Classe', ['Área mapeada', 'Área ajustada pelo erro', 'Intervalo de confiança (95%)'],
                       names, [[ha(acc['area'][i]), ha(acc['adjusted_area'][i]),
                                '–' if acc['ci_area'][i] is None else '± ' + ha(acc['ci_area'][i])] for i in range(len(cs))],
                       [[white] * 3 for _ in cs])
    return {'confusion-matrix': one, 'metrics': two, 'areas': three}


class AccuracyDialog(QDialog):
    def __init__(self, acc, pending, export, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Acurácia do mapa')
        self.resize(820, 640)
        lay = QVBoxLayout(self)
        warnings = []
        if pending:
            warnings.append(f'Resultado parcial: ainda há {pending} ponto(s) pendente(s), que não entraram na conta.')
        if acc.get('fora'):
            warnings.append('Pontos fora da conta, por não terem classe: ' +
                          ', '.join(f'{c.replace("_", " ")} ({n})' for c, n in acc['fora'].items()) + '.')
        if acc['sem_pontos']:
            warnings.append('Classes do mapa sem nenhum ponto interpretado (entram com acurácia zero na global): ' +
                          ', '.join(acc['sem_pontos']) + '.')
        if warnings:
            w = QLabel('\n'.join(warnings))
            w.setWordWrap(True)
            w.setStyleSheet('color:#B45309; font-weight:600;')
            lay.addWidget(w)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        box = QWidget()
        box.setStyleSheet('background:#FFFFFF;')
        bl = QVBoxLayout(box)
        for img in accuracy_images(acc).values():
            lb = QLabel()
            lb.setPixmap(QPixmap.fromImage(img))
            bl.addWidget(lb)
        bl.addStretch()
        sa.setWidget(box)
        lay.addWidget(sa, 1)
        row = QHBoxLayout()
        row.addStretch()
        b = QPushButton('Exportar resultados')
        b.clicked.connect(lambda: export())
        c = QPushButton('Fechar')
        c.clicked.connect(self.accept)
        row.addWidget(b)
        row.addWidget(c)
        lay.addLayout(row)


_STATE_COLORS = {'livre': '#98A2B3', 'andamento': '#FF0000', 'finalizada': '#22A55A',
                 'auditoria': '#F59E0B', 'auditada': '#6B7280', 'sem': '#98A2B3'}


def layer_state(t):
    """(key, text) of the stage of a validation layer."""
    task = t.task
    if not t.f_label:
        return 'sem', 'Sem coluna de rótulo'
    if task.get('finished_2'):
        return 'auditada', 'Auditada'
    if task.get('analyst_2'):
        return 'auditoria', 'Em auditoria'
    if task.get('finished_1'):
        return 'finalizada', 'Finalizada'
    if task.get('analyst_1'):
        return 'andamento', 'Em andamento'
    return 'livre', 'Livre'


def layer_access(t, user, audit):
    """
    (action, text) of opening a layer: 'edit' (already with the user), 'lock' / 'lock_audit'
    (taken when opened), 'view' (read only) or None (cannot be opened, only copied).
    """
    task = t.task
    if not t.f_label:
        return None, 'A tabela não tem coluna de rótulo. Para rotular, copie para um arquivo.'
    if not t.writable:
        return 'view', 'A sua conta só pode ler esta camada: abre só para visualização.'
    if audit:
        if not task.get('finished_1'):
            return 'view', 'A interpretação desta camada ainda não foi finalizada: abre só para visualização.'
        if task.get('finished_2'):
            return 'view', 'Auditoria finalizada: abre só para visualização.'
        if not task.get('analyst_2'):
            return 'lock_audit', 'Ao abrir, a auditoria desta camada fica com você até ser finalizada.'
        if task['analyst_2'] == user:
            return 'edit', 'A sua auditoria desta camada está em andamento.'
        return 'view', f'Em auditoria por {task["analyst_2"]}: abre só para visualização.'
    if task.get('finished_1'):
        return 'view', 'Camada finalizada: abre só para visualização.'
    if not task.get('analyst_1'):
        return 'lock', 'Ao abrir, a camada fica com você até ser finalizada. Cada rótulo é gravado direto no banco.'
    if task['analyst_1'] == user:
        return 'edit', 'A sua interpretação desta camada está em andamento.'
    return 'view', f'Camada com {task["analyst_1"]}: abre só para visualização.'


def _dot(color, size=12):
    px = QPixmap(size, size)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(px)


def _when(v):
    return v.strftime('%Y-%m-%d %H:%M') if v else '—'


class DatabaseDialog(QDialog):
    """Validation layers of the project with their stage: open one, copy it to a file or free it."""

    _COLS = ['Camada', 'Pontos', 'Interpretados', 'Status', 'Responsável', 'Início', 'Fim',
             'Auditor', 'Início auditoria', 'Fim auditoria']

    def __init__(self, tables, user, audit, release=None, parent=None):
        super().__init__(parent)
        self.tables, self.user, self.audit, self._release = tables, user, audit, release
        self.chosen, self.copy = None, False
        self.setWindowTitle('Camadas de validação' + (' · auditoria' if audit else ''))
        self.resize(1080, 420)
        lay = QVBoxLayout(self)
        self.tbl = QTableWidget(len(tables), len(self._COLS))
        self.tbl.setHorizontalHeaderLabels(self._COLS)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for r in range(len(tables)):
            self._fill(r)
        self.tbl.itemSelectionChanged.connect(self._changed)
        self.tbl.itemDoubleClicked.connect(lambda _: self._finish(False))
        lay.addWidget(self.tbl)
        self.lbl = QLabel('')
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        row = QHBoxLayout()
        self.btn_copy = QPushButton('Copiar para arquivo')
        self.btn_copy.setToolTip('Grava os pontos em um GeoPackage deste computador. Os rótulos novos ficam só nele.')
        self.btn_release = QPushButton('Liberar camada')
        self.btn_release.setToolTip('Administradores: a camada volta a ficar livre. Os rótulos continuam no banco.')
        self.btn_release.setVisible(release is not None)
        self.btn_open = QPushButton('Abrir')
        self.btn_open.setDefault(True)
        close = QPushButton('Cancelar')
        self.btn_copy.clicked.connect(lambda: self._finish(True))
        self.btn_release.clicked.connect(self._free)
        self.btn_open.clicked.connect(lambda: self._finish(False))
        close.clicked.connect(self.reject)
        row.addWidget(self.btn_copy)
        row.addWidget(self.btn_release)
        row.addStretch()
        row.addWidget(close)
        row.addWidget(self.btn_open)
        lay.addLayout(row)
        if tables:
            self.tbl.selectRow(0)
        self._changed()

    def _fill(self, r):
        t = self.tables[r]
        key, state = layer_state(t)
        task = t.task
        auditoria = task.get('analyst_2')
        values = (t.table, str(t.total), str(t.done), state, task.get('analyst_1') or '—',
                  _when(task.get('start_date_1')), _when(task.get('end_date_1')), auditoria or '—',
                  _when(task.get('start_date_2')), _when(task.get('end_date_2')))
        for c, text in enumerate(values):
            it = QTableWidgetItem(text)
            it.setToolTip(t.key if c == 0 else text)
            if c in (1, 2):
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if c == 3:
                it.setIcon(_dot(_STATE_COLORS[key]))
            self.tbl.setItem(r, c, it)

    def _table(self):
        r = self.tbl.currentRow()
        return self.tables[r] if 0 <= r < len(self.tables) else None

    def _changed(self):
        t = self._table()
        action, text = layer_access(t, self.user, self.audit) if t is not None else (None, '')
        self.btn_copy.setEnabled(t is not None)
        self.btn_open.setEnabled(action is not None)
        self.btn_open.setText('Visualizar' if action == 'view' else 'Abrir')
        self.btn_release.setEnabled(t is not None and bool(t.task))
        self.lbl.setText(text)

    def _free(self):
        t = self._table()
        if t is None or QMessageBox.question(
                self, 'Liberar camada', f'Liberar {t.table}? Ela volta a ficar livre para qualquer analista. '
                                        'Os rótulos continuam no banco.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            t.task = self._release(t.key)
        except Exception as e:
            QMessageBox.warning(self, 'Liberar camada', f'Não foi possível liberar a camada: {e}')
            return
        self._fill(self.tbl.currentRow())
        self._changed()

    def _finish(self, copy):
        t = self._table()
        if t is None or not (copy or t.f_label):
            return
        self.chosen, self.copy = t, copy
        self.accept()


# ═══════════════════════════════════════════════════════════════════════
# Tab
# ═══════════════════════════════════════════════════════════════════════
class ValidationPanel(QWidget):
    """
    host (the dock) offers: validation_session() -> (name, project, audit) or None,
    validation_login(), validation_logout(), validation_user(), validation_admin(),
    validation_tables() -> [ValidationTable], validation_task(layer, action) -> task,
    validation_classes() -> [(name, colour)], validation_tile_shown(), validation_load_images(tile),
    validation_closed(), validation_series(sample), _log(text).
    """

    def __init__(self, iface, host, theme, parent=None):
        super().__init__(parent)
        self.iface, self.host, self.t = iface, host, theme
        self.canvas = iface.mapCanvas()
        self.path = self.layer_name = self.layer_id = None
        self.meta, self.classes, self.colors = {}, [], {}
        self.f_original = self.f_label = None
        self.current = -1            # row of the point shown
        self._label_buttons = {}
        self._model_labels = []          # classes of the .rds model: labels chosen in a list
        self._shortcuts = []
        self._images_tried = set()
        self._boxes = {}             # {tile: (xmin, ymin, xmax, ymax)} of the points without tile
        self.db = None               # ValidationTable when the points are in the database
        self.editable = True         # labels may be written (database: the layer is with the user)
        self._access = ''            # why a layer of the database opened read only
        self._mem = {}               # {id in the database: id in the map layer}
        self._mine = set()           # points of the database labelled since it was opened
        self._marker = None
        self._build()
        self._refresh_all()

    # ------------------------------------------------------------------ interface
    def _build(self):
        t = self.t
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 10, 8, 8)
        lay.setSpacing(8)

        def button(text, slot, tip='', css=None):
            b = QPushButton(text)
            b.setStyleSheet(css or t['btn'])
            b.setToolTip(tip)
            b.clicked.connect(lambda: slot())
            return b
        ttl = QLabel('Validação do mapa (Olofsson)')
        ttl.setStyleSheet('font-size:9.5pt; font-weight:700;')
        lay.addWidget(ttl)

        # without a session: only the login
        self.login_box = QWidget()
        ll = QVBoxLayout(self.login_box)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(8)
        hint = QLabel('Entre com o seu usuário para validar as camadas do projeto.')
        hint.setWordWrap(True)
        hint.setStyleSheet(f'color:{t["muted"]}; font-size:8.5pt;')
        ll.addWidget(hint)
        ll.addWidget(button('Entrar', self.host.validation_login, css=t['primary']))
        lay.addWidget(self.login_box)

        self.work = QWidget()
        wl = QVBoxLayout(self.work)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.lbl_session = QLabel('')
        self.lbl_session.setWordWrap(True)
        self.lbl_session.setStyleSheet(f'color:{t["text"]}; font-size:8.5pt; font-weight:600;')
        row.addWidget(self.lbl_session, 1)
        row.addWidget(button('Sair', self.host.validation_logout, css=t['danger']))
        wl.addLayout(row)
        self.btn_db = button('Camadas do banco', self.open_db,
                             'Camadas de validação do projeto no banco de dados, com quem está com cada uma.',
                             t['primary'])
        wl.addWidget(self.btn_db)
        self.btn_new = button('Gerar pontos', self.generate,
                              'Calcula o desenho amostral e sorteia os pontos a partir do mapa classificado.')
        self.btn_open = button('Abrir pontos', self.open_dialog,
                               'Abre um arquivo de pontos de validação, gerado aqui ou pelos scripts em R.')
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.btn_new)
        row.addWidget(self.btn_open)
        wl.addLayout(row)
        self.btn_continue = button('Continuar a última validação', self.resume)
        wl.addWidget(self.btn_continue)
        self.lbl_file = QLabel('')
        self.lbl_file.setWordWrap(True)
        self.lbl_file.setStyleSheet(f'color:{t["muted"]}; font-size:8pt;')
        wl.addWidget(self.lbl_file)

        self.box = QWidget()
        bl = QVBoxLayout(self.box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        wl.addWidget(self.box)
        lay.addWidget(self.work)
        lay.addStretch()

        self.bar = QProgressBar()
        self.bar.setMaximumHeight(16)
        self.bar.setStyleSheet(f'QProgressBar {{ border:1px solid {t["border"]}; border-radius:6px; text-align:center; '
                               f'font-size:8pt; color:{t["text"]}; background:{t["surface"]}; }} '
                               f'QProgressBar::chunk {{ background:{t["accent"]}; border-radius:5px; }}')
        bl.addWidget(self.bar)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)
        self.combo_orig, self.combo_lab, self.combo_status = QComboBox(), QComboBox(), QComboBox()
        for i, (text, c) in enumerate((('Classe do mapa', self.combo_orig), ('Rótulo', self.combo_lab),
                                       ('Situação', self.combo_status))):
            c.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            c.setMinimumContentsLength(6)
            c.currentIndexChanged.connect(self._filter_changed)
            lb = QLabel(text)
            lb.setStyleSheet(f'color:{t["muted"]}; font-size:8pt;')
            grid.addWidget(lb, 0, i)
            grid.addWidget(c, 1, i)
            grid.setColumnStretch(i, 1)
        self.combo_status.blockSignals(True)
        for n, k in (('Todos', None), ('Pendentes', 'pendente'), ('Interpretados', 'interpretado'),
                     ('Rótulo diferente do mapa', 'diferente')):
            self.combo_status.addItem(n, k)
        self.combo_status.blockSignals(False)
        bl.addLayout(grid)

        self.model = _Model(self)
        self.proxy = _Filter(self)
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(22)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setFixedHeight(210)
        self.table.setStyleSheet(
            f'QTableView {{ background:{t["surface"]}; color:{t["text"]}; border:1px solid {t["border"]}; '
            f'gridline-color:{t["border"]}; selection-background-color:{t["accent"]}; selection-color:#FFFFFF; '
            f'font-size:8.5pt; }} QHeaderView::section {{ background:{t["header"]}; color:{t["text"]}; '
            f'border:none; padding:3px; font-size:8pt; font-weight:600; }}')
        self.table.selectionModel().currentRowChanged.connect(self._row_selected)
        bl.addWidget(self.table)
        self.lbl_count = QLabel('')
        self.lbl_count.setStyleSheet(f'color:{t["muted"]}; font-size:8pt;')
        bl.addWidget(self.lbl_count)

        nav = QHBoxLayout()
        nav.setSpacing(6)
        self.btn_prev = button('◀ Anterior', lambda: self.step(-1))
        self.btn_next = button('Próximo ▶', lambda: self.step(1))
        self.btn_pending = button('Pendente', self.next_pending, 'Vai para o próximo ponto sem rótulo.')
        for b in (self.btn_prev, self.btn_next, self.btn_pending):
            b.setStyleSheet(t['btn'].replace('padding: 0 12px', 'padding: 0 4px'))
            nav.addWidget(b)
        bl.addLayout(nav)

        row = QHBoxLayout()
        row.setSpacing(6)
        lb = QLabel('Modelo da classificação')
        lb.setStyleSheet(f'color:{t["muted"]}; font-size:8pt;')
        self.btn_model = button('Escolher .rds', self.choose_model,
                                'Arquivo .rds do modelo usado na classificação (sits): as classes dele '
                                'viram a lista de rótulos.')
        self.btn_model_clear = button('Tirar', lambda: self.set_model(''), 'Volta aos botões de rótulo.')
        row.addWidget(lb, 1)
        row.addWidget(self.btn_model)
        row.addWidget(self.btn_model_clear)
        bl.addLayout(row)
        self.lbl_model = QLabel('nenhum')
        self.lbl_model.setStyleSheet(f'color:{t["text"]}; font-size:8pt;')
        self.lbl_model.setWordWrap(True)
        bl.addWidget(self.lbl_model)

        self.lbl_point = QLabel('')
        self.lbl_point.setWordWrap(True)
        self.lbl_point.setStyleSheet(f'color:{t["text"]}; font-size:9.5pt; font-weight:700;')
        bl.addWidget(self.lbl_point)
        self.labels_box = QVBoxLayout()
        self.labels_box.setSpacing(4)
        bl.addLayout(self.labels_box)
        self.combo_label = QComboBox()
        self.combo_label.setPlaceholderText('Escolha o rótulo')
        self.combo_label.setMinimumHeight(28)
        self.combo_label.setMaxVisibleItems(20)
        self.combo_label.activated.connect(lambda i: self.assign(self.combo_label.itemData(i) or ''))
        self.combo_label.setVisible(False)
        bl.addWidget(self.combo_label)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_clear = button('Limpar rótulo', lambda: self.assign(''), 'O ponto volta a ficar pendente.')
        self.btn_class = button('Outra classe', self.add_class,
                                'Acrescenta aos botões uma classe que não está no mapa.')
        row.addWidget(self.btn_clear)
        row.addWidget(self.btn_class)
        bl.addLayout(row)
        self.chk_auto = QCheckBox('Ir ao próximo pendente depois de rotular')
        self.chk_auto.setChecked(str(QgsSettings().value(_S + 'avancar', 'true')).lower() != 'false')
        self.chk_auto.toggled.connect(lambda v: QgsSettings().setValue(_S + 'avancar', bool(v)))
        bl.addWidget(self.chk_auto)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_images = button('Imagens', lambda: self.load_images(True),
                                 'Carrega de novo as imagens do BDC do tile deste ponto, as mesmas da coleta. '
                                 'As setas ↑ e ↓ alternam os anos.')
        self.btn_series = button('Série', self.show_series, 'Mostra a série temporal e a assinatura espectral do ponto.')
        row.addWidget(self.btn_images)
        row.addWidget(self.btn_series)
        bl.addLayout(row)

        self.btn_finish = button('Finalizar camada', self.finish,
                                 'Entrega a camada: depois disso os rótulos não podem mais ser trocados por você.',
                                 t['primary'])
        bl.addWidget(self.btn_finish)
        self.btn_acc = button('Calcular acurácia', self.show_accuracy,
                              'Matriz de confusão, acurácias e áreas ajustadas pelo método de Olofsson.', t['primary'])
        self.btn_export = button('Exportar resultados', self.export)
        bl.addWidget(self.btn_acc)
        bl.addWidget(self.btn_export)

    def _build_labels(self):
        for b in self._label_buttons.values():
            b.setParent(None)
            b.deleteLater()
        for s in self._shortcuts:
            s.setParent(None)
            s.deleteLater()
        self._label_buttons, self._shortcuts = {}, []
        listed = bool(self._model_labels)
        self.combo_label.setVisible(listed)
        self.combo_label.clear()
        for i, c in enumerate(self.classes):
            key = str(i + 1) if i < 9 else ''
            if key:
                s = QShortcut(QKeySequence(key), self)
                s.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                s.activated.connect(lambda c=c: self.assign(c))
                self._shortcuts.append(s)
            if listed:
                self.combo_label.addItem(f'{key}   {c.replace("_", " ")}' if key else f'     {c.replace("_", " ")}', c)
                self.combo_label.setItemData(i, QColor(self.colors[c]), Qt.ItemDataRole.DecorationRole)
                continue
            b = QPushButton(f'{key}   {c.replace("_", " ")}' if key else f'     {c.replace("_", " ")}')
            b.setCheckable(True)
            col = self.colors[c]
            b.setStyleSheet(
                f'QPushButton {{ text-align:left; padding:0 8px; min-height:26px; border:1.5px solid {self.t["border"]}; '
                f'border-left:8px solid {col}; border-radius:6px; background:{self.t["surface"]}; '
                f'color:{self.t["text"]}; font-size:8.5pt; font-weight:600; }}'
                f'QPushButton:hover {{ border-color:{col}; }}'
                f'QPushButton:checked {{ background:{self.t["accent"]}; color:#FFFFFF; border-color:{col}; }}')
            b.clicked.connect(lambda _=False, c=c: self.assign(c))
            if key:
                b.setToolTip(f'Tecla {key}')
            self.labels_box.addWidget(b)
            self._label_buttons[c] = b

    # ------------------------------------------------------------------ open
    def generate(self):
        dlg = DesignDialog(self)
        if dlg.exec() and dlg.result_path:
            self.host._log(f'{dlg.generated} pontos de validação gerados: {dlg.result_path}')
            if dlg.warning:
                QMessageBox.warning(self, 'Gerar pontos', dlg.warning)
            self.open(dlg.result_path)

    def open_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Pontos de validação', QgsSettings().value(_S + 'pasta', '') or '',
                                              'Pontos (*.gpkg *.shp *.geojson)')
        if path:
            QgsSettings().setValue(_S + 'pasta', os.path.dirname(path))
            self.open(path)

    def open_db(self, key=None):
        """Lists the validation layers of the project; `key` opens one directly."""
        try:
            tables = self.host.validation_tables()
        except Exception as e:
            QMessageBox.warning(self, 'Camadas do banco', f'Não foi possível consultar o banco de dados: {e}')
            return False
        user, audit = self.host.validation_user(), self._audit()
        if key:
            t, copy = next((x for x in tables if x.key == key and x.f_label), None), False
            if t is None:
                QMessageBox.warning(self, 'Camadas do banco', f'A camada {key} não está disponível neste projeto.')
                return False
        else:
            if not tables:
                QMessageBox.information(self, 'Camadas do banco', 'Nenhuma camada de validação disponível neste projeto.')
                return False
            release = (lambda layer: self.host.validation_task(layer, 'release')) if self.host.validation_admin() else None
            dlg = DatabaseDialog(tables, user, audit, release, self)
            if not dlg.exec():
                return False
            t, copy = dlg.chosen, dlg.copy
        try:
            if copy:
                path, _ = QFileDialog.getSaveFileName(
                    self, 'Copiar pontos do banco',
                    os.path.join(QgsSettings().value(_S + 'pasta', '') or '', f'{t.table}.gpkg'), 'GeoPackage (*.gpkg)')
                if not path:
                    return False
                path += '' if path.lower().endswith('.gpkg') else '.gpkg'
                if path == self.path:
                    raise RuntimeError('este arquivo está aberto na validação')
                self._write_copy(path, self._db_points(t), self._db_meta(t.key))
                return self.open(path)
            action, _text = layer_access(t, user, audit)
            if action in ('lock', 'lock_audit'):
                t.task = self.host.validation_task(t.key, action)
                action, _text = layer_access(t, user, audit)
                if action != 'edit':
                    QMessageBox.information(self, 'Camadas do banco', 'Outra pessoa pegou esta camada agora. '
                                                                      'Ela será aberta só para visualização.')
            self._open_db(t, action == 'edit')
        except Exception as e:
            QMessageBox.warning(self, 'Camadas do banco', f'Não foi possível abrir {t.key}: {e}')
            self._refresh_all()
            return False
        finally:
            if t is not self.db:
                t.close()
        return True

    def _audit(self):
        session = self.host.validation_session()
        return bool(session and session[2])

    @staticmethod
    def _db_points(t):
        rows = workers.call_wait(t.load)
        if not rows:
            raise RuntimeError('a camada não tem pontos')
        return [_Point(i, _text(o), _text(lb), _text(tile), QgsPointXY(x, y)) for i, o, lb, tile, x, y in rows]

    @staticmethod
    def _db_meta(key):
        """Data of the validation that the table does not keep (type, areas of the map...)."""
        try:
            return json.loads(QgsSettings().value(_S + 'banco/' + key, '') or '{}')
        except ValueError:
            return {}

    @staticmethod
    def _write_copy(path, points, meta):
        tiles = [p.tile for p in points]
        olo.write_points(path, [(p.xy.x(), p.xy.y(), p.original, i) for i, p in enumerate(points)], meta,
                         tiles, [p.label for p in points], [p.fid for p in points])

    def _open_db(self, t, editable):
        points = self._db_points(t)
        self.close_points()
        self.db, self.path, self.layer_name = t, t.key, 'pontos'
        self.editable = editable and t.writable
        self._access = '' if self.editable else layer_access(t, self.host.validation_user(), self._audit())[1]
        self.f_original, self.f_label = olo.F_ORIGINAL, olo.F_VALIDATION
        self.meta = self._db_meta(t.key)
        self._set_classes(points)
        self.model.set_points(points)
        self._add_layer(self._memory_layer())
        self._opened(_DB + t.key, points)

    def _memory_layer(self):
        """Copy of the points of the database for the map: no password in the project file."""
        lyr = QgsVectorLayer('Point?crs=EPSG:4326&field=id:string&field=original_label:string'
                             '&field=validation_label:string', f'Validação {self.db.table}', 'memory')
        lyr.setCustomProperty('skipMemoryLayersCheck', 1)
        feats = []
        for p in self.model.points:
            f = QgsFeature(lyr.fields())
            f.setGeometry(QgsGeometry.fromPointXY(p.xy))
            f.setAttributes([str(p.fid), p.original, p.label or None])
            feats.append(f)
        lyr.dataProvider().addFeatures(feats)
        self._mem = {f['id']: f.id() for f in lyr.getFeatures()}
        return lyr

    def session_changed(self):
        """Login or logout of the validation: the points are closed with the session."""
        if self.host.validation_session() is None:
            self.close_points()
        self._refresh_all()

    def resume(self):
        p = QgsSettings().value(_S + 'arquivo', '') or ''
        if p.startswith(_DB):
            self.open_db(p[len(_DB):])
            return
        if p and os.path.exists(p):
            self.open(p)

    def open(self, path):
        """Opens the points file and shows the point where the work stopped."""
        try:
            self._open(path)
        except Exception as e:
            QMessageBox.warning(self, 'Abrir pontos', f'Não foi possível abrir os pontos de validação: {e}')
            self._refresh_all()
            return False
        return True

    @staticmethod
    def _points_layer(path):
        """(layer, name) of the points layer that has a class field."""
        from osgeo import gdal, ogr
        ds = gdal.OpenEx(path, gdal.OF_VECTOR)
        for i in range(ds.GetLayerCount()):
            lyr = ds.GetLayer(i)
            if ogr.GT_Flatten(lyr.GetGeomType()) in (ogr.wkbPoint, ogr.wkbMultiPoint, ogr.wkbUnknown):
                return lyr.GetName()
        raise RuntimeError('o arquivo não tem camada de pontos')

    def _open(self, path):
        if not path.lower().endswith('.gpkg'):
            from osgeo import gdal
            gpkg = os.path.splitext(path)[0] + '_validacao.gpkg'
            if not os.path.exists(gpkg):
                gdal.VectorTranslate(gpkg, path, options=gdal.VectorTranslateOptions(format='GPKG'))
            self.host._log(f'Os pontos foram convertidos para GeoPackage: {gpkg}')
            path = gpkg
        name = self._points_layer(path)
        lyr = QgsVectorLayer(f'{path}|layername={name}', 'Pontos de validação', 'ogr')
        if not lyr.isValid():
            raise RuntimeError('camada inválida')
        fields = {f.name().lower(): f.name() for f in lyr.fields()}
        f_orig, f_label = olo.pick_fields(list(fields.values()))
        if f_orig is None:
            raise RuntimeError('falta o campo com a classe do mapa (original_label ou sits_label)')
        pr = lyr.dataProvider()
        need = QgsVectorDataProvider.Capability.ChangeAttributeValues
        if not pr.capabilities() & need:
            raise RuntimeError('o arquivo está protegido contra escrita')
        if f_label is not None and lyr.fields().field(f_label).type() != QMetaType.Type.QString:
            # an empty column written by R may come as logical: it is replaced by a text one
            if any(_text(f[f_label]) for f in lyr.getFeatures()):
                raise RuntimeError(f'o campo "{f_label}" não é de texto')
            pr.deleteAttributes([lyr.fields().indexFromName(f_label)])
            lyr.updateFields()
            f_label = None
        if f_label is None:
            if not pr.addAttributes([QgsField(olo.F_VALIDATION, QMetaType.Type.QString)]):
                raise RuntimeError('não foi possível criar o campo validation_label')
            lyr.updateFields()
            f_label = olo.F_VALIDATION
        tr = QgsCoordinateTransform(lyr.crs(), QgsCoordinateReferenceSystem('EPSG:4326'), QgsProject.instance())
        f_tile = fields.get('tile')
        points = []
        for f in lyr.getFeatures():
            if not f.hasGeometry():
                continue
            g = f.geometry()
            xy = tr.transform(g.asPoint() if not QgsWkbTypes.isMultiType(g.wkbType()) else g.asMultiPoint()[0])
            points.append(_Point(f.id(), _text(f[f_orig]), _text(f[f_label]), _text(f[f_tile]) if f_tile else '', xy))
        if not points:
            raise RuntimeError('o arquivo não tem pontos')

        self.close_points()
        self.path, self.layer_name = path, name
        self.f_original, self.f_label = f_orig, f_label
        self.meta = olo.read_meta(path, name)
        self._set_classes(points)
        self._add_layer(lyr)
        self.model.set_points(points)
        self._opened(path, points)

    def _opened(self, path, points):
        """Shows the points just opened, from where the work stopped."""
        self._images_tried, self._boxes = set(), {}
        self._fill_filters()
        QgsSettings().setValue(_S + 'arquivo', path)
        self._refresh_all()
        last = QgsSettings().value(_S + 'ponto', -1)
        row = next((i for i, p in enumerate(points) if str(p.fid) == str(last)), None) if \
            QgsSettings().value(_S + 'ponto_arquivo', '') == self.path else None
        if row is None:
            row = next((i for i, p in enumerate(points) if not p.label), 0)
        self.select_row(row)

    def _set_classes(self, points):
        orig = list(dict.fromkeys(p.original for p in points if p.original))
        used = list(dict.fromkeys(p.label for p in points if p.label))
        kind = self.meta.get('tipo') or olo.guess_type(self.path)
        if kind is None:
            kind = olo.DESMAT if {_norm(c) for c in orig} <= {_norm(c) for c in olo.DESMAT_CLASSES} else olo.FULLMAP
        self.meta['tipo'] = kind
        base = list(self.meta.get('areas') or {}) or orig
        if kind == olo.DESMAT:       # always both classes, with the spelling of the file
            spell = {_norm(c): c for c in base}
            base = [spell.get(_norm(c), c) for c in olo.DESMAT_CLASSES] + \
                   [c for c in base if _norm(c) not in {_norm(x) for x in olo.DESMAT_CLASSES}]
        else:
            base = sorted(base)
        self._model_labels = list(self.meta.get('classes_modelo') or [])
        if self.db is not None and self.db.options:
            # the column only accepts these values: any other label would be refused
            self.classes = list(self.db.options)
            if self._model_labels:
                model = {_norm(c) for c in self._model_labels}
                self.classes = [c for c in self.classes if _norm(c) in model] or self.classes
        elif self._model_labels:
            known = {}
            for c in self._model_labels + used:      # labels already given stay in the list
                known.setdefault(_norm(c), c)
            self.classes = list(known.values())
        else:
            known = {}
            for c in base + orig + used + list(self.meta.get('classes_extras') or []):
                known.setdefault(_norm(c), c)        # "Other Classes" and "Other_Classes" once
            self.classes = list(known.values())
        self.btn_class.setVisible(self.editable and not self._model_labels
                                  and not (self.db is not None and self.db.options))
        m = self.meta.get('modelo') or ''
        self.lbl_model.setText(os.path.basename(m) or 'nenhum')
        self.lbl_model.setToolTip(m)
        self.btn_model_clear.setVisible(bool(m))
        self._set_colors()
        self._build_labels()

    def choose_model(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Modelo da classificação', QgsSettings().value(_S + 'modelo', '') or
                                              QgsSettings().value(_S + 'pasta', '') or '', 'Modelo do R (*.rds)')
        if path:
            QgsSettings().setValue(_S + 'modelo', os.path.dirname(path))
            self.set_model(path)

    def set_model(self, path):
        """Reads the classes of the .rds model ('' = back to the classes of the map)."""
        if self.path is None:
            return
        labels = []
        if path:
            try:
                labels = accuracy.labels(path)
            except Exception as e:
                QMessageBox.warning(self, 'Modelo', f'Não foi possível ler as classes de {os.path.basename(path)}: {e}')
                return
            if self.db is not None and self.db.options:
                accepted = {_norm(c) for c in self.db.options}
                out = [c for c in labels if _norm(c) not in accepted]
                if len(out) == len(labels):
                    QMessageBox.warning(self, 'Modelo', 'Nenhuma classe do modelo é aceita pela camada do banco.')
                    return
                if out:
                    QMessageBox.information(self, 'Modelo', 'A camada do banco não aceita estas classes do modelo, '
                                                            f'que ficam fora da lista: {", ".join(out)}.')
        self.meta['modelo'], self.meta['classes_modelo'] = path or None, labels or None
        self._save_meta()
        self._set_classes(self.model.points)
        self._show_current()
        if path:
            self.host._log(f'Rótulos do modelo {os.path.basename(path)}: {", ".join(labels)}')

    def _set_colors(self):
        proj = {_norm(n): c for n, c in self.host.validation_classes()}
        saved = self.meta.get('cores') or {}
        self.colors = {}
        for i, c in enumerate(self.classes):
            self.colors[c] = saved.get(c) or _FIXED.get(_norm(c)) or proj.get(_norm(c)) or _PALETTE[i % len(_PALETTE)]

    def add_class(self):
        options = sorted({n for n, _ in self.host.validation_classes()} - set(self.classes)) or ['']
        name, ok = QInputDialog.getItem(self, 'Outra classe', 'Classe de referência que não está no mapa:', options, 0, True)
        name = (name or '').strip()
        if not ok or not name or name in self.classes:
            return
        self.classes.append(name)
        self.meta['classes_extras'] = (self.meta.get('classes_extras') or []) + [name]
        self._save_meta()
        self._set_colors()
        self._build_labels()
        self._show_current()

    def _save_meta(self):
        if self.db is not None:
            QgsSettings().setValue(_S + 'banco/' + self.path, json.dumps(self.meta, ensure_ascii=False))
            return
        try:
            olo.write_meta(self.path, self.meta, self.layer_name)
        except Exception as e:
            self.host._log(f'Aviso: os dados da validação não foram gravados no arquivo ({e}).')

    # ------------------------------------------------------------------ layer
    def _add_layer(self, lyr):
        def rule(label, expr, fill, line):
            s = QgsMarkerSymbol.createSimple({'name': 'circle', 'color': fill, 'outline_color': line,
                                              'outline_width': '0.5', 'size': '2.6'})
            return QgsRuleBasedRenderer.Rule(s, 0, 0, expr, label)
        root = QgsRuleBasedRenderer.Rule(None)
        fld = '"' + self.f_label.replace('"', '""') + '"'
        root.appendChild(rule('Pendente', f"coalesce({fld}, '') IN ('', 'NA')", '255,255,255,60', '#F59E0B'))
        root.appendChild(rule('Interpretado', f"coalesce({fld}, '') NOT IN ('', 'NA')", '22,163,74,90', '#16A34A'))
        lyr.setRenderer(QgsRuleBasedRenderer(root))
        prj = QgsProject.instance()
        prj.addMapLayer(lyr, False)
        prj.layerTreeRoot().insertLayer(0, lyr)
        self.layer_id = lyr.id()

    def layer(self):
        """Points layer; opened again if it left the project (workspace restored, logout...)."""
        if not self.path:
            return None
        lyr = QgsProject.instance().mapLayer(self.layer_id or '')
        if (lyr is None or sip.isdeleted(lyr)) and self.db is not None:
            lyr = self._memory_layer()
            self._add_layer(lyr)
        elif lyr is None or sip.isdeleted(lyr):
            lyr = QgsVectorLayer(f'{self.path}|layername={self.layer_name}', 'Pontos de validação', 'ogr')
            if not lyr.isValid():
                return None
            self._add_layer(lyr)
        return lyr

    def close_points(self):
        """Closes the current validation (everything is already saved)."""
        if self.layer_id and QgsProject.instance().mapLayer(self.layer_id) is not None:
            self.canvas.stopRendering()
            QgsProject.instance().removeMapLayer(self.layer_id)
        if self.db is not None:
            self.db.close()
            self.db, self._mem, self._mine = None, {}, set()
        if self.path:
            self.host.validation_closed()
        self.path = self.layer_id = self.layer_name = None
        self.editable, self._access = True, ''
        self.current = -1
        self._hide_marker()
        self.model.set_points([])

    def unload(self):
        self.close_points()

    # ------------------------------------------------------------------ list, filters
    def _fill_filters(self):
        for combo, values in ((self.combo_orig, sorted({p.original for p in self.model.points if p.original})),
                              (self.combo_lab, sorted({p.label for p in self.model.points if p.label}))):
            cur = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem('Todas' if combo is self.combo_orig else 'Todos', None)
            for v in values:
                combo.addItem(v.replace('_', ' '), v)
            combo.setCurrentIndex(max(0, combo.findData(cur) if cur else 0))
            combo.blockSignals(False)
        self._apply_filter()

    def _apply_filter(self):
        self.proxy.original = self.combo_orig.currentData()
        self.proxy.label = self.combo_lab.currentData()
        self.proxy.status = self.combo_status.currentData()
        self.proxy.invalidateFilter()
        self._counts()

    def _filter_changed(self, *_):
        self.proxy.keep = None
        self._apply_filter()
        if self.path and self.proxy.rowCount() and not self.proxy.mapFromSource(self.model.index(self.current, 0)).isValid():
            self.select_row(self.proxy.mapToSource(self.proxy.index(0, 0)).row())

    def _counts(self):
        total = len(self.model.points)
        done = sum(1 for p in self.model.points if p.label)
        self.bar.setMaximum(max(1, total))
        self.bar.setValue(done)
        self.bar.setFormat(f'{done} de {total} interpretados ({100 * done // max(1, total)}%)')
        self.lbl_count.setText(f'{self.proxy.rowCount()} ponto(s) na lista · {total - done} pendente(s) no total')

    def _refresh_all(self):
        session = self.host.validation_session()
        self.login_box.setVisible(session is None)
        self.work.setVisible(session is not None)
        if session is None:
            return
        name, project, audit = session
        self.lbl_session.setText(f'{name}\n{project}' + (' · auditoria' if audit else ''))
        is_open = bool(self.path)
        self.box.setVisible(is_open)
        last = QgsSettings().value(_S + 'arquivo', '') or ''
        if last.startswith(_DB):
            can_continue, last = True, last[len(_DB):]
        else:
            can_continue = bool(last) and os.path.exists(last)
        self.btn_continue.setVisible(not is_open and can_continue)
        self.btn_continue.setToolTip(last)
        if is_open:
            kind = 'todas as classes do mapa' if self.meta.get('tipo') == olo.FULLMAP else 'desmatamento Prodes'
            salvo = 'Cada rótulo é salvo na hora.' if self.db is None else \
                'Cada rótulo é salvo na hora no banco de dados.' if self.editable else self._access
            self.lbl_file.setText(f'{os.path.basename(self.path)}\nValidação: {kind}. {salvo}')
            self.lbl_file.setToolTip(self.path)
            self.btn_finish.setVisible(self.db is not None and self.editable)
            self.btn_finish.setText('Finalizar auditoria' if audit else 'Finalizar camada')
            self._counts()
        else:
            self.lbl_file.setText('Abra uma camada de validação do banco, gere os pontos a partir do mapa '
                                  'classificado ou abra um arquivo de pontos.')

    def select_row(self, row):
        """Selects a point (row of the complete list)."""
        if not 0 <= row < len(self.model.points):
            return
        idx = self.proxy.mapFromSource(self.model.index(row, 0))
        if not idx.isValid():       # hidden by the filters: shown anyway
            self.proxy.keep = row
            self.proxy.invalidateFilter()
            idx = self.proxy.mapFromSource(self.model.index(row, 0))
        if self.table.currentIndex().row() == idx.row() and self.current == row:
            self._show_current()
        else:
            self.table.setCurrentIndex(idx)
        self.table.scrollTo(idx)

    def _row_selected(self, cur, _old=None):
        if not cur.isValid():
            return
        row = self.proxy.mapToSource(cur).row()
        if row == self.current or not 0 <= row < len(self.model.points):
            return
        self.current = row
        if self.proxy.keep is not None and self.proxy.keep != row:
            self.proxy.keep = None
            # outside the signal: the list is being read by the view now
            QTimer.singleShot(0, self._apply_filter)
        s = QgsSettings()
        s.setValue(_S + 'ponto', self.model.points[row].fid)
        s.setValue(_S + 'ponto_arquivo', self.path)
        self._show_current()
        self._go_to_point()

    def step(self, delta):
        idx = self.table.currentIndex()
        r = (idx.row() if idx.isValid() else -1) + delta
        if 0 <= r < self.proxy.rowCount():
            self.table.setCurrentIndex(self.proxy.index(r, idx.column() if idx.isValid() else 0))
            self.table.scrollTo(self.proxy.index(r, 0))

    def next_pending(self):
        """Next point without label after the current one, in the order and filters of the list."""
        n = self.proxy.rowCount()
        here = self.table.currentIndex().row()
        for k in range(1, n + 1):
            r = (here + k) % n
            row = self.proxy.mapToSource(self.proxy.index(r, 0)).row()
            if not self.model.points[row].label:
                self.select_row(row)
                return True
        self.iface.messageBar().pushMessage('Sample Design', 'Não há mais pontos pendentes nesta lista.', duration=4)
        return False

    def point(self):
        return self.model.points[self.current] if 0 <= self.current < len(self.model.points) else None

    def _show_current(self):
        p = self.point()
        self.lbl_point.setText('' if p is None else
                               f'Ponto {p.fid} · mapa: {p.original.replace("_", " ")}' +
                               (f'\nRótulo: {p.label.replace("_", " ")}' if p.label else '\nPendente: escolha a classe'))
        for c, b in self._label_buttons.items():
            b.setChecked(p is not None and bool(p.label) and _norm(p.label) == _norm(c))
            b.setEnabled(self.editable)
        if self._model_labels:
            idx = next((i for i, c in enumerate(self.classes) if p is not None and p.label
                        and _norm(p.label) == _norm(c)), -1)
            self.combo_label.setCurrentIndex(idx)
            self.combo_label.setEnabled(p is not None and self.editable)
        self.btn_clear.setEnabled(p is not None and bool(p.label) and self.editable)

    def _go_to_point(self):
        p = self.point()
        if p is None:
            return
        self._auto_images(p)
        xy = QgsCoordinateTransform(QgsCoordinateReferenceSystem('EPSG:4326'), self.canvas.mapSettings().destinationCrs(),
                                    QgsProject.instance()).transform(p.xy)
        self.canvas.setCenter(xy)
        if abs(self.canvas.scale() - VALIDATION_SCALE) > 1:
            self.canvas.zoomScale(VALIDATION_SCALE)
        else:
            self.canvas.refresh()
        if self._marker is None:
            self._marker = QgsVertexMarker(self.canvas)
            # hollow square, larger than the pixel: the point itself stays visible
            self._marker.setIconType(QgsVertexMarker.IconType.ICON_BOX)
            self._marker.setIconSize(26)
            self._marker.setPenWidth(3)
            self._marker.setColor(QColor('#FF00C8'))
        self._marker.setCenter(QgsPointXY(xy))
        self._marker.show()

    def _hide_marker(self):
        if self._marker is not None and not sip.isdeleted(self._marker):
            self.canvas.scene().removeItem(self._marker)
        self._marker = None

    # ------------------------------------------------------------------ label
    def assign(self, label):
        """Writes the label ('' = pending again) to the file at once."""
        p = self.point()
        if p is None:
            return
        row = self.current
        if self.db is not None and p.label and _norm(label) == _norm(p.label):
            label = p.label          # same class with another spelling: nothing to write
        if label != p.label:
            if not self.editable:
                self._show_current()
                return
            if self.db is not None and p.label and p.fid not in self._mine and not self._audit():
                # work already in the database: a key pressed by mistake must not change it
                action_text = f'trocar por "{label.replace("_", " ")}"' if label else 'apagar'
                if QMessageBox.question(
                        self, 'Validação', f'O ponto {p.fid} já está no banco como "{p.label.replace("_", " ")}". '
                                           f'Deseja {action_text}?',
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    self._show_current()
                    return
            lyr = self.layer()
            ok = False
            if self.db is not None:
                if not self._assign_db(p, label, lyr):
                    return
                ok = True
            elif lyr is not None:
                names = {f.name().lower(): i for i, f in enumerate(lyr.fields())}
                vals = {names[self.f_label.lower()]: label or None}
                # analyst and date, when the file has these fields (files made by the plugin)
                if olo.F_ANALYST in names:
                    vals[names[olo.F_ANALYST]] = (self.host.validation_user() or None) if label else None
                if olo.F_DATE in names:
                    vals[names[olo.F_DATE]] = datetime.now().isoformat(timespec='seconds') if label else None
                ok = lyr.dataProvider().changeAttributeValues({p.fid: vals})
            if not ok:
                self._show_current()
                QMessageBox.warning(self, 'Validação', 'O rótulo não foi salvo: o arquivo não aceitou a gravação. '
                                                       'Confira se ele está aberto em outro programa.')
                return
            p.label = label
            self.proxy.keep = row      # stays visible even if the filter would hide it now
            self.model.changed(row)
            lyr.triggerRepaint()
            self._refill_labels()
        self._show_current()
        if label and self.chk_auto.isChecked():
            self.next_pending()

    def _assign_db(self, p, label, lyr):
        """Label written to the table. False: not written (message shown)."""
        try:
            now = _text(workers.call_wait(self.db.save, p.fid, p.label, label))
        except Exception as e:
            self._show_current()
            QMessageBox.warning(self, 'Validação', f'O rótulo não foi salvo no banco: {e}')
            return False
        if lyr is not None:
            lyr.dataProvider().changeAttributeValues({self._mem.get(str(p.fid), -1): {2: now or None}})
        if now == label:
            self._mine.add(p.fid)
            return True
        p.label = now
        self.model.changed(self.model.points.index(p))
        if lyr is not None:
            lyr.triggerRepaint()
        self._refill_labels()
        self._show_current()
        QMessageBox.information(
            self, 'Validação', f'Outra pessoa já mudou este ponto no banco: o rótulo agora é "{now or "pendente"}". '
                               'O seu não foi gravado. Escolha de novo se quiser trocar.')
        return False

    def _refill_labels(self):
        """New values in the "Rótulo" filter, without changing the selection."""
        vals = {p.label for p in self.model.points if p.label}
        if vals != {self.combo_lab.itemData(i) for i in range(1, self.combo_lab.count())}:
            self._fill_filters()
        else:
            self._counts()

    def finish(self):
        """Hands over the layer of the database: interpretation or audit finished."""
        if self.db is None or not self.editable:
            return
        audit = self._audit()
        pend = sum(1 for p in self.model.points if not p.label)
        if pend:
            QMessageBox.information(self, 'Finalizar', f'Ainda há {pend} ponto(s) pendente(s). '
                                                       'Rotule todos antes de finalizar.')
            return
        stage_label = 'a auditoria de' if audit else ''
        if QMessageBox.question(
                self, 'Finalizar', f'Finalizar {stage_label} {self.db.table}? Depois disso você não pode mais trocar '
                                   'os rótulos desta camada.'.replace('  ', ' '),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.task = self.host.validation_task(self.db.key, 'finish_audit' if audit else 'finish')
        except Exception as e:
            QMessageBox.warning(self, 'Finalizar', f'Não foi possível finalizar a camada: {e}')
            return
        if not self.db.task.get('finished_2' if audit else 'finished_1'):
            QMessageBox.warning(self, 'Finalizar', 'A camada não foi finalizada: ela não está mais com você.')
        self.host._log(f'Validação: {self.db.key} finalizada' + (' (auditoria).' if audit else '.'))
        self.editable = False
        self._access = layer_access(self.db, self.host.validation_user(), audit)[1]
        self.btn_class.setVisible(False)
        self._refresh_all()
        self._show_current()

    # ------------------------------------------------------------------ images and series
    def _image_date(self):
        d = self.meta.get('data_imagem')
        return date.fromisoformat(d) if d else _date_of(self.path)

    def _auto_images(self, p):
        """Loads the images of the tile of the point if the map shows another one."""
        shown = self.host.validation_tile_shown()
        tile = self._tile(p, shown)
        # images that failed to load, or that the user removed, are not loaded again by themselves
        if tile and tile != shown and (shown or tile not in self._images_tried):
            self._images_tried.add(tile)
            self.load_images()

    def _tile(self, p, shown=''):
        """Tile of a point, asked to the BDC when neither the point nor the file name says it."""
        tile = p.tile or _tile_of(self.path)
        if tile:
            return tile
        for t, (x0, y0, x1, y1) in sorted(self._boxes.items(), key=lambda kv: kv[0] != shown):
            if x0 <= p.xy.x() <= x1 and y0 <= p.xy.y() <= y1:
                return t
        from .images import cube_items
        ref = self._image_date() or date(date.today().year - 1, 7, 28)
        try:
            items = workers.call_wait(cube_items, p.xy.x(), p.xy.y(), ref, ref)
        except Exception as e:
            self.host._log(f'Aviso: o tile do ponto não foi encontrado ({e}).')
            return ''
        if not items:
            return ''
        p.tile = tile = items[0][1]
        if items[0][2]:
            self._boxes[tile] = tuple(items[0][2][:4])
        return tile

    def load_images(self, asked=False):
        p = self.point()
        if p is None:
            return
        if asked and not p.tile:
            self._boxes = {}         # the boxes of neighbour tiles overlap: asks the BDC again
        tile = self._tile(p)
        if not tile:
            QMessageBox.information(self, 'Imagens', 'Não foi possível descobrir o tile deste ponto no BDC.')
            return
        self.host.validation_load_images(tile)
        if asked:
            self._go_to_point()

    def show_series(self):
        p = self.point()
        if p is None:
            return
        name = p.label or p.original
        self.host.validation_series({
            'id': f'ponto {p.fid}', 'label': name.replace('_', ' '), 'color': self.colors.get(name, '#4E79A7'),
            'geom': QgsGeometry.fromPointXY(QgsPointXY(p.xy)), 'crs': QgsCoordinateReferenceSystem('EPSG:4326'),
            'layer_id': self.layer_id, 'fid': p.fid if self.db is None else self._mem.get(str(p.fid))})

    # ------------------------------------------------------------------ accuracy, export
    def _accuracy(self, ask=True):
        pairs, excluded = [], {}
        map_classes = {_norm(p.original) for p in self.model.points}
        for p in self.model.points:
            if p.label and p.original:
                if _norm(p.label) in olo.NOT_CLASS and _norm(p.label) not in map_classes:
                    excluded[p.label] = excluded.get(p.label, 0) + 1
                else:
                    pairs.append((p.original, p.label))
        if not pairs:
            if ask:
                QMessageBox.information(self, 'Acurácia', 'Nenhum ponto foi interpretado ainda.')
            return None
        if not self.meta.get('areas') and ask:
            QMessageBox.information(
                self, 'Acurácia', 'O método de Olofsson pondera cada classe pela sua área no mapa. Escolha a seguir o '
                                  'mapa classificado que deu origem a estes pontos (só é preciso uma vez).')
            dlg = DesignDialog(self, 'areas', self.meta.get('tipo'), sorted({p.original for p in self.model.points}))
            if not dlg.exec() or not dlg.meta:
                return None
            self.meta.update(dlg.meta)
            self._save_meta()
        if not self.meta.get('areas'):
            return None
        acc = olo.accuracy(pairs, self.meta['areas'])
        acc['fora'] = excluded
        return acc

    def show_accuracy(self):
        acc = self._accuracy()
        if acc is not None:
            AccuracyDialog(acc, sum(1 for p in self.model.points if not p.label), self.export, self).exec()

    def export(self):
        folder = QFileDialog.getExistingDirectory(self, 'Pasta dos resultados',
                                                  os.path.dirname(self.path) or QgsSettings().value(_S + 'pasta', '') or '')
        if not folder:
            return
        try:
            files = self.export_to(folder)
        except Exception as e:
            QMessageBox.warning(self, 'Exportar', f'A exportação falhou: {e}')
            return
        self.host._log(f'Validação exportada em {folder}: {", ".join(files)}')
        QMessageBox.information(self, 'Exportar', f'{len(files)} arquivo(s) salvos em {folder}:\n\n' + '\n'.join(files))

    def export_to(self, folder):
        """Points (.gpkg), tables (.xlsx) and figures (.png). Returns the file names."""
        from osgeo import gdal
        name = self.db.table if self.db is not None else os.path.splitext(os.path.basename(self.path))[0]
        stem = f'{name}_{time.strftime("%Y-%m-%d_%Hh%Mm%S")}'
        pts = os.path.join(folder, f'{stem}.gpkg')
        if self.db is not None:
            self._write_copy(pts, self.model.points, self.meta)
        else:
            gdal.VectorTranslate(pts, self.path, options=gdal.VectorTranslateOptions(format='GPKG', layers=[self.layer_name]))
        files = [pts]
        sheets = [('pontos', ['id', 'original_label', 'validation_label', 'tile', 'longitude', 'latitude'],
                   [[p.fid, p.original, p.label or None, p.tile or None, p.xy.x(), p.xy.y()] for p in self.model.points])]
        acc = self._accuracy(ask=False)
        if acc is not None:
            sheets = olo.accuracy_tables(acc) + sheets
            for k, img in accuracy_images(acc).items():
                f = os.path.join(folder, f'{stem}_{k}.png')
                if not img.save(f):
                    raise RuntimeError(f'não foi possível gravar {f}')
                files.append(f)
        files += olo.write_tables(os.path.join(folder, f'{stem}.xlsx'), sheets)
        return [os.path.basename(f) for f in files]
