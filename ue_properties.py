"""Bounded nested properties used by data assets and materials."""
from dataclasses import dataclass

from ue_package import NATIVE_STRUCTS, Vector, check


@dataclass(frozen=True)
class ExpressionInput:
    source: int
    output: int
    mask: str
    default: str


def expression_input(p, kind, r):
    source, output = r.unpack('ii')
    check(source in p.objects and (0 <= output < 1024 or (not source and output == -1)))
    p.name(r)  # input name
    enabled, *channels = r.unpack('5i')
    mask = ''.join(c for c, used in zip('RGBA', channels) if used) if enabled else ''
    default = ''
    if kind not in ('ExpressionInput', 'MaterialAttributesInput'):
        use_constant = r.count(1)
        axes = {'ColorMaterialInput': 'RGBA', 'VectorMaterialInput': 'XYZ',
                'Vector2MaterialInput': 'XY', 'ScalarMaterialInput': 'X'}[kind]
        numbers = r.unpack(f'{len(axes)}f')
        if use_constant:
            default = str(numbers[0]) if len(axes) == 1 else str(Vector(tuple(axes), numbers))
    return ExpressionInput(source, output, mask, default)


def structured(p, snapshot, export, ignore=()):
    """Skip failures at tag boundaries. Untagged elements share their container's span."""
    def fields(tags, depth):
        result = {}
        for key, types, flags, r in tags:
            if depth == 0 and key in ignore:
                continue
            try:
                value = decode(types, flags, r, depth)
                check(r.pos == r.end)
                result[key] = value
            except ValueError:
                snapshot.skipped += 1
        return result

    def decode(types, flags, r, depth, element=False):
        check(types and depth < 10 and p.text_budget >= 0)
        kind = types[0]
        if kind in ('ArrayProperty', 'MapProperty', 'SetProperty'):
            if kind != 'ArrayProperty':
                check(r.int() == 0)  # removed entries require inherited defaults
            count = r.count(4096)
            p.tag_budget -= count
            check(p.tag_budget >= 0)
            if kind == 'ArrayProperty':
                return [decode(types[1:], flags, r, depth + 1, True) for _ in range(count)]
            split = getattr(types, 'value_at', None)
            check(kind == 'SetProperty' or split)
            entries = {}
            for _ in range(count):
                key = decode(types[1:split], flags, r, depth + 1, True)
                check(isinstance(key, (str, Vector)) and str(key) not in entries)
                entries[str(key)] = ('Present' if kind == 'SetProperty' else
                                     decode(types[split:], flags, r, depth + 1, True))
            return entries
        if kind == 'StructProperty' and len(types) > 1:
            if types[1] in ('ExpressionInput', 'MaterialAttributesInput', 'ColorMaterialInput',
                            'VectorMaterialInput', 'Vector2MaterialInput', 'ScalarMaterialInput'):
                return expression_input(p, types[1], r)
            if not flags & 8 and types[1] not in NATIVE_STRUCTS:
                return fields(p.tags(r), depth + 1)
        value = p.value(types, flags, r, element=element)
        # Bound expansion of repeated name and path references before building rows.
        p.text_budget -= len(str(value))
        return value

    try:
        return fields(p.properties(export), 0)
    except ValueError:
        snapshot.skipped += 1
        return {}


def leaves(value, path=()):
    """Keep array indices and map keys in the identity of each editable leaf."""
    if isinstance(value, (dict, list)):
        if not value and path:
            yield path, '[]' if isinstance(value, list) else '{}'
        for key, child in (value.items() if isinstance(value, dict) else enumerate(value)):
            yield from leaves(child, (*path, key))
    else:
        yield path, value


def label(path):
    return ''.join(f'[{key}]' if isinstance(key, int) else ('.' if i else '') + key
                   for i, key in enumerate(path))
