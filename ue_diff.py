"""Project the readable parts of UE editor assets onto revision-local comment targets."""
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
import json

import gitrepo
import lfs
from ue_package import MAX_BYTES, Package, Unsupported, Vector, check
from ue_properties import ExpressionInput, label as field_label, leaves, structured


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
        if not isinstance(value, (str, Vector)):
            self.skipped += 1
            return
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
    add_pins(result, nodes, pins)
    check(result.fields)
    return result


def add_pins(result, nodes, pins):
    """Resolve links after reading all nodes, independent of export order."""
    pin_keys = {}
    for (index, pin_id), (name, direction, kind, default, links) in pins.items():
        identity, group, _, panel, node = nodes[index]
        label = ('Out · ' if direction else 'In · ') + name
        value = kind + (' = ' + default if default else '')
        targets = []
        for target in links:
            if target in pins:
                target_label = nodes[target[0]][2] + ' / ' + pins[target][0]
                targets.append(target_label + ' · ' + target[1][:6])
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


def data_asset(p, root):
    result = Snapshot('Data asset', root.name)
    for e in p.exports:
        path = []
        owner = e.index
        while owner > 0 and owner != root.index:
            check(len(path) < 16)
            path.append(p.objects[owner])
            owner = p.parents[owner]
        if owner != root.index or p.objects[e.cls].startswith('SceneThumbnailInfo'):
            continue
        path.reverse()
        panel = 'Subobjects' if path else 'Properties'
        group = ' / '.join(path) or 'Data asset'
        result.add(('class', path), group, 'Class', p.objects[e.cls], panel)
        for key, value in leaves(structured(p, result, e, {'ThumbnailInfo'})):
            result.add(('property', path, key), group, field_label(key), value, panel)
    return result


MATERIAL_TYPES = {'Material': 'Material', 'MaterialFunction': 'Material function',
                  'MaterialParameterCollection': 'Material parameter collection',
                  'MaterialInstanceConstant': 'Material instance', 'MaterialInstance': 'Material instance',
                  'MaterialFunctionInstance': 'Material function instance'}
MATERIAL_INTERNAL = {'StateId', 'ParameterStateId', 'LightingGuid', 'ThumbnailInfo', 'EditorOnlyData',
                     'ReferencedTextureGuids', 'ReferencedDefaultTextures', 'TextureStreamingData',
                     'TextureStreamingDataVersion', 'ExpressionCollection', 'DependentFunctionExpressionCandidates',
                     'ParameterOverviewExpansion', 'bHasStaticPermutationResource'}


def material_parameter(result, group, path, entry, ids):
    if not isinstance(entry, dict):
        return False
    category = path[-1].removesuffix('ParameterValues').removesuffix('Parameters')
    info = entry.get('ParameterInfo')
    if isinstance(info, dict):
        # Instance overrides are unordered. Layer and blend parameters can share names.
        name = info.get('Name')
        association = info.get('Association', 'GlobalParameter')
        index = info.get('Index', '-1')
        check(all(isinstance(part, str) for part in (name, association, index)))
        identity = (name, association, index)
        if association != 'GlobalParameter' or index != '-1':
            category += f' · {association} {index}'
        ignore = {'ParameterInfo', 'ExpressionGUID', 'ExpressionGuid'}
        atlas = entry.get('AtlasData')
        if isinstance(atlas, dict) and atlas.get('bIsUsedAsAtlasPosition') == 'False':
            ignore.add('AtlasData')
    elif isinstance(entry.get('ParameterName'), str):
        name = entry['ParameterName']
        guid = entry.get('Id')
        # A missing or copied ID cannot uniquely identify a collection entry.
        identity = guid if isinstance(guid, str) and ids[guid] == 1 and guid != '0' * 32 else name
        ignore = {'Id', 'ParameterName'}
    else:
        return False
    added = False
    for suffix, value in leaves(entry):
        if suffix[0] in ignore:
            continue
        label = name
        if suffix not in (('ParameterValue',), ('Value',), ('DefaultValue',)):
            label += '.' + field_label(suffix)
        result.add((group, path, identity, suffix), category, label, value, 'Parameters')
        added = True
    if not added:
        # A default-valued parameter can be saved with only its identity.
        suffix = ('ParameterValue',) if isinstance(info, dict) else ('DefaultValue',)
        result.add((group, path, identity, suffix), category, name, '(no saved value)', 'Parameters')
    return True


def material_settings(result, props, group, path=()):
    for key, value in props.items():
        field_path = (*path, key)
        if isinstance(value, dict) and value:
            material_settings(result, value, group, field_path)
        elif isinstance(value, list) and key.endswith(('ParameterValues', 'Parameters')):
            ids = Counter(v['Id'] for v in value if isinstance(v, dict) and isinstance(v.get('Id'), str))
            for i, entry in enumerate(value):
                if not material_parameter(result, group, field_path, entry, ids):
                    for target, item in leaves(entry, (*field_path, i)):
                        result.add((group, target), group, field_label(target), item, 'Settings')
        else:
            for target, item in leaves(value, field_path):
                result.add((group, target), group, field_label(target), item, 'Settings')


def material(p, root):
    result = Snapshot(MATERIAL_TYPES[p.objects[root.cls]], root.name)
    settings = structured(p, result, root, MATERIAL_INTERNAL)
    x, y = settings.pop('EditorX', None), settings.pop('EditorY', None)
    expressions = {}
    outputs = {}
    settings_groups = [(result.kind, settings)]
    for e in p.exports:
        cls = p.objects[e.cls]
        if e.outer != root.index:
            continue
        if cls.endswith('EditorOnlyData'):
            settings_groups.append(('Editor settings', structured(p, result, e, MATERIAL_INTERNAL)))
        elif cls.startswith('MaterialExpression'):
            expressions[e.index] = structured(p, result, e, {
                'Material', 'Function', 'ExpressionGUID', 'Outputs', 'FunctionOutputs',
                'LastErrorText', 'GraphNode', 'bCollapsed', 'bRealtimePreview'})
    for group, props in settings_groups:
        for key, value in list(props.items()):
            if isinstance(value, ExpressionInput):
                outputs[key] = props.pop(key)
        material_settings(result, props, group)
    if result.kind in ('Material', 'Material function'):
        if result.kind == 'Material':
            expressions[root.index] = dict(outputs, MaterialExpressionEditorX=x, MaterialExpressionEditorY=y)
        material_graph(p, result, root, expressions)
    if not result.fields:
        result.add('class', result.kind, 'Class', p.objects[root.cls], 'Settings')
    return result


def named_reroutes(p, expressions):
    """Resolve named material links by saved variable ID, independent of export order."""
    declarations = {}
    for index, props in expressions.items():
        if p.objects[p.exports[index - 1].cls] != 'MaterialExpressionNamedRerouteDeclaration':
            continue
        guid = props.get('VariableGuid')
        if isinstance(guid, str) and guid != '0' * 32:
            declarations[guid] = index if guid not in declarations else None
    for index, props in expressions.items():
        if p.objects[p.exports[index - 1].cls] != 'MaterialExpressionNamedRerouteUsage':
            continue
        guid = props.get('DeclarationGuid')
        source = declarations.get(guid) if isinstance(guid, str) else None
        if source:
            props.pop('DeclarationGuid')
            props['Declaration'] = ExpressionInput(source, 0, 'named link', '')


def material_graph(p, result, root, expressions):
    panel = result.add('graph', 'Graphs', 'Graph', root.name)
    result.panels[panel] = panel
    graph = result.graphs[panel] = dict(name=root.name, category='Graph', nodes=[])
    nodes, pins = {}, {}
    named_reroutes(p, expressions)
    guids = Counter(props.get('MaterialExpressionGuid') for props in expressions.values()
                    if isinstance(props.get('MaterialExpressionGuid'), str))
    connections = []
    for index, props in expressions.items():
        e = p.exports[index - 1]
        guid = props.pop('MaterialExpressionGuid', None)
        # Copied expressions sometimes reuse the same GUID in a single graph.
        unique = isinstance(guid, str) and guid != '0' * 32 and guids[guid] == 1
        identity = 'result' if e == root else (guid if unique else e.name)
        kind = 'MaterialOutput' if e == root else p.objects[e.cls].removeprefix('MaterialExpression')
        title = next((props[k] for k in ('ParameterName', 'InputName', 'OutputName', 'Text', 'MaterialFunction')
                      if isinstance(props.get(k), str)), '')
        if kind in ('NamedRerouteDeclaration', 'NamedRerouteUsage'):
            link = props.get('Declaration')
            declaration = expressions[link.source] if isinstance(link, ExpressionInput) and link.source in expressions else props
            if isinstance(declaration.get('Name'), str):
                title = declaration['Name']
        label = kind + (' · ' + guid[:6] if unique else ' · ' + e.name)
        group = 'Graph / ' + label
        key = result.add(('node', identity), group, 'Node', kind, panel)
        node = dict(key=key, kind=kind, title=title.rsplit('/', 1)[-1],
                    x=node_coordinate(props.pop('MaterialExpressionEditorX', None)),
                    y=node_coordinate(props.pop('MaterialExpressionEditorY', None)),
                    properties=[], details=[], pins=[])
        graph['nodes'].append(node)
        nodes[index] = (identity, group, identity, panel, node)
        for path, value in leaves(props):
            name = field_label(path)
            if isinstance(value, ExpressionInput):
                pin_id = 'in:' + name
                links = []
                if value.source:
                    links.append((value.source, f'out:{value.output}'))
                    connections.append((value.source, value.output, (index, pin_id)))
                pins[index, pin_id] = (name, 0, value.mask or 'input', value.default, links)
            elif path[-1] != 'ExpressionInputId':
                field_key = result.add(('node', identity, path), group, name, value, panel)
                node['properties'].append(field_key)
                detail = dict(key=field_key, name=name, value=str(value))
                if isinstance(value, Vector):
                    detail['compact'] = value.compact
                node['details'].append(detail)

    # Only the receiving expression serializes the wire. Reconstruct the other
    # endpoint for split highlights, wire drawing and connected discussions.
    for source, output, target in connections:
        if source in nodes:
            pin = pins.setdefault((source, f'out:{output}'), (f'Output {output}', 1, 'output', '', []))
            pin[-1].append(target)
    p.pin_budget -= len(pins)
    check(p.pin_budget >= 0)
    add_pins(result, nodes, pins)


def decode(data):
    p = Package(data)
    for e in p.exports:
        if e.outer == 0 and p.objects[e.cls] in ('Blueprint', 'WidgetBlueprint', 'AnimBlueprint'):
            snapshot = blueprint(p, e)
            break
        if '/__ExternalActors__/' in p.path and p.objects[e.outer] == 'PersistentLevel':
            snapshot = actor(p, e)
            break
        if e.outer == 0 and p.objects[e.cls] in MATERIAL_TYPES:
            snapshot = material(p, e)
            break
    else:
        if any(p.objects[e.cls] == 'ObjectRedirector' for e in p.exports):
            raise Unsupported('This asset redirects to another object')
        root = next((e for e in p.exports if e.outer == 0 and e.name == p.path.rsplit('/', 1)[-1]), None)
        if not root or not (p.objects[root.cls].removesuffix('_C').endswith('DataAsset')
                            or p.has_native_class_tag(root.name)):
            raise Unsupported('Preview supports external actors, Blueprints, materials and data assets')
        snapshot = data_asset(p, root)
    if p.pin_budget < 0 or p.tag_budget < 0 or p.text_budget < 0:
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


def asset_sections(snapshots, changed, unchanged):
    kind = next(iter(snapshots.values())).kind
    sections = {}
    if kind == 'Blueprint':
        sections = {name: [] for name in ('Components', 'Variables', 'Functions', 'Macros', 'Event Graph')}
    elif kind == 'Data asset':
        sections = {'Properties': [], 'Subobjects': []}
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
    if kind == 'Data asset' and not sections['Subobjects']:
        del sections['Subobjects']
    preferred = next((name for name in ('Graph', 'Functions', 'Event Graph', 'Macros')
                      if any(panel['count'] for panel in sections.get(name, []))), None)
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
    sections, preferred = (asset_sections(snapshots, changed, unchanged)
                           if first.panels else (None, None))
    return dict(kind=first.kind, titles=list(dict.fromkeys(s.title for s in snapshots.values())),
                skipped=sum(s.skipped for s in snapshots.values()),
                count=sum(not same for _, _, same in changed),
                changed=changed, unchanged=unchanged, sections=sections, preferred=preferred)
