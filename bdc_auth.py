# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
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
