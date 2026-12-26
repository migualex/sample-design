# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
"""
QGIS plugin entry point (menu/toolbar action, dock) and the sampling map tool.

Sections: sampler_tool, sample_design (merged in 0.8.7).
"""


# ===========================================================================
# sampler_tool
# ===========================================================================

from qgis.core import (
    QgsGeometry, QgsRectangle, QgsCoordinateTransform,
    QgsCoordinateReferenceSystem, QgsProject, Qgis
)
from qgis.gui import QgsMapTool, QgsRubberBand
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor


class SamplerTool(QgsMapTool):

    def __init__(self, canvas, dock):
        super().__init__(canvas)
        self.canvas = canvas
        self.dock   = dock
        self.mode   = 'square'

        self.rubber = QgsRubberBand(canvas, Qgis.GeometryType.Polygon)
        self.rubber.setColor(QColor(255, 100, 100, 100))
        self.rubber.setWidth(2)
        self.rubber.setFillColor(QColor(255, 0, 0, 30))

        self.polygon_points = []
        self.polygon_rubber = QgsRubberBand(canvas, Qgis.GeometryType.Line)
        self.polygon_rubber.setColor(QColor(255, 200, 100, 200))
        self.polygon_rubber.setWidth(2)
        self.polygon_rubber.setFillColor(QColor(255, 200, 100, 30))

    def set_mode(self, mode):
        """'square', 'polygon' or 'point'."""
        self.mode = mode
        self.rubber.reset(Qgis.GeometryType.Polygon)
        self._reset_polygon()

    def _reset_polygon(self):
        self.polygon_points.clear()
        self.polygon_rubber.reset(Qgis.GeometryType.Line)

    def activate(self):
        super().activate()
        self.canvas.setCursor(Qt.CursorShape.CrossCursor)
        self.dock._log('Coleta ativada: clique no mapa.')
        self._reset_polygon()

    def deactivate(self):
        self.rubber.reset(Qgis.GeometryType.Polygon)
        self._reset_polygon()
        super().deactivate()

    def canvasMoveEvent(self, event):
        if self.mode == 'point':
            return
        if self.mode == 'square':
            point = self.toMapCoordinates(event.pixelPoint())
            geom = self._square_geom(point)
            if geom:
                self.rubber.setToGeometry(geom, None)
            else:
                self.rubber.reset(Qgis.GeometryType.Polygon)
        else:
            if self.polygon_points:
                point = self.toMapCoordinates(event.pixelPoint())
                temp_points = self.polygon_points + [point]
                polyline_geom = QgsGeometry.fromPolylineXY(temp_points)
                self.polygon_rubber.setToGeometry(polyline_geom, None)

    def canvasReleaseEvent(self, event):
        if self.mode == 'point':
            if event.button() == Qt.MouseButton.LeftButton:
                point = self.toMapCoordinates(event.pixelPoint())
                self.dock._log(f'Salvando ponto em {point}')
                self.dock.save_sample(QgsGeometry.fromPointXY(point))
            return
        if self.mode == 'square':
            if event.button() == Qt.MouseButton.LeftButton:
                point = self.toMapCoordinates(event.pixelPoint())
                geom = self._square_geom(point)
                if geom is None:
                    self.dock._log('Não foi possível criar a geometria. Verifique o CRS do mapa.')
                    return
                self.dock._log(f'Salvando quadrado em {point}')
                self.dock.save_sample(geom)
        else:
            if event.button() == Qt.MouseButton.LeftButton:
                point = self.toMapCoordinates(event.pixelPoint())
                self.polygon_points.append(point)

                if len(self.polygon_points) >= 2:
                    polyline_geom = QgsGeometry.fromPolylineXY(self.polygon_points)
                    self.polygon_rubber.setToGeometry(polyline_geom, None)

                if len(self.polygon_points) >= 3:
                    polygon_geom = QgsGeometry.fromPolygonXY([self.polygon_points])
                    self.rubber.setToGeometry(polygon_geom, None)
            elif event.button() == Qt.MouseButton.RightButton:
                if len(self.polygon_points) >= 3:

                    polygon_geom = QgsGeometry.fromPolygonXY([self.polygon_points])
                    self.dock._log(f'Salvando polígono com {len(self.polygon_points)} vértices')
                    self.dock.save_sample(polygon_geom)
                else:
                    self.dock._log('O polígono precisa de pelo menos 3 pontos.')
                self._reset_polygon()
                self.rubber.reset(Qgis.GeometryType.Polygon)
                self.polygon_rubber.reset(Qgis.GeometryType.Line)

    def _square_geom(self, point):
        """
        Square of the configured window size in EPSG:4674, centred on the point.
        """
        layer_crs = QgsCoordinateReferenceSystem('EPSG:4674')
        canvas_crs = self.canvas.mapSettings().destinationCrs()

        if canvas_crs != layer_crs:
            try:
                tr = QgsCoordinateTransform(canvas_crs, layer_crs, QgsProject.instance())
                point = tr.transform(point)
            except Exception as e:
                self.dock._log(f'Erro de transformação: {e}')
                return None

        half_side_metres = (self.dock.pixel_size * PIXEL_SIZE_M) / 2.0

        x = point.x()
        y = point.y()
        # a degree of longitude shortens with the latitude: about 5% at 18° S
        m_lon, m_lat = metres_per_degree(y)
        half_dx = half_side_metres / m_lon
        half_dy = half_side_metres / m_lat
        rect = QgsRectangle(x - half_dx, y - half_dy,
                            x + half_dx, y + half_dy)
        return QgsGeometry.fromRect(rect)


# ===========================================================================
# sample_design
# ===========================================================================

import os
# QAction lives in QtWidgets on Qt5 and in QtGui on Qt6 (QGIS 4)
try:
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction
from qgis.PyQt.QtGui import QIcon

from .sampler_dock import SamplerDock, metres_per_degree, PIXEL_SIZE_M


class SampleDesign:

    def __init__(self, iface):
        self.iface     = iface
        self.canvas    = iface.mapCanvas()
        self.plugin_dir = os.path.dirname(__file__)
        self.action    = None
        self.dock      = None
        self.tool      = None
        self.prev_tool = None

    def initGui(self):
        icon_path = os.path.join(self.plugin_dir, 'icons', 'sample_design_icon.png')
        icon = QIcon(icon_path) if os.path.exists(icon_path) else QIcon()

        self.action = QAction(icon, 'Sample Design', self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.setToolTip('Ativar ferramenta de coleta de amostras')
        self.action.triggered.connect(self.toggle_tool)

        # one entry straight in "Complementos" (no submenu with a single item)
        self.iface.pluginMenu().addAction(self.action)
        self.iface.addToolBarIcon(self.action)

    def toggle_tool(self, checked):
        if checked:
            if self.dock is None:
                self.dock = SamplerDock(self.iface, self)
                self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
                self.dock.hide()
                self.tool = SamplerTool(self.canvas, self.dock)

                self.tool.set_mode(self.dock.get_draw_mode())
                self.dock.radio_square.toggled.connect(lambda: self.tool.set_mode(self.dock.get_draw_mode()))
                self.dock.radio_polygon.toggled.connect(lambda: self.tool.set_mode(self.dock.get_draw_mode()))
                self.dock.radio_point.toggled.connect(lambda: self.tool.set_mode(self.dock.get_draw_mode()))

            if self.canvas.mapTool() is not self.tool:
                self.prev_tool = self.canvas.mapTool()
            if self.dock.uses_sampler_tool():
                self.canvas.setMapTool(self.tool)
            self.dock.show()
        else:
            self._restore_tool()
            if self.dock:
                self.dock.hide()

    def _restore_tool(self):
        """The map goes back to the tool used before the plugin (pan when there was none)."""
        if self.prev_tool is not None and self.prev_tool is not self.tool:
            self.canvas.setMapTool(self.prev_tool)
        elif self.canvas.mapTool() is self.tool:
            self.iface.actionPan().trigger()

    def deactivate_tool(self):
        self.action.setChecked(False)
        self._restore_tool()

    def unload(self):
        self.iface.pluginMenu().removeAction(self.action)
        self.iface.removeToolBarIcon(self.action)
        if self.dock:
            try:
                self.dock.unload()  # drops the in-memory images and the ↑/↓/F9 key filter
            except Exception:
                pass
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
