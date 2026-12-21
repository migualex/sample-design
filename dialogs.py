# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
"""
Dialogs: login and class management.

Sections: login_dialog, class_manager_dialog (merged in 0.8.7).
"""


# ===========================================================================
# login_dialog
# ===========================================================================

import os

from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QComboBox, QFrame,
    QStackedWidget, QWidget, QMessageBox, QCheckBox,
    QApplication
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QPixmap, QPalette

from .db_config import API_PROJECTS, PROJETOS_POR_BIOMA
try:
    from .db_config import API_ADMINS
except ImportError:
    API_ADMINS = []
from .db_manager import DBManager


def _detect_dark_theme():
    try:
        app = QApplication.instance()
        if app is None:
            return False
        return app.palette().color(QPalette.ColorRole.Window).lightness() < 128
    except Exception:
        return False

_DARK_THEME = _detect_dark_theme()

if _DARK_THEME:
    C_BG      = '#2B2B2B'
    C_SURFACE = '#363636'
    C_TEXT    = '#E8E8E8'
    C_MUTED   = '#A8A8A8'
    C_BORDER  = '#4A4A4A'
else:
    C_BG      = '#FAFBFC'
    C_SURFACE = '#FFFFFF'
    C_TEXT    = '#2D3142'
    C_MUTED   = '#8A93A2'
    C_BORDER  = '#E8ECF0'

C_FOCUS   = '#7EB8D4'
C_BTN_PRI = '#7EB8D4'
C_BTN_SEC = '#9BBFA8'
C_ERR     = '#D97070'
C_LINK    = '#5B9BBF'


def _field_css():
    return f"""
        QLineEdit, QComboBox {{
            background: {C_SURFACE};
            border: 1.5px solid {C_BORDER};
            border-radius: 7px;
            padding: 7px 12px;
            color: {C_TEXT};
            font-size: 9.5pt;
        }}
        QLineEdit:focus, QComboBox:focus  {{ border-color: {C_FOCUS}; }}
        QLineEdit:hover, QComboBox:hover  {{ border-color: #C5CDD8; }}
        QComboBox::drop-down {{ border: none; width: 20px; }}
    """


def _pill(color, txt='#FFFFFF'):
    return f"""
        QPushButton {{
            background: {color}; color: {txt};
            border: none; border-radius: 7px;
            font-size: 9.5pt; font-weight: 600;
            padding: 8px 16px;
        }}
        QPushButton:hover   {{ background: {color}CC; }}
        QPushButton:pressed {{ background: {color}99; }}
    """


class LoginDialog(QDialog):

    def __init__(self, db: DBManager, parent=None, api_only=False, vs_api=None, subtitle='Coleta de Amostras'):
        super().__init__(parent)
        self.db           = db
        self.api_only     = api_only  # PostgreSQL unreachable → Pantanal VS (API) only
        self.vs_api       = vs_api
        self._subtitle    = subtitle
        self.user_info    = None
        self.biome        = None
        self.project_type = None
        self.audit_mode   = False

        self.setWindowTitle('Sample Design')
        self.setMinimumWidth(360)
        self.setMaximumWidth(400)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setStyleSheet(f"""
            QDialog  {{ background: {C_BG}; }}
            QWidget  {{ background: {C_BG}; color: {C_TEXT};
                        font-family: 'Segoe UI', 'Inter', sans-serif; }}
            QLabel   {{ background: transparent; }}
            QCheckBox {{ color: {C_TEXT}; font-size: 9pt; }}
            {_field_css()}
        """)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 30, 32, 26)
        root.setSpacing(0)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)

        plugin_dir = os.path.dirname(os.path.abspath(__file__))
        icon_path  = os.path.join(plugin_dir, 'icons', 'sample_design_icon.png')
        if os.path.exists(icon_path):
            ico_lbl = QLabel()
            px = QPixmap(icon_path).scaled(36, 36, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            ico_lbl.setPixmap(px)
            ico_lbl.setFixedSize(36, 36)
            hdr.addWidget(ico_lbl)

        col = QVBoxLayout()
        col.setSpacing(1)
        t1 = QLabel('Sample Design')
        t1.setStyleSheet(f'font-size: 15pt; font-weight: 700; color: {C_TEXT}; letter-spacing: -0.4px;')
        t2 = QLabel(self._subtitle)
        t2.setStyleSheet(f'font-size: 8.5pt; color: {C_MUTED};')
        col.addWidget(t1)
        col.addWidget(t2)
        hdr.addLayout(col)
        hdr.addStretch()
        root.addLayout(hdr)

        root.addSpacing(22)
        root.addWidget(self._sep())
        root.addSpacing(18)

        self.stack = QStackedWidget()
        self.stack.setStyleSheet('QStackedWidget { background: transparent; }')
        self.stack.addWidget(self._page_login())
        self.stack.addWidget(self._page_register())
        root.addWidget(self.stack)
        if self.api_only:
            self._apply_api_only_mode()

    def _apply_api_only_mode(self):
        """No PostgreSQL: only the API projects (Pantanal VS, Amazônia NF) are offered."""
        self.combo_bioma.blockSignals(True)
        self.combo_bioma.clear()
        self.combo_bioma.addItems(sorted({b for b, _ in API_PROJECTS}))
        self.combo_bioma.blockSignals(False)
        self._update_projetos()
        self.edit_pass.setPlaceholderText('não verificada no modo API')
        self.btn_criar_conta.setVisible(False)
        self.lbl_sem_acesso.setVisible(False)
        self.lbl_err.setStyleSheet(f'color: {C_MUTED}; font-size: 8pt;')
        self.lbl_err.setText('PostgreSQL indisponível. Entrando pela API.')

    def _page_login(self):
        pg  = QWidget()
        lay = QVBoxLayout(pg)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        lay.addWidget(self._lbl('Usuário'))
        self.edit_user = QLineEdit()
        self.edit_user.setPlaceholderText('nome de usuário')
        self.edit_user.setMinimumHeight(36)
        lay.addWidget(self.edit_user)

        lay.addWidget(self._lbl('Senha'))
        self.edit_pass = QLineEdit()
        self.edit_pass.setPlaceholderText('••••••••')
        self.edit_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_pass.setMinimumHeight(36)
        self.edit_pass.returnPressed.connect(self._do_login)
        lay.addWidget(self.edit_pass)

        lay.addWidget(self._lbl('Bioma'))
        self.combo_bioma = QComboBox()
        self.combo_bioma.setMinimumHeight(36)
        self.combo_bioma.addItems(['Amazônia', 'Pantanal'])
        self.combo_bioma.currentIndexChanged.connect(self._on_biome_changed)
        lay.addWidget(self.combo_bioma)

        lay.addWidget(self._lbl('Projeto'))
        self.combo_projeto = QComboBox()
        self.combo_projeto.setMinimumHeight(36)
        self._update_projetos()
        lay.addWidget(self.combo_projeto)

        lay.addSpacing(6)

        self.chk_audit = QCheckBox('Entrar como auditor')
        self.chk_audit.setCursor(Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.chk_audit)
        lbl_audit_hint = QLabel('Só para contas com permissão de auditoria.')
        lbl_audit_hint.setStyleSheet(f'color:{C_MUTED}; font-size:7.5pt;')
        lbl_audit_hint.setWordWrap(True)
        lay.addWidget(lbl_audit_hint)

        lay.addSpacing(8)

        self.lbl_err = QLabel('')
        self.lbl_err.setStyleSheet(f'color: {C_ERR}; font-size: 8pt;')
        self.lbl_err.setWordWrap(True)
        lay.addWidget(self.lbl_err)

        lay.addSpacing(4)
        btn = QPushButton('Entrar')
        btn.setMinimumHeight(38)
        btn.setStyleSheet(_pill(C_BTN_PRI))
        btn.clicked.connect(self._do_login)
        lay.addWidget(btn)

        lay.addSpacing(16)
        lay.addWidget(self._sep())
        lay.addSpacing(12)

        row = QHBoxLayout()
        self.lbl_sem_acesso = self._small('Ainda não tem acesso?')
        row.addWidget(self.lbl_sem_acesso)
        btn2 = QPushButton('Criar conta')
        self.btn_criar_conta = btn2
        btn2.setFlat(True)
        btn2.setCursor(Qt.CursorShape.PointingHandCursor)
        btn2.setStyleSheet(
            f'color:{C_LINK}; font-weight:600; font-size:8.5pt;'
            f'border:none; background:transparent; padding:0;'
        )
        btn2.clicked.connect(lambda: self.stack.setCurrentIndex(1))
        row.addWidget(btn2)
        row.addStretch()
        lay.addLayout(row)
        return pg

    def _update_projetos(self):
        """Fills the project combo for the selected biome."""
        bioma = self.combo_bioma.currentText()
        self.combo_projeto.blockSignals(True)
        self.combo_projeto.clear()
        projetos = PROJETOS_POR_BIOMA.get(bioma, [])
        if self.api_only:
            projetos = [p for p in projetos if (bioma, p) in API_PROJECTS]
        self.combo_projeto.addItems(projetos)
        self.combo_projeto.blockSignals(False)

    def _on_biome_changed(self, idx):
        self._update_projetos()

    def _page_register(self):
        pg  = QWidget()
        lay = QVBoxLayout(pg)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        t = QLabel('Criar conta')
        t.setStyleSheet(f'font-size: 11pt; font-weight: 700; color: {C_TEXT};')
        lay.addWidget(t)
        lay.addSpacing(4)

        for attr, label, hint in [
            ('edit_reg_nome', 'Nome completo',  'Ana Lima'),
            ('edit_reg_user', 'Usuário',        'ana.lima  (sem espaços)'),
            ('edit_reg_pass', 'Senha',          'mínimo 6 caracteres'),
            ('edit_reg_pass2','Confirmar senha','••••••••'),
        ]:
            lay.addWidget(self._lbl(label))
            field = QLineEdit()
            field.setPlaceholderText(hint)
            field.setMinimumHeight(36)
            if 'pass' in attr:
                field.setEchoMode(QLineEdit.EchoMode.Password)
            setattr(self, attr, field)
            lay.addWidget(field)
            if attr != 'edit_reg_pass2':
                lay.addSpacing(2)

        lay.addSpacing(2)
        lay.addWidget(self._lbl('Bioma principal'))
        self.combo_reg_bioma = QComboBox()
        self.combo_reg_bioma.setMinimumHeight(36)
        self.combo_reg_bioma.addItems(['Amazônia', 'Pantanal'])
        lay.addWidget(self.combo_reg_bioma)

        lay.addSpacing(6)
        self.lbl_reg_err = QLabel('')
        self.lbl_reg_err.setStyleSheet(f'color:{C_ERR}; font-size:8pt;')
        self.lbl_reg_err.setWordWrap(True)
        lay.addWidget(self.lbl_reg_err)

        btn = QPushButton('Criar conta')
        btn.setMinimumHeight(38)
        btn.setStyleSheet(_pill(C_BTN_SEC))
        btn.clicked.connect(self._do_register)
        lay.addWidget(btn)

        lay.addSpacing(14)
        lay.addWidget(self._sep())
        lay.addSpacing(10)

        row = QHBoxLayout()
        btn2 = QPushButton('← Voltar')
        btn2.setFlat(True)
        btn2.setCursor(Qt.CursorShape.PointingHandCursor)
        btn2.setStyleSheet(
            f'color:{C_LINK}; font-weight:600; font-size:8.5pt;'
            f'border:none; background:transparent; padding:0;'
        )
        btn2.clicked.connect(lambda: self.stack.setCurrentIndex(0))
        row.addWidget(btn2)
        row.addStretch()
        lay.addLayout(row)
        return pg

    def _do_login(self):
        user  = self.edit_user.text().strip()
        pwd   = self.edit_pass.text()
        bioma = self.combo_bioma.currentText()
        projeto = self.combo_projeto.currentText()

        if self.api_only:
            self._do_login_api_only(user, bioma, projeto)
            return
        if not user or not pwd:
            self.lbl_err.setText('Preencha usuário e senha.')
            return
        self.lbl_err.setText('Verificando')
        ok, result = self.db.authenticate(user, pwd)
        if not ok:
            self.lbl_err.setText(f'✗  {result}')
            return
        self.user_info = result
        self.biome     = bioma
        self.project_type = projeto
        self.audit_mode = bool(self.chk_audit.isChecked() and result.get('is_auditor', False))
        self.accept()

    def _do_login_api_only(self, user, bioma, projeto):
        self.lbl_err.setStyleSheet(f'color: {C_ERR}; font-size: 8pt;')
        if not user:
            self.lbl_err.setText('Preencha o usuário.')
            return
        if ' ' in user:
            self.lbl_err.setText('Usuário não pode ter espaços.')
            return
        if self.vs_api is not None:
            ok, msg = self.vs_api.ping()
            if not ok:
                self.lbl_err.setText(f'✗  {msg}')
                return
        audit = self.chk_audit.isChecked()
        client = getattr(self.vs_api, 'client', None)
        if client is not None and client.api_key:
            # each user works only with his own access key
            who = client.whoami()
            if not who:
                self.lbl_err.setText('✗  A API não confirmou o dono da chave. Atualize a API.')
                return
            if who[0].strip().lower() != user.strip().lower():
                self.lbl_err.setText(f'✗  Esta chave é de "{who[0]}". Use o seu usuário e a sua própria chave.')
                return
            if audit and who[1] != 'admin':
                self.lbl_err.setText('✗  Sua chave não tem permissão de auditor.')
                return
        self.user_info = {
            'username': user, 'nome_completo': user,
            'is_admin': user in API_ADMINS,  # no PostgreSQL: db_config.API_ADMINS
            'is_auditor': audit, 'auth_local': True,
        }
        self.biome        = bioma
        self.project_type = projeto
        self.audit_mode   = audit
        self.accept()

    def _do_register(self):
        nome  = self.edit_reg_nome.text().strip()
        user  = self.edit_reg_user.text().strip()
        pwd   = self.edit_reg_pass.text()
        pwd2  = self.edit_reg_pass2.text()
        bioma = self.combo_reg_bioma.currentText()
        is_auditor = False
        self.lbl_reg_err.setText('')

        if not all([nome, user, pwd, pwd2]):
            self.lbl_reg_err.setText('Preencha todos os campos.')
            return
        if ' ' in user:
            self.lbl_reg_err.setText('Usuário não pode ter espaços.')
            return
        if len(pwd) < 6:
            self.lbl_reg_err.setText('Senha deve ter ao menos 6 caracteres.')
            return
        if pwd != pwd2:
            self.lbl_reg_err.setText('As senhas não coincidem.')
            return

        self.lbl_reg_err.setText('Criando')
        ok, msg = self.db.register_user(user, nome, pwd, bioma)
        if not ok:
            self.lbl_reg_err.setText(f'✗  {msg}')
            return

        QMessageBox.information(self, 'Sample Design', f'Bem-vindo(a), {nome}!')
        self.edit_user.setText(user)
        self.edit_pass.clear()
        self.stack.setCurrentIndex(0)

    def _lbl(self, text):
        l = QLabel(text)
        l.setStyleSheet(
            f'color:{C_MUTED}; font-size:8pt; font-weight:600;'
            f'letter-spacing:0.3px; margin-bottom:2px;'
        )
        return l

    def _small(self, text):
        l = QLabel(text)
        l.setStyleSheet(f'color:{C_MUTED}; font-size:8.5pt;')
        return l

    def _sep(self):
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet(f'color:{C_BORDER}; max-height:1px;')
        return line

# ===========================================================================
# class_manager_dialog
# ===========================================================================

from qgis.PyQt.QtCore import Qt, QSize
from qgis.PyQt.QtGui import QColor, QPalette
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QApplication, QColorDialog, QDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from .db_manager import sanitize_text as _to_code   # same rule used for the "label" codes


def _dark_theme():
    app = QApplication.instance()
    return bool(app) and app.palette().color(QPalette.ColorRole.Window).lightness() < 128


# same palette as the dock (sampler_dock.py)
if _dark_theme():
    C_BG, C_SURFACE, C_BORDER, C_TEXT, C_MUTED = '#2B2B2B', '#363636', '#4A4A4A', '#E8E8E8', '#A8A8A8'
    C_SELECT = '#3A4A57'
    C_DISABLED_BG, C_DISABLED_TXT = '#3A3A3A', '#7A7A7A'
    C_BTN_HOVER = '#5B6B7A'
else:
    C_BG, C_SURFACE, C_BORDER, C_TEXT, C_MUTED = '#FAFBFC', '#FFFFFF', '#E8ECF0', '#2D3142', '#8A93A2'
    C_SELECT = '#EAF4FA'
    C_DISABLED_BG, C_DISABLED_TXT = '#E2E8F0', '#A0AEC0'
    C_BTN_HOVER = '#2D3142'
C_STEEL = '#7EB8D4'
C_ROSE = '#D4908A'

_BTN_OUTLINE = f"""
    QPushButton {{
        background: {C_SURFACE}; color: {C_TEXT}; border: 1.5px solid {C_BORDER};
        border-radius: 7px; font-size: 8.5pt; font-weight: 600; padding: 0 12px; min-height: 30px;
    }}
    QPushButton:hover {{ background: {C_BTN_HOVER}; color: #FFFFFF; border-color: {C_BTN_HOVER}; }}
    QPushButton:disabled {{ background: transparent; color: #B8C0CC; border-color: {C_BORDER}; }}
"""


def _pill_small(bg):
    return f"""
        QPushButton {{
            background: {bg}; color: #FFFFFF; border: none; border-radius: 7px;
            font-size: 9pt; font-weight: 600; padding: 0 18px; min-height: 32px;
        }}
        QPushButton:hover {{ background: {bg}CC; }}
        QPushButton:pressed {{ background: {bg}99; }}
        QPushButton:disabled {{ background: {C_DISABLED_BG}; color: {C_DISABLED_TXT}; }}
    """


def _swatch_css(color, size=14):
    return (f'background:{color}; border:1px solid rgba(0,0,0,60); border-radius:{size // 4}px;'
            f'min-width:{size}px; max-width:{size}px; min-height:{size}px; max-height:{size}px;')


class _ClassRow(QWidget):
    """List row: colour swatch, class name and its code."""

    def __init__(self, code, label, color, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(10)
        sw = QLabel()
        sw.setStyleSheet(_swatch_css(color))
        name = QLabel(label)
        name.setStyleSheet(f'color:{C_TEXT}; font-size:9pt; background:transparent;')
        cod = QLabel(code)
        cod.setStyleSheet(f'color:{C_MUTED}; font-size:7.5pt; font-family:Consolas,monospace;'
                          'background:transparent;')
        lay.addWidget(sw)
        lay.addWidget(name, 1)
        lay.addWidget(cod)


class ClassManagerDialog(QDialog):
    """
    Edits the class list of a project. save_fn(classes) -> (ok, message) stores it
    (API or PostgreSQL); the dialog only closes when the save succeeds.
    """

    def __init__(self, classes, save_fn=None, parent=None, subtitle=None):
        super().__init__(parent)
        self.setWindowTitle('Gerenciar Classes')
        self.setMinimumSize(580, 560)
        self.save_fn = save_fn
        self._subtitle = subtitle
        self._classes = [list(c) for c in classes]
        self._new_color = '#888888'
        self._build_ui()
        self._refresh_list()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        self.setStyleSheet(f"""
            QDialog {{ background:{C_BG}; }}
            QWidget {{ color:{C_TEXT}; font-family:'Segoe UI','Inter',sans-serif; font-size:9pt; }}
            QLabel {{ background:transparent; }}
            QListWidget {{ background:{C_SURFACE}; border:1px solid {C_BORDER}; border-radius:8px;
                           padding:4px; outline:0; }}
            QListWidget::item {{ border-radius:6px; margin:1px 0; }}
            QListWidget::item:hover {{ background:{C_SELECT}; }}
            QListWidget::item:selected {{ background:{C_SELECT}; border:1px solid {C_STEEL}; }}
            QLineEdit {{ background:{C_SURFACE}; border:1.5px solid {C_BORDER}; border-radius:7px;
                         padding:6px 10px; font-size:9pt; }}
            QLineEdit:focus {{ border-color:{C_STEEL}; }}
            QFrame#card {{ background:{C_SURFACE}; border:1px solid {C_BORDER}; border-radius:8px; }}
        """)
        main = QVBoxLayout(self)
        main.setContentsMargins(20, 18, 20, 16)
        main.setSpacing(10)

        ttl = QLabel('Classes do projeto')
        ttl.setStyleSheet('font-size:13pt; font-weight:700;')
        main.addWidget(ttl)
        sub = QLabel(self._subtitle or (
            'Adicione, remova, reordene ou mude a cor das classes. Vale para todos os usuários do projeto.'))
        sub.setWordWrap(True)
        sub.setStyleSheet(f'color:{C_MUTED}; font-size:8pt;')
        main.addWidget(sub)

        self.list_widget = QListWidget()
        self.list_widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list_widget.itemSelectionChanged.connect(self._on_sel)
        self.list_widget.itemDoubleClicked.connect(lambda _: self._change_color())
        main.addWidget(self.list_widget, 1)

        act = QHBoxLayout()
        act.setSpacing(6)
        self.btn_color = QPushButton('Alterar cor')
        self.btn_remove = QPushButton('Remover')
        self.btn_up = QPushButton('▲')
        self.btn_down = QPushButton('▼')
        self.btn_up.setToolTip('Subir')
        self.btn_down.setToolTip('Descer')
        for b in (self.btn_color, self.btn_remove, self.btn_up, self.btn_down):
            b.setStyleSheet(_BTN_OUTLINE)
            b.setEnabled(False)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        for b in (self.btn_up, self.btn_down):
            b.setFixedWidth(40)
        self.btn_color.clicked.connect(self._change_color)
        self.btn_remove.clicked.connect(self._remove_class)
        self.btn_up.clicked.connect(self._move_up)
        self.btn_down.clicked.connect(self._move_down)
        act.addWidget(self.btn_color)
        act.addWidget(self.btn_remove)
        act.addStretch()
        act.addWidget(self.btn_up)
        act.addWidget(self.btn_down)
        main.addLayout(act)

        card = QFrame()
        card.setObjectName('card')
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(6)
        lbl_new = QLabel('Nova classe')
        lbl_new.setStyleSheet(f'color:{C_MUTED}; font-size:8pt; font-weight:700;')
        cl.addWidget(lbl_new)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.edit_name = QLineEdit()
        self.edit_name.setPlaceholderText('Nome da classe, ex.: Área Queimada')
        self.edit_name.textChanged.connect(self._on_name_changed)
        self.edit_name.returnPressed.connect(self._add_class)
        self.btn_pick = QPushButton()
        self.btn_pick.setFixedSize(34, 32)
        self.btn_pick.setToolTip('Cor da nova classe')
        self.btn_pick.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pick.clicked.connect(self._pick_color)
        self._refresh_color_btn(self.btn_pick, self._new_color)
        self.btn_add = QPushButton('Adicionar')
        self.btn_add.setStyleSheet(_pill_small(C_STEEL))
        self.btn_add.setEnabled(False)
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.clicked.connect(self._add_class)
        row.addWidget(self.edit_name, 1)
        row.addWidget(self.btn_pick)
        row.addWidget(self.btn_add)
        cl.addLayout(row)
        self.lbl_code = QLabel('')
        self.lbl_code.setStyleSheet(f'color:{C_MUTED}; font-size:7.5pt;')
        cl.addWidget(self.lbl_code)
        main.addWidget(card)

        foot = QHBoxLayout()
        self.lbl_count = QLabel('')
        self.lbl_count.setStyleSheet(f'color:{C_MUTED}; font-size:8pt;')
        foot.addWidget(self.lbl_count)
        foot.addStretch()
        btn_cancel = QPushButton('Cancelar')
        btn_cancel.setStyleSheet(_BTN_OUTLINE)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton('Salvar')
        btn_ok.setStyleSheet(_pill_small(C_LINK))
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._on_accept)
        foot.addWidget(btn_cancel)
        foot.addWidget(btn_ok)
        main.addLayout(foot)

    def _refresh_list(self, keep=None):
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for code, label, color in self._classes:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, color)
            item.setToolTip(f'{label}\nCódigo: {code}\nDuplo clique para mudar a cor.')
            item.setSizeHint(QSize(0, 34))
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, _ClassRow(code, label, color))
        self.list_widget.blockSignals(False)
        if keep is not None and 0 <= keep < self.list_widget.count():
            self.list_widget.setCurrentRow(keep)
        n = len(self._classes)
        self.lbl_count.setText(f'{n} classe{"s" if n != 1 else ""}')
        self._on_sel()

    def _on_sel(self):
        r = self.list_widget.currentRow()
        n = self.list_widget.count()
        has = r >= 0 and bool(self.list_widget.selectedItems())
        self.btn_color.setEnabled(has)
        self.btn_remove.setEnabled(has)
        self.btn_up.setEnabled(has and r > 0)
        self.btn_down.setEnabled(has and r < n - 1)

    # ------------------------------------------------------------------ actions
    def _change_color(self):
        r = self.list_widget.currentRow()
        if r < 0:
            return
        c = QColorDialog.getColor(QColor(self._classes[r][2]), self, 'Cor da classe')
        if c.isValid():
            self._classes[r][2] = c.name().upper()
            self._refresh_list(keep=r)

    def _remove_class(self):
        r = self.list_widget.currentRow()
        if r < 0:
            return
        if QMessageBox.question(
                self, 'Remover classe', f'Remover a classe "{self._classes[r][1]}"?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self._classes.pop(r)
            self._refresh_list(keep=min(r, len(self._classes) - 1))

    def _move_up(self):
        r = self.list_widget.currentRow()
        if r > 0:
            self._classes[r], self._classes[r - 1] = self._classes[r - 1], self._classes[r]
            self._refresh_list(keep=r - 1)

    def _move_down(self):
        r = self.list_widget.currentRow()
        if 0 <= r < len(self._classes) - 1:
            self._classes[r], self._classes[r + 1] = self._classes[r + 1], self._classes[r]
            self._refresh_list(keep=r + 1)

    def _on_name_changed(self, text):
        code = _to_code(text.strip())
        self.lbl_code.setText(f'Código: {code}' if code else '')
        self.btn_add.setEnabled(bool(code))

    def _pick_color(self):
        c = QColorDialog.getColor(QColor(self._new_color), self, 'Cor da nova classe')
        if c.isValid():
            self._new_color = c.name().upper()
            self._refresh_color_btn(self.btn_pick, self._new_color)

    @staticmethod
    def _refresh_color_btn(btn, hex_c):
        btn.setStyleSheet(
            f'QPushButton{{background:{hex_c};border:1.5px solid {C_BORDER};border-radius:7px;}}'
            f'QPushButton:hover{{border-color:{C_STEEL};}}')

    def _add_class(self):
        name = self.edit_name.text().strip()
        code = _to_code(name)
        if not code:
            return
        existing = [c[0] for c in self._classes]
        base, i = code, 2
        while code in existing:
            code = f'{base}_{i}'
            i += 1
        self._classes.append([code, name, self._new_color])
        self._refresh_list(keep=len(self._classes) - 1)
        self.list_widget.scrollToBottom()
        self.edit_name.clear()
        self._new_color = '#888888'
        self._refresh_color_btn(self.btn_pick, self._new_color)

    def _on_accept(self):
        if not self._classes:
            QMessageBox.warning(self, 'Sample Design', 'A lista não pode ficar vazia.')
            return
        if self.save_fn is not None:
            ok, msg = self.save_fn(self.get_classes())
            if not ok:
                QMessageBox.warning(self, 'Sample Design',
                                    f'Não foi possível salvar as classes.\n\n{msg}')
                return
        self.accept()

    def get_classes(self):
        return [tuple(c) for c in self._classes]
