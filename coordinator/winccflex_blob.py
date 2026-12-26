"""Bounded WinCC flexible property streams. NRBF is parsed as data only."""
import base64
import re
import struct
from decimal import Decimal
from uuid import UUID
from xml.etree import ElementTree as ET

MAX_BYTES = 16 * 1024**2
HEADER = bytes.fromhex('00 01 00 00 00 ff ff ff ff 01 00 00 00 00 00 00 00')


def binary(value):
    if isinstance(value, str):
        if len(value) > 2 * MAX_BYTES:
            raise ValueError('oversize binary')
        if value.startswith('base64:'):
            return base64.b64decode(value[7:], validate=True)
        return bytes.fromhex(value)
    if not isinstance(value, (bytes, bytearray)):
        raise ValueError('missing BLOB')
    return bytes(value)


class Reader:
    def __init__(self, value):
        self.data = binary(value)
        self.pos = 0
        self.end = len(self.data)
        self.steps = 0
        self.require(self.end <= MAX_BYTES, 'size')

    def require(self, ok, reason):
        if not ok:
            raise ValueError(f'{reason} at offset {self.pos}')

    def take(self, n):
        self.require(0 <= n <= self.end - self.pos, 'truncated')
        self.pos += n
        return self.data[self.pos-n:self.pos]

    def expect(self, data):
        self.require(self.take(len(data)) == data, 'invalid marker')

    def byte(self):
        return self.take(1)[0]

    def num(self, fmt='i'):
        return struct.unpack('<'+fmt, self.take(struct.calcsize('<'+fmt)))[0]

    def count(self, limit=4096):
        n = self.num()
        self.require(0 <= n <= limit, 'count')
        return range(n)

    def string(self):
        n = 0
        for shift in range(0, 29, 7):
            b = self.byte()
            self.require(shift != 28 or b <= 7, '7-bit overflow')
            n |= (b & 127) << shift
            if b < 128:
                return self.take(n).decode('utf-8', 'strict')
        raise ValueError('7-bit overflow')

    def guid(self):
        return str(UUID(bytes_le=self.take(16)))

    def boolean(self):
        b = self.byte()
        self.require(b <= 1, 'Boolean')
        return bool(b)

    def value(self, key, depth=0):
        self.steps += 1
        self.require(depth <= 12 and self.steps <= 100000, 'complexity')
        t = self.byte()
        if t == 0:
            return None
        if t in (3, 5, 9, 10, 21):
            value = self.num({3:'h', 5:'i', 9:'f', 10:'d', 21:'I'}[t])
            if isinstance(value, float) and not (-float('inf') < value < float('inf')):
                return str(value)
            return value
        if t == 11:
            lo, mid, hi, flags = struct.unpack('<IIII', self.take(16))
            scale = (flags >> 16) & 255
            self.require(not flags & 0x7f00ffff and scale <= 28, 'decimal flags')
            integer = lo + (mid << 32) + (hi << 64)
            return str(Decimal(('-' if flags >> 31 else '')+str(integer)+'e-'+str(scale)))
        if t == 12:
            return self.boolean()
        if t in (14, 24):
            # 0x0E = UTF-8 string; 0x18 = RuntimeType/component type name (e.g. ComponentInfoForScramble),
            # stored on the wire with the same 7-bit length-prefixed UTF-8 encoding.
            return self.string()
        if t == 15:
            return self.guid()
        if t == 17:
            return [[self.value('', depth+1), self.value('', depth+1)] for _ in self.count()]
        if t == 18 and key == 'Triggers':
            # 5 bytes marker/count + 26 bytes per-record prefix before ObjSource.
            refs = []
            for _ in self.count():
                self.take(26)
                refs.append(self.guid())
                self.take(16)
            return refs
        if t == 18 or (t == 23 and key == 'ColumnElements'):
            return [self.value(key, depth+1) for _ in self.count()]
        if t == 19:
            return dict(ObjTypeCode=self.num(), ObjId=self.guid())
        if t in (20, 26):
            return [self.num(), self.num()]
        if t == 254:
            stream = self.take(self.num())
            if key in ('LayerVisible','AppearanceDescriptions'):
                return decode_nrbf(stream, key)
            # Other embedded streams have their own schemas. Keep opaque, never instantiate.
            return dict(size=len(stream), nrbf=stream.startswith(HEADER))
        if t == 255:
            subtype = self.byte()
            if key == 'Points' and subtype == 15:
                points, extra = [], []
                for _ in self.count():
                    self.expect(b'\x1a')
                    points.append([self.num(), self.num()])
                for _ in self.count():
                    self.expect(b'\x05')
                    extra.append(self.num())
                return dict(points=points, extra=extra)
            return dict(subtype=subtype, value=self.num())
        raise ValueError(f'unknown type 0x{t:02X} ({key}) at offset {self.pos-1}')


def decode_blob(data, marker=5):
    r = Reader(data)
    end = r.num()
    r.require(27 <= end <= r.end-9 and r.data[end:end+9] == b'\x08TypeInfo', 'TypeInfo')
    r.end = end
    r.take(12)
    r.expect(b'\x05Start'+bytes([marker]))
    result = {}
    for _ in r.count(1000):
        r.expect(b'\x0e')
        key = r.string()
        r.require(key not in result, 'duplicate property')
        if marker == 17:
            r.expect(b'\x0e')
            result[key] = r.string()
        else:
            value = r.value(key)
            if key in ('ParentProperties', 'Triggers') and value is not None:
                r.require(isinstance(value, list) and all(isinstance(s, str) for s in value), key)
            result[key] = value
    r.require(r.pos == end, 'cursor != U')
    return result


def text_value(raw):
    result = dict(text=raw, fields=[], raw=raw)
    if not raw.lstrip('\ufeff \r\n\t').startswith('<'):
        return result
    if len(raw) > 2**20 or re.search(r'<!\s*(?:DOCTYPE|ENTITY)', raw, re.I):
        raise ValueError('XML size or DTD')
    if not re.match(r'\s*(?:<\?xml.*?\?>\s*)?<text(?:\s|/?>|$)', raw.lstrip('\ufeff'), re.S):
        return result
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError('XML <text> ' + str(exc)) from exc

    def render(node, depth):
        if depth > 64:
            raise ValueError('XML depth')
        parts = [node.text or '']
        for child in node:
            if child.tag.rsplit('}',1)[-1] == 'field':
                result['fields'].append(dict(child.attrib))
                parts.append('{field:'+str(len(result['fields']))+'}')
            else:
                parts.append(render(child, depth+1))
            parts.append(child.tail or '')
        return ''.join(parts)
    result['text'] = render(root, 0)
    return result


def decode_texts(data):
    return {k:text_value(v) for k,v in decode_blob(data,17).items()}


_SHAPES = {
    'rule': (('range','rangeFrom','rangeTo','foreColor','backColor','flashingType',
              'correspondingGridAppearanceDataID'), (0,0,0,4,4,4,0), (1,8,8,None,None,None,8)),
    'color': (('name','value','knownColor','state'), (1,0,0,0), (None,9,7,7)),
    'flash': (('value__',), (0,), (8,)),
}


def decode_nrbf(data, key):
    """Whitelist the observed metadata and primitive wire types, including ClassWithId."""
    r = Reader(data)
    r.expect(HEADER)
    schemas = {}

    def record(shape):
        code = r.byte()
        while code == 12:
            r.num()
            r.string()
            code = r.byte()
        ident = r.num()
        names, types, primitives = _SHAPES[shape]
        if code == 1:
            r.require(schemas.get(r.num()) == shape, 'NRBF schema reference')
        else:
            r.require(code == 5 and ident not in schemas, 'NRBF class')
            r.string()
            r.require(tuple(r.string() for _ in r.count(7)) == names, 'NRBF members')
            r.expect(bytes(types))
            for member, primitive in zip(types, primitives):
                if member == 4:
                    r.string()
                    r.num()
                elif member == 0:
                    r.require(r.byte() == primitive, 'NRBF primitive')
            r.num()
            schemas[ident] = shape
        if shape == 'color':
            r.expect(b'\x0a')
            return dict(name=None, value=r.num('q'), knownColor=r.num('h'), state=r.num('h'))
        if shape == 'flash':
            return r.num()
        return dict(zip(names, (r.boolean(), r.num(), r.num(), record('color'), record('color'),
                                record('flash'), r.num())))

    if key == 'LayerVisible':
        r.expect(b'\x0f')
        r.num()
        r.require(r.num() == 32, 'layer count')
        r.expect(b'\x01')
        value = [r.boolean() for _ in range(32)]
    elif key == 'AppearanceDescriptions':
        value = record('rule')
    else:
        raise ValueError('unsupported NRBF')
    r.expect(b'\x0b')
    r.require(r.pos == r.end, 'NRBF boundary')
    return value
