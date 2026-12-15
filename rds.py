# -*- coding: utf-8 -*-
# Created by Miguel Alexandre da Cunha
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
