"""Bounded reader for uncooked, versioned UE 5.8 editor packages.

Reads the package tables and tagged property spans, never loads engine code.
Unknown native payloads are skipped at their recorded boundaries.
"""
import struct
from dataclasses import dataclass

MAX_BYTES = 16 * 1024 * 1024
VECTOR_FORMATS = {
    'Rotator': ('3d', ('Pitch', 'Yaw', 'Roll')), 'Vector': ('3d', 'XYZ'), 'Vector2D': ('2d', 'XY'),
    'LinearColor': ('4f', 'RGBA'), 'Quat': ('4d', 'XYZW'), 'Color': ('4B', 'BGRA'),
    'Vector4f': ('4f', 'XYZW'), 'Vector3f': ('3f', 'XYZ'),
}
NATIVE_STRUCTS = {'Guid', 'GameplayTag', 'GameplayTagContainer', 'SoftObjectPath', 'SoftClassPath',
                  'EdGraphPinType', *VECTOR_FORMATS}


class Unsupported(ValueError):
    pass


class PropertyTypes(list):
    """Flattened UE type tree with the boundary between map key and value."""
    value_at = None


def check(ok):
    if not ok:
        raise Unsupported('Invalid or unsupported Unreal package layout')


class Reader:
    def __init__(self, data, start=0, end=None):
        self.data = data
        self.pos = start
        self.end = len(data) if end is None else end
        check(0 <= start <= self.end <= len(data))

    def take(self, n):
        start = self.pos
        check(0 <= n <= self.end - start)
        self.pos += n
        return start

    def span(self, n):
        return Reader(self.data, self.take(n), self.pos)

    def unpack(self, fmt):
        return struct.unpack_from('<' + fmt, self.data, self.take(struct.calcsize('<' + fmt)))

    def int(self):
        return self.unpack('i')[0]

    def byte(self):
        return self.data[self.take(1)]

    def count(self, limit):
        n = self.int()
        check(0 <= n <= limit)
        return n

    def string(self, limit=4096):
        n = self.int()
        if not n:
            return ''
        check(abs(n) <= limit)
        start = self.take(n if n > 0 else -2 * n)
        value = self.data[start:self.pos].decode('latin1' if n > 0 else 'utf-16-le')
        check(value.endswith('\0'))
        return value[:-1]

    def guid(self):
        return ''.join(f'{word:08X}' for word in self.unpack('4I'))


@dataclass
class Export:
    index: int
    cls: int
    outer: int
    name: str
    start: int
    end: int
    props_start: int
    props_end: int


@dataclass(frozen=True)
class Vector:
    axes: tuple
    numbers: tuple

    def __str__(self):
        return '   '.join(f'{axis} {n}' for axis, n in zip(self.axes, self.numbers))

    @property
    def compact(self):
        def display(n):
            return f'{n:.5f}'.rstrip('0').rstrip('.') if abs(n) >= .000005 else '0'
        return '   '.join(f'{axis} {display(n)}' for axis, n in zip(self.axes, self.numbers))


class Package:
    def __init__(self, data):
        if data.startswith(b'version https://git-lfs.github.com/spec/'):
            raise Unsupported('Git LFS pointer only. The asset bytes are missing from Git')
        check(len(data) <= MAX_BYTES)
        r = Reader(data)
        if r.unpack('Iiiiii') != (0x9E2A83C1, -9, 864, 522, 1018, 0):
            raise Unsupported('Expected a versioned UE 5.8 editor asset')
        self.data = data
        r.take(20)  # saved hash
        self.tag_budget = 50000
        self.pin_budget = 5000
        self.text_budget = 2_000_000
        header = r.count(len(data))
        r.end = header
        versions = {r.guid(): r.int() for _ in range(r.count(512))}
        self.dev_notes = versions.get('601D1886AC644F84AA16D3DE0DEAC7D6', 0) >= 260
        self.source_index = versions.get('697DD581E64F41ABAA4A51ECBEB7B628', 0) >= 50
        self.path = r.string()
        flags = r.int()
        check(not flags & (0x80000000 | 0x2000 | 0x200))  # filtered, unversioned, cooked
        name_count, name_at = r.count(65536), r.int()
        self.soft_count, self.soft_at = r.unpack('ii')
        self.soft_paths = None
        r.string()  # localization ID
        r.take(8)  # gatherable text
        export_count, export_at = r.count(8192), r.int()
        import_count, import_at = r.count(32768), r.int()
        self.summary_end = r.pos
        self.header = header

        r = Reader(data, name_at, header)
        self.names = []
        for _ in range(name_count):
            self.names.append(r.string(1024))
            r.take(4)  # name hashes

        r = Reader(data, import_at, header)
        self.objects = {0: 'None'}
        self.parents = {}
        for i in range(1, import_count + 1):
            r.take(16)
            self.parents[-i] = r.int()
            self.objects[-i] = self.name(r)
            r.take(12)

        self.exports = []
        r = Reader(data, export_at, header)
        for i in range(1, export_count + 1):
            cls, _, _, outer = r.unpack('4i')
            name = self.name(r)
            r.take(4)
            size, start = r.unpack('qq')
            r.take(52)
            lo, hi = r.unpack('qq')
            check(header <= start <= start + size <= len(data) and 0 <= lo <= hi <= size)
            self.objects[i] = name
            self.parents[i] = outer
            self.exports.append(Export(i, cls, outer, name, start, start + size, start + lo, start + hi))
        previous = header
        for e in sorted(self.exports, key=lambda e: e.start):
            check(e.start >= previous and e.cls in self.objects and e.outer in self.objects)
            previous = e.end

    def name(self, r):
        idx, n = r.unpack('ii')
        check(0 <= idx < len(self.names) and n >= 0)
        return self.names[idx] + (f'_{n-1}' if n else '')

    def has_native_class_tag(self, asset):
        """Find UDataAsset's NativeClass tag even for project-defined subclasses."""
        try:
            r = Reader(self.data, self.summary_end, self.header)
            r.take(12 * 4 + 16)  # table counts/offsets and persistent GUID
            r.take(8 * r.count(256))  # generations
            for _ in range(2):  # saved and compatible engine versions
                r.take(10)
                r.string()
            r.take(4)
            check(r.int() == 0)  # compressed chunks
            r.take(4)
            for _ in range(r.count(256)):
                r.string()
            r = Reader(self.data, r.int(), self.header)
            r.take(8)  # dependency data offset
            for _ in range(r.count(256)):
                name = r.string()
                r.string()  # class path
                for _ in range(r.count(4096)):
                    key, value = r.string(), r.string(65536)
                    if name == asset and key == 'NativeClass' and value:
                        return True
        except ValueError:
            pass
        return False

    def soft_path(self, r):
        if self.soft_paths is None:
            self.soft_paths = []  # don't retry a malformed table for every property
            check(0 <= self.soft_count <= 32768)
            table = Reader(self.data, self.soft_at, self.header)
            paths = []
            for _ in range(self.soft_count):
                package, asset, sub = self.name(table), self.name(table), table.string()
                path = package if asset == 'None' else package + '.' + asset
                paths.append(path + ':' + sub if sub else path)
            self.soft_paths = paths
        index = r.int()
        if index == -1:
            return 'None'
        check(0 <= index < len(self.soft_paths))
        return self.soft_paths[index]

    def tags(self, r):
        while True:
            key = self.name(r)
            if key == 'None':
                return
            self.tag_budget -= 1
            check(self.tag_budget >= 0)
            # UE5 complete property type name, serialized in prefix order.
            types = PropertyTypes()
            remaining = 1
            while remaining:
                check(len(types) < 32)
                if remaining == 1 and types[:1] == ['MapProperty'] and types.value_at is None:
                    types.value_at = len(types)
                types.append(self.name(r))
                remaining += r.count(16) - 1
            size = r.int()
            flags = r.byte()
            check(flags < 64)
            if flags & 1:
                key += f'[{r.int()}]'
            if flags & 2:
                r.take(16)
            if flags & 4:
                extensions = r.byte()
                check(not extensions & ~6)
                if extensions & 2:
                    r.take(5)
                if extensions & 4:
                    r.take(4)
            value = r.span(size)
            if not flags & 32:
                yield key, types, flags, value

    def properties(self, e):
        r = Reader(self.data, e.props_start, e.props_end)
        if r.pos != r.end:
            check(r.byte() == 0)  # class serialization extensions
            yield from self.tags(r)
            check(r.pos == r.end)

    def obj(self, r):
        i = r.int()
        check(i in self.objects)
        name = self.objects[i]
        parent = self.objects.get(self.parents.get(i), '')
        if i < 0 and parent.startswith('/') and not parent.startswith('/Script/'):
            return parent if parent.endswith('/' + name) else parent + '.' + name
        return name

    def text(self, r, depth=0):
        check(depth <= 4)
        r.take(4)
        history = r.byte()
        if history == 255:
            return r.string() if r.count(1) else ''
        if history == 0:
            r.string()
            r.string()
            source = r.string()
            if self.dev_notes:
                r.string()
            return source
        if history == 11:
            return self.name(r) + ':' + r.string()
        if history in (1, 2):  # named and ordered format, text arguments only
            pattern = self.text(r, depth + 1)
            args = []
            for i in range(r.count(32)):
                key = r.string() if history == 1 else str(i)
                check(r.byte() == 4)
                args.append(key + '=' + self.text(r, depth + 1))
            return pattern + ' (' + ', '.join(args) + ')'
        raise Unsupported('Unsupported localized text')

    def pin_type(self, r):
        def category():
            parts = (self.name(r), self.name(r), self.obj(r))
            return ' '.join(s for s in parts if s != 'None')

        kind = category()
        container = r.byte()
        if container == 3:
            kind = f'Map<{kind}, {category()}>'
            r.take(12)
        elif container in (1, 2):
            kind = ('Array' if container == 1 else 'Set') + f'<{kind}>'
        else:
            check(container == 0)
        by_ref = r.count(1)
        r.take(4 + 28)  # weak pointer and member reference
        const = r.count(1)
        r.take(8)  # wrapper and precision flags
        return ('const ' if const else '') + kind + ('&' if by_ref else '')

    def pins(self, e):
        """Read the native UEdGraphNode tail. Validate both copies of each pin ID."""
        r = Reader(self.data, e.props_end, e.end)
        if r.count(1):  # optional UObject GUID
            r.take(16)

        def reference():
            if not r.count(1):
                return r.int(), r.guid()

        count = r.count(512)
        self.pin_budget -= count
        check(self.pin_budget >= 0)
        for _ in range(count):
            ref = reference()
            if ref is None:
                continue
            owner, guid = r.int(), r.guid()
            check(ref == (owner, guid) and owner == e.index)
            name = self.name(r)
            self.text(r)  # friendly name
            if self.source_index:
                r.take(4)
            r.string(65536)  # tooltip
            direction = r.byte()
            check(direction in (0, 1))
            kind = self.pin_type(r)
            default = r.string()
            r.string()  # auto-generated default
            obj, text = self.obj(r), self.text(r)
            links = [link for _ in range(r.count(1024)) if (link := reference())]
            for _ in range(r.count(512) + 2):  # subpins, parent and pass-through
                reference()
            r.take(20)  # persistent GUID and flags
            yield guid, name, direction, kind, default or text or (obj if obj != 'None' else ''), links

    def value(self, types, flags, r, *, element=False):
        kind = types[0]
        scalar = {'Int8Property': 'b', 'Int16Property': 'h', 'UInt16Property': 'H',
                  'IntProperty': 'i', 'UInt32Property': 'I', 'Int64Property': 'q',
                  'UInt64Property': 'Q', 'FloatProperty': 'f', 'DoubleProperty': 'd'}
        if kind in scalar:
            return str(r.unpack(scalar[kind])[0])
        if kind == 'BoolProperty':
            if element:
                value = r.byte()
                check(value <= 1)
                return str(bool(value))
            return 'True' if flags & 16 else 'False'
        if kind == 'StrProperty':
            return r.string()
        if kind == 'TextProperty':
            return self.text(r)
        if kind == 'ByteProperty' and ((element and len(types) == 1) or (not element and r.end - r.pos == 1)):
            return str(r.byte())
        if kind in ('NameProperty', 'EnumProperty', 'ByteProperty'):
            return self.name(r)
        if kind in ('ObjectProperty', 'ClassProperty'):
            return self.obj(r)
        if kind in ('SoftObjectProperty', 'SoftClassProperty'):
            return self.soft_path(r)
        if kind == 'ArrayProperty' and types[1:2] in (['ObjectProperty'], ['NameProperty']):
            get = self.obj if types[1] == 'ObjectProperty' else self.name
            return '[' + ', '.join(get(r) for _ in range(r.count(32))) + ']'
        if kind == 'StructProperty' and len(types) > 1:
            if types[1] == 'Guid':
                return r.guid()
            if types[1] in ('SoftObjectPath', 'SoftClassPath'):
                return self.soft_path(r)
            if types[1] == 'GameplayTag':
                return self.name(r)
            if types[1] == 'GameplayTagContainer':
                return ', '.join(sorted(self.name(r) for _ in range(r.count(256))))
            if types[1] == 'EdGraphPinType':
                return self.pin_type(r)
            if types[1] in VECTOR_FORMATS:
                fmt, axes = VECTOR_FORMATS[types[1]]
                return Vector(tuple(axes), r.unpack(fmt))
        raise Unsupported('Unsupported property type')
