"""Project the readable parts of UE editor assets onto revision-local comment targets."""
from dataclasses import dataclass, field
from hashlib import sha256
import json

import gitrepo
import lfs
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
    panels: dict = field(default_factory=dict)
    graphs: dict = field(default_factory=dict)

    def add(self, identity, group, label, value, panel=None):
        key = sha256(json.dumps([self.kind, identity]).encode()).hexdigest()
        self.size += len(group) + len(label) + len(str(value))
        if len(self.fields) >= 5000 or self.size > 1_000_000:
            raise Unsupported('Too many fields for a structured preview')
        check(key not in self.fields)
        self.fields[key] = Field(group, label, value)
        if panel:
            self.panels[key] = panel
        return key


def values(p, result, tags, ignore=(), *, nested=False, vectors=False):
    props = {}
    for key, types, flags, r in tags:
        if key in ignore:
            continue
        try:
            if (not nested and not flags & 8 and types[0] == 'StructProperty'
                    and types[1:2] in (['MemberReference'], ['GraphReference'], ['Key'], ['KismetUserDeclaredFunctionMetadata'])):
                ref = values(p, result, p.tags(r), nested=True)
                check(r.pos == r.end)
                if types[1] == 'KismetUserDeclaredFunctionMetadata':
                    props.update({f'{key}.{name}': value for name, value in ref.items()})
                    continue
                value = '.'.join(ref[k] for k in ('MemberParent', 'MemberName', 'KeyName', 'MacroGraph') if k in ref)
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
            result.add(('variable', var['VarGuid']), 'Variables', label, value, 'Variables')
        else:
            result.skipped += 1
    check(r.pos == r.end)


GRAPH_TYPES = {'FunctionGraphs': 'Functions', 'MacroGraphs': 'Macros',
               'UbergraphPages': 'Event Graph', 'DelegateSignatureGraphs': 'Delegates'}


def graph_tables(p, result, categories):
    # Register graphs before nodes. The export table need not be in ownership order.
    by_index = {}
    for e in p.exports:
        if e.index not in categories and not p.objects[e.cls].endswith('Graph'):
            continue
        props = properties(p, result, e, {'Nodes'})
        if 'GraphGuid' not in props and e.index not in categories:
            continue
        identity = ('graph', p.objects[e.outer], props.get('GraphGuid', e.name))
        key = result.add(identity, 'Graphs', 'Graph', e.name)
        result.panels[key] = key
        fallback = 'Event Graph' if e.name == 'EventGraph' else 'Other graphs'
        result.graphs[key] = dict(name=e.name, category=categories.get(e.index, fallback), nodes=[])
        by_index[e.index] = key
    return by_index


def node_coordinate(value):
    try:
        return max(-1000000, min(1000000, int(value)))
    except (ValueError, TypeError):
        return 0


def blueprint(p, root):
    result = Snapshot('Blueprint', root.name)
    categories = {}
    for key, types, flags, r in p.properties(root):
        if key in GRAPH_TYPES and types[:2] == ['ArrayProperty', 'ObjectProperty']:
            for _ in range(r.count(2048)):
                categories[r.int()] = GRAPH_TYPES[key]
            check(r.pos == r.end)
        if key == 'NewVariables' and types[:3] == ['ArrayProperty', 'StructProperty', 'BPVariableDescription']:
            try:
                variables(p, result, r)
            except Unsupported:
                result.skipped += 1
        if key == 'ParentClass':
            result.add('parent', 'Blueprint', 'Parent class', p.obj(r), 'Defaults')
    graphs = graph_tables(p, result, categories)
    nodes = {}
    pins = {}
    for e in p.exports:
        cls = p.objects[e.cls]
        if e.name.startswith('Default__') or e.name.endswith('_GEN_VARIABLE'):
            component = e.name.endswith('_GEN_VARIABLE')
            group = e.name.removesuffix('_GEN_VARIABLE') if component else 'Class defaults'
            if component:
                # Even components that inherit all their values need a comment target.
                result.add(('component', e.name), group, 'Class', cls, 'Components')
            for key, value in properties(p, result, e).items():
                result.add(('defaults', e.name, key), group, key, value, 'Components' if component else 'Defaults')
        elif cls.startswith('K2Node_') or cls == 'EdGraphNode_Comment':
            props = properties(p, result, e)
            guid = props.pop('NodeGuid', None)
            if not guid:
                result.skipped += 1
                continue
            member = next((props[key] for key in ('FunctionReference', 'VariableReference',
                           'EventReference', 'CustomFunctionName', 'MacroGraphReference', 'InputKey') if key in props), '')
            label = cls.removeprefix('K2Node_').removeprefix('EdGraphNode_')
            if member:
                label += ' · ' + member.rsplit('.', 1)[-1]
            label += ' · ' + guid[:6]
            group = p.objects[e.outer] + ' / ' + label
            identity = (p.objects[e.outer], guid)
            panel = graphs.get(e.outer, 'Defaults')
            node_key = result.add(('node', identity), group, 'Node', cls, panel)
            node = dict(key=node_key, kind=cls.removeprefix('K2Node_'),
                        title=member.rsplit('.', 1)[-1] or props.get('NodeComment', ''),
                        x=node_coordinate(props.get('NodePosX')), y=node_coordinate(props.get('NodePosY')),
                        pins=[], properties=[])
            if panel in result.graphs:
                result.graphs[panel]['nodes'].append(node)
            nodes[e.index] = (identity, group, label, panel, node)
            for key, value in props.items():
                if key not in ('NodePosX', 'NodePosY', 'ErrorType', 'ErrorMsg'):
                    node['properties'].append(result.add(('node', identity, key), group, key, value, panel))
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
    pin_keys = {}
    for (index, pin_id), (name, direction, kind, default, links) in pins.items():
        identity, group, _, panel, node = nodes[index]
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
        key = result.add(('pin', identity, pin_id), group, label, value, panel)
        pin_keys[index, pin_id] = key
        node['pins'].append(dict(key=key, name=name, output=bool(direction), kind=kind,
                                 default=default, links=links))
    for graph in result.graphs.values():
        for node in graph['nodes']:
            for pin in node['pins']:
                pin['links'] = [pin_keys[t] for t in pin['links'] if t in pin_keys]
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
        data = gitrepo.git('cat-file', 'blob', f'{oid}:{path}', repo=repo)
        if pointer := lfs.parse(data):
            if pointer.size > MAX_BYTES:
                raise Unsupported('Git LFS asset exceeds the 16 MiB preview limit')
            data = lfs.materialize(repo, pointer).read_bytes()
        return decode(data)
    except UnicodeError as exc:
        raise Unsupported('Invalid Unreal string data') from exc


def blueprint_sections(snapshots, changed, unchanged):
    sections = {name: [] for name in ('Components', 'Variables', 'Functions', 'Macros', 'Event Graph')}
    panels = {}
    for snapshot in snapshots.values():
        for key, graph in snapshot.graphs.items():
            panels[key] = dict(key=key, name=graph['name'], category=graph['category'],
                               views={}, changed=[], unchanged=[])
    for side, snapshot in snapshots.items():
        for key, graph in snapshot.graphs.items():
            panels[key]['views'][side] = graph['nodes']
    for group, rows in (('changed', changed), ('unchanged', unchanged)):
        for row in rows:
            target = next(s.panels[row[0]] for s in snapshots.values() if row[0] in s.panels)
            if target not in panels:
                panels[target] = dict(key=target, name=target, category=target, views={}, changed=[], unchanged=[])
            panels[target][group].append(row)
    for panel in panels.values():
        panel['count'] = sum(not row[2] for row in panel['changed'])
        sections.setdefault(panel['category'], []).append(panel)
    for items in sections.values():
        items.sort(key=lambda item: (not item['count'], item['name']))
    preferred = next((name for name in ('Functions', 'Event Graph', 'Macros')
                      if any(panel['count'] for panel in sections[name])), None)
    preferred = preferred or next((name for name, items in sections.items()
                                   if any(panel['count'] for panel in items)), None)
    return sections, preferred or next(name for name, items in sections.items() if items)


def compare(repo, path, sides, inline, *, highlight=True):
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
        (unchanged if highlight and same and not commented else changed).append((key, pair, same or not highlight))

    def order(row):
        item = next(f for f in row[1].values() if f)
        return item.group, item.label, str(item.value), row[0]

    changed.sort(key=order)
    unchanged.sort(key=order)
    sections, preferred = (blueprint_sections(snapshots, changed, unchanged)
                           if first.kind == 'Blueprint' else (None, None))
    return dict(kind=first.kind, titles=list(dict.fromkeys(s.title for s in snapshots.values())),
                skipped=sum(s.skipped for s in snapshots.values()),
                count=sum(not same for _, _, same in changed),
                changed=changed, unchanged=unchanged, sections=sections, preferred=preferred)
