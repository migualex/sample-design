# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha

import os
# QAction lives in QtWidgets on Qt5 and in QtGui on Qt6 (QGIS 4)
try:
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtCore import Qt

from .sampler_tool import SamplerTool
from .sampler_dock import SamplerDock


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
