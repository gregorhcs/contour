"""Project the readable parts of UE editor assets onto revision-local comment targets."""
from dataclasses import dataclass, field
from hashlib import sha256
import json

import gitrepo
from ue_package import MAX_BYTES, Package, Unsupported, Vector, check


@dataclass(frozen=True)
class Field:
    group: str
    label: str
    value: str | Vector


@dataclass
class Snapshot:
    kind: str
    title: str
    fields: dict = field(default_factory=dict)
    skipped: int = 0
    size: int = 0

    def add(self, identity, group, label, value):
        key = sha256(json.dumps([self.kind, identity]).encode()).hexdigest()
        self.size += len(group) + len(label) + len(str(value))
        if len(self.fields) >= 5000 or self.size > 1_000_000:
            raise Unsupported('Too many fields for a structured preview')
        check(key not in self.fields)
        self.fields[key] = Field(group, label, value)


def values(p, result, tags, ignore=(), *, nested=False, vectors=False):
    props = {}
    for key, types, flags, r in tags:
        if key in ignore:
            continue
        try:
            if (not nested and not flags & 8 and types[0] == 'StructProperty'
                    and types[1:2] in (['MemberReference'], ['Key'], ['KismetUserDeclaredFunctionMetadata'])):
                ref = values(p, result, p.tags(r), nested=True)
                check(r.pos == r.end)
                if types[1] == 'KismetUserDeclaredFunctionMetadata':
                    props.update({f'{key}.{name}': value for name, value in ref.items()})
                    continue
                value = '.'.join(ref[k] for k in ('MemberParent', 'MemberName', 'KeyName') if k in ref)
                check(value)
            else:
                value = p.value(types, flags, r)
            check(r.pos == r.end)
            if isinstance(value, Vector) and not vectors:
                value = str(value)
            props[key] = value
        except ValueError:
            result.skipped += 1
    return props


def properties(p, result, e, ignore=(), *, vectors=False):
    try:
        return values(p, result, p.properties(e), ignore, vectors=vectors)
    except ValueError:
        result.skipped += 1
        return {}


def actor(p, root):
    result = Snapshot('External actor', root.name)
    props = properties(p, result, root)
    check(props.get('ActorGuid'))
    result.title = props.get('ActorLabel') or root.name
    level = p.path.split('/__ExternalActors__/')[-1].rsplit('/', 3)[0]
    result.add('level', 'Actor', 'Level', level)
    result.add('class', 'Actor', 'Class', p.objects[root.cls])
    for key, value in props.items():
        result.add(('actor', key), 'Actor', key, value)
    for e in p.exports:
        if e == root:
            continue
        # Component names are local to the owning object.
        path = [e.name]
        parent = e.outer
        while parent > 0 and parent != root.index:
            check(len(path) < 12)
            path.append(p.objects[parent])
            parent = p.parents[parent]
        if parent != root.index:
            continue
        group = ' / '.join(reversed(path))
        result.add(('component', path), group, 'Class', p.objects[e.cls])
        for key, value in properties(p, result, e, {'StaticMeshDerivedDataKey'}, vectors=True).items():
            result.add(('property', path, key), group, key, value)
    return result


def variables(p, result, r):
    for _ in range(r.count(512)):
        var = values(p, result, p.tags(r), {'MetaDataArray'})
        if 'VarGuid' in var and 'VarName' in var:
            label = var['VarName']
            value = var.get('VarType', 'Unknown type')
            if var.get('DefaultValue'):
                value += ' = ' + var['DefaultValue']
            result.add(('variable', var['VarGuid']), 'Variables', label, value)
        else:
            result.skipped += 1
    check(r.pos == r.end)


def blueprint(p, root):
    result = Snapshot('Blueprint', root.name)
    for key, types, flags, r in p.properties(root):
        if key == 'NewVariables' and types[:3] == ['ArrayProperty', 'StructProperty', 'BPVariableDescription']:
            try:
                variables(p, result, r)
            except Unsupported:
                result.skipped += 1
        if key == 'ParentClass':
            result.add('parent', 'Blueprint', 'Parent class', p.obj(r))
    nodes = {}
    pins = {}
    for e in p.exports:
        cls = p.objects[e.cls]
        if e.name.startswith('Default__') or e.name.endswith('_GEN_VARIABLE'):
            group = 'Class defaults' if e.name.startswith('Default__') else e.name.removesuffix('_GEN_VARIABLE')
            for key, value in properties(p, result, e).items():
                result.add(('defaults', e.name, key), group, key, value)
        elif cls == 'EdGraph' or cls.endswith('Graph'):
            props = properties(p, result, e, {'Nodes'})
            if 'GraphGuid' in props:
                result.add(('graph', p.objects[e.outer], props['GraphGuid']), 'Graphs', 'Graph', e.name)
        elif cls.startswith('K2Node_') or cls == 'EdGraphNode_Comment':
            props = properties(p, result, e)
            guid = props.pop('NodeGuid', None)
            if not guid:
                result.skipped += 1
                continue
            member = next((props[key] for key in ('FunctionReference', 'VariableReference',
                           'EventReference', 'CustomFunctionName') if key in props), '')
            label = cls.removeprefix('K2Node_').removeprefix('EdGraphNode_')
            if member:
                label += ' · ' + member.rsplit('.', 1)[-1]
            label += ' · ' + guid[:6]
            group = p.objects[e.outer] + ' / ' + label
            identity = (p.objects[e.outer], guid)
            nodes[e.index] = (identity, group, label)
            result.add(('node', identity), group, 'Node', cls)
            for key, value in props.items():
                if key not in ('NodePosX', 'NodePosY', 'ErrorType', 'ErrorMsg'):
                    result.add(('node', identity, key), group, key, value)
            if cls.startswith('K2Node_'):
                try:
                    node_pins = list(p.pins(e))
                except ValueError:
                    result.skipped += 1
                    continue
                for pin_id, *pin in node_pins:
                    check((e.index, pin_id) not in pins)
                    pins[e.index, pin_id] = pin
    # Resolve links after reading all nodes, independent of export order.
    for (index, pin_id), (name, direction, kind, default, links) in pins.items():
        identity, group, _ = nodes[index]
        label = ('Out · ' if direction else 'In · ') + name
        value = kind + (' = ' + default if default else '')
        targets = []
        for target in links:
            if target in pins:
                targets.append(nodes[target[0]][2] + ' / ' + pins[target][0] + ' · ' + target[1][:6])
            else:
                result.skipped += 1
                targets.append('Unknown pin ' + target[1][:8])
        if targets:
            value += (' → ' if direction else ' ← ') + ', '.join(sorted(targets))
        result.add(('pin', identity, pin_id), group, label, value)
    check(result.fields)
    return result


def decode(data):
    p = Package(data)
    for e in p.exports:
        if e.outer == 0 and p.objects[e.cls] in ('Blueprint', 'WidgetBlueprint', 'AnimBlueprint'):
            snapshot = blueprint(p, e)
            break
        if '/__ExternalActors__/' in p.path and p.objects[e.outer] == 'PersistentLevel':
            snapshot = actor(p, e)
            break
    else:
        if any(p.objects[e.cls] == 'ObjectRedirector' for e in p.exports):
            raise Unsupported('This asset redirects to another object')
        raise Unsupported('Preview supports external actors and Blueprints only')
    if p.pin_budget < 0 or p.tag_budget < 0:
        raise Unsupported('Too many records for a structured preview')
    return snapshot


def read(repo, oid, path):
    size = int(gitrepo.git('cat-file', '-s', f'{oid}:{path}', repo=repo))
    if size > MAX_BYTES:
        raise Unsupported('Asset exceeds the 16 MiB preview limit')
    try:
        return decode(gitrepo.git('cat-file', 'blob', f'{oid}:{path}', repo=repo))
    except UnicodeError as exc:
        raise Unsupported('Invalid Unreal string data') from exc


def compare(repo, path, sides, inline):
    snapshots = {side: read(repo, oid, path) for side, oid in sides.items()}
    if not snapshots:
        raise Unsupported('No asset data available')
    first = next(iter(snapshots.values()))
    if any(s.kind != first.kind for s in snapshots.values()):
        raise Unsupported('Asset types differ')
    keys = set().union(*(s.fields for s in snapshots.values()))
    changed, unchanged = [], []
    for key in keys:
        pair = {side: s.fields.get(key) for side, s in snapshots.items()}
        same = len(pair) == 2 and len(set(pair.values())) == 1
        # If rounding would hide the only change, show both exact values.
        if not same and len(pair) == 2 and all(f and isinstance(f.value, Vector) for f in pair.values()):
            if len({f.value.compact for f in pair.values()}) == 1:
                pair = {s: Field(f.group, f.label, str(f.value)) for s, f in pair.items()}
        commented = any((side, key) in inline for side in pair)
        (unchanged if same and not commented else changed).append((key, pair, same))

    def order(row):
        item = next(f for f in row[1].values() if f)
        return item.group, item.label, str(item.value), row[0]

    return dict(kind=first.kind, titles=list(dict.fromkeys(s.title for s in snapshots.values())),
                skipped=sum(s.skipped for s in snapshots.values()),
                count=sum(not same for _, _, same in changed),
                changed=sorted(changed, key=order), unchanged=sorted(unchanged, key=order))
