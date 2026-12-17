"""Small synthetic packages. No game content or engine installation needed."""
from struct import pack
import unittest
from unittest.mock import patch

import ue_diff
from ue_package import Unsupported


def integer(n):
    return pack('<i', n)


def string(s):
    return integer(len(s) + 1) + s.encode('ascii') + b'\0'


def fixture(blueprint=False, number=1, connected=True, sections=False, *, asset=None, reverse=False):
    names = ['None']
    imports = []
    exports = []
    registry = soft = b''

    def name(s):
        if s not in names:
            names.append(s)
        return pack('<ii', names.index(s), 0)

    def imp(s):
        imports.append(bytes(20) + name(s) + bytes(12))
        return -len(imports)

    def add(cls, outer, title, properties, tail=b''):
        props = b'\0' + properties + name('None')
        exports.append((imp(cls), outer, name(title), props, bytes(4) + tail))

    def native(key, kind, value):
        return (name(key) + name('StructProperty') + integer(1) + name(kind) +
                integer(0) + integer(len(value)) + b'\x08' + value)

    def tag(key, types, value):
        types = types.split()
        tree = b''.join(name(t) + integer(2 if t == 'MapProperty' else
                                        int(t in ('ArrayProperty', 'StructProperty'))) for t in types)
        return name(key) + tree + integer(len(value)) + b'\0' + value

    def pin(owner, label, direction, other):
        def ref(i):
            return integer(i) + integer(i) * 4

        empty_text = bytes(4) + b'\xff' + bytes(4)
        pin_type = name('int') + name('None') + bytes(53)
        links = integer(1) + bytes(4) + ref(other) if connected else bytes(4)
        return (integer(1) + bytes(4) + ref(owner) * 2 + name(label) + empty_text +
                bytes(4) + bytes([direction]) + pin_type + string(str(number)) +
                bytes(8) + empty_text + links + bytes(4) + integer(1) * 2 + bytes(20))

    if asset == 'material':
        path = '/Game/M_Test'
        add('Material', 0, 'M_Test', tag('BlendMode', 'NameProperty', name('Opaque')))
        src, dest = (4, 3) if reverse else (3, 4)

        def wire(index):
            return integer(index) + integer(0 if index else -1) + name('None') + bytes(20)

        add('MaterialEditorOnlyData', 1, 'Editor', native('Roughness', 'ScalarMaterialInput',
                                                       wire(dest) + bytes(8)))
        add('MaterialExpressionScalarParameter', 1, 'Scalar',
            native('MaterialExpressionGuid', 'Guid', integer(1) * 4) +
            tag('MaterialExpressionEditorX', 'IntProperty', integer(-400 if reverse else -300)) +
            tag('ParameterName', 'NameProperty', name('Intensity')) +
            tag('DefaultValue', 'FloatProperty', pack('<f', number)))
        add('MaterialExpressionMultiply', 1, 'Multiply',
            native('MaterialExpressionGuid', 'Guid', integer(2) * 4) +
            native('A', 'ExpressionInput', wire(src if connected else 0)))
        if reverse:
            exports[2:] = reversed(exports[2:])
    elif asset == 'function':
        path = '/Game/MF_Test'
        add('MaterialFunction', 0, 'MF_Test', b'')
        add('MaterialExpressionNamedRerouteDeclaration', 1, 'Declaration',
            tag('Name', 'NameProperty', name('Intensity')) +
            native('VariableGuid', 'Guid', integer(4) * 4))
        add('MaterialExpressionNamedRerouteUsage', 1, 'Usage',
            native('DeclarationGuid', 'Guid', integer(4) * 4))
        if reverse:
            exports[1:] = reversed(exports[1:])
    elif asset == 'instance':
        path = '/Game/MI_Test'

        def parameter(layer, value):
            info = (tag('Name', 'NameProperty', name('Tint')) +
                    tag('Association', 'NameProperty', name('LayerParameter')) +
                    tag('Index', 'IntProperty', integer(layer)) + name('None'))
            return (tag('ParameterInfo', 'StructProperty MaterialParameterInfo', info) +
                    native('ParameterValue', 'LinearColor', pack('<4f', value, 0, 0, 1)) + name('None'))

        params = [parameter(0, number), parameter(1, 5)]
        if reverse:
            params.reverse()
        add('MaterialInstanceConstant', 0, 'MI_Test',
            tag('Parent', 'ObjectProperty', integer(imp('M_Test'))) +
            tag('VectorParameterValues', 'ArrayProperty StructProperty VectorParameterValue',
                integer(2) + b''.join(params)))
    elif asset == 'collection':
        path = '/Game/MPC_Test'
        def parameter(key, guid, value=None):
            default = tag('DefaultValue', 'FloatProperty', pack('<f', value)) if value is not None else b''
            return (tag('ParameterName', 'NameProperty', name(key)) +
                    native('Id', 'Guid', integer(guid) * 4) + default + name('None'))

        params = [parameter('Intensity' if reverse else 'Light', 1, 1),
                  parameter('Contrast', 2, number), parameter('Boost', 2), parameter('Ambient', 0, 0)]
        if reverse:
            params.reverse()
        add('MaterialParameterCollection', 0, 'MPC_Test',
            tag('ScalarParameters', 'ArrayProperty StructProperty CollectionScalarParameter',
                integer(len(params)) + b''.join(params)))
    elif asset == 'data':
        path = '/Game/Settings'
        registry = (bytes(8) + integer(1) + string('Settings') + string('/Script/Game.Rules') +
                    integer(1) + string('NativeClass') + string("/Script/CoreUObject.Class'/Script/Game.Rules'"))
        soft = name('/Game/Items/Sword') + name('Sword') + string('')
        entries = [name('Health') + integer(number), name('Gold') + integer(10)]
        if reverse:
            entries.reverse()
        add('Rules', 0, 'Settings',
            tag('Stats', 'MapProperty NameProperty IntProperty', bytes(4) + integer(2) + b''.join(entries)) +
            tag('Items', 'ArrayProperty StructProperty Item', integer(1) +
                tag('Mesh', 'SoftObjectProperty', integer(0)) + name('None')) +
            tag('Unknown', 'ArrayProperty IntProperty', integer(999999)) +
            tag('Speed', 'IntProperty', integer(42)))
        add('Rule', 1, 'Spawn', tag('Delay', 'IntProperty', integer(3)))
    elif blueprint:
        path = '/Game/Blueprints/BP_Light'
        def graph_table(key, index):
            return (name(key) + name('ArrayProperty') + integer(1) + name('ObjectProperty') +
                    integer(0) + integer(8) + b'\0' + integer(1) + integer(index))

        lists = graph_table('UbergraphPages', 2)
        if sections:
            lists += graph_table('FunctionGraphs', 5) + graph_table('MacroGraphs', 6)
        add('Blueprint', 0, 'BP_Light', lists)
        add('EdGraph', 1, 'EventGraph', native('GraphGuid', 'Guid', bytes([1]) * 16))
        add('K2Node_VariableGet', 2, 'Source', native('NodeGuid', 'Guid', bytes([2]) * 16),
            pin(3, 'Count', 1, 4))
        add('K2Node_CallFunction', 2, 'Target', native('NodeGuid', 'Guid', bytes([3]) * 16),
            pin(4, 'Input', 0, 3))
        if sections:
            add('EdGraph', 1, 'Toggle', native('GraphGuid', 'Guid', bytes([5]) * 16))
            add('EdGraph', 1, 'Pulse', native('GraphGuid', 'Guid', bytes([6]) * 16))
            add('SpotLightComponent', 1, 'Lamp_GEN_VARIABLE', b'')
    else:
        path = '/Game/__ExternalActors__/Maps/Test/A/BC/XYZ'
        add('StaticMeshActor', imp('PersistentLevel'), 'Lamp', native('ActorGuid', 'Guid', bytes([4]) * 16))
        add('SceneComponent', 1, 'Root', native('RelativeLocation', 'Vector', pack('<3d', number, 2, 3)))

    def summary(header_size, name_offset, import_offset, export_offset):
        return (pack('<Iiiiii', 0x9E2A83C1, -9, 864, 522, 1018, 0) + bytes(20) +
                integer(header_size) + integer(0) + string(path) + integer(0) +
                integer(len(names)) + integer(name_offset) + integer(bool(soft)) + integer(import_offset - len(soft)) +
                bytes(12) + pack('<4i', len(exports), export_offset, len(imports), import_offset) +
                (bytes(64 + 4 + 2 * 14 + 16) + integer(header_size - len(registry)) if registry else b''))

    name_table = b''.join(string(s) + bytes(4) for s in names)
    name_at = len(summary(0, 0, 0, 0))
    import_at = name_at + len(name_table) + len(soft)
    export_at = import_at + 40 * len(imports)
    header = export_at + 112 * len(exports) + len(registry)
    data = table = b''
    for cls, outer, title, props, tail in exports:
        table += (pack('<4i', cls, 0, 0, outer) + title + bytes(4) +
                  pack('<qq', len(props + tail), header + len(data)) + bytes(52) +
                  pack('<qq', 0, len(props)))
        data += props + tail
    return (summary(header, name_at, import_at, export_at) + name_table + soft +
            b''.join(imports) + table + registry + data)


class AssetTests(unittest.TestCase):
    def compare_asset(self, asset, **kwargs):
        a = ue_diff.decode(fixture(asset=asset))
        b = ue_diff.decode(fixture(asset=asset, reverse=True, **kwargs))
        with patch('ue_diff.read', side_effect=[a, b]):
            return ue_diff.compare(None, 'Test.uasset', {1: 'a', 2: 'b'}, {})

    def test_material_graph(self):
        view = self.compare_asset('material', number=2)
        self.assertEqual((view['count'], view['preferred'], view['skipped']), (1, 'Graph', 0))
        graph = view['sections']['Graph'][0]
        source, multiply, output = graph['views'][1]
        self.assertEqual(source['title'], 'Intensity')
        self.assertEqual(graph['changed'][0][0], source['details'][1]['key'])
        self.assertEqual(graph['views'][2][1]['details'][1]['value'], '2.0')
        self.assertEqual(source['pins'][0]['links'], [multiply['pins'][0]['key']])
        self.assertEqual(multiply['pins'][1]['links'], [output['pins'][0]['key']])
        self.assertEqual(output['pins'][0]['links'], [multiply['pins'][1]['key']])
        rewired = self.compare_asset('material', connected=False)
        self.assertEqual(rewired['skipped'], 0)
        self.assertEqual({row[0] for row in rewired['changed']},
                         {source['pins'][0]['key'], multiply['pins'][0]['key']})

    def test_instance_layer_identity(self):
        view = self.compare_asset('instance', number=2)
        self.assertEqual((view['count'], view['preferred'], view['skipped']), (1, 'Parameters', 0))
        value = view['changed'][0][1][2]
        self.assertIn('LayerParameter 0', value.group)
        self.assertEqual((value.label, value.value.compact), ('Tint', 'R 2   G 0   B 0   A 1'))

    def test_function_named_link(self):
        view = self.compare_asset('function')
        self.assertEqual((view['kind'], view['count'], view['skipped']), ('Material function', 0, 0))
        graph = view['sections']['Graph'][0]
        declaration, usage = graph['views'][1]
        self.assertEqual(declaration['title'], 'Intensity')
        self.assertEqual(usage['title'], 'Intensity')
        self.assertEqual(usage['pins'][0]['kind'], 'named link')
        self.assertEqual(usage['pins'][0]['links'], [declaration['pins'][0]['key']])
        self.assertEqual(declaration['pins'][0]['links'], [usage['pins'][0]['key']])
        self.assertEqual(usage['pins'], graph['views'][2][0]['pins'])

    def test_collection_parameter_rename(self):
        view = self.compare_asset('collection')
        self.assertEqual((view['count'], view['preferred']), (1, 'Parameters'))
        pair = view['changed'][0][1]
        self.assertEqual((pair[1].label, pair[2].label), ('Light', 'Intensity'))
        unchanged = {pair[1].label: pair[1].value for _, pair, _ in view['unchanged']}
        self.assertEqual(unchanged, {'Contrast': '1.0', 'Boost': '(no saved value)', 'Ambient': '0.0'})
        changed = self.compare_asset('collection', number=5)
        self.assertEqual({pair[2].label for _, pair, _ in changed['changed']}, {'Contrast', 'Intensity'})

    def test_custom_data_asset(self):
        view = self.compare_asset('data', number=2)
        self.assertEqual((view['count'], view['preferred'], view['skipped']), (1, 'Properties', 2))
        self.assertEqual(view['changed'][0][1][1].label, 'Stats.Health')
        unchanged = {pair[1].label: pair[1].value for _, pair, _ in view['unchanged']}
        self.assertEqual(unchanged['Items[0].Mesh'], '/Game/Items/Sword.Sword')
        self.assertEqual(unchanged['Delay'], '3')
        self.assertEqual(unchanged['Speed'], '42')
        with self.assertRaises(Unsupported):
            ue_diff.decode(fixture(asset='data').replace(b'NativeClass', b'AnotherName'))

    def test_move(self):
        before, after = [ue_diff.decode(fixture(number=n)) for n in (1, 4)]
        self.assertEqual(before.title, 'Lamp')
        with patch('ue_diff.read', side_effect=[before, after]):
            view = ue_diff.compare(None, 'Lamp.uasset', {0: 'a', 1: 'b'}, {})
        self.assertEqual(view['count'], 1)
        key, pair, same = view['changed'][0]
        self.assertEqual(pair[0].label, 'RelativeLocation')
        self.assertEqual(pair[1].value.compact, 'X 4   Y 2   Z 3')
        with patch('ue_diff.read', return_value=after):
            view = ue_diff.compare(None, 'Lamp.uasset', {1: 'b', 2: 'c'}, {(1, key): [1]})
            self.assertEqual(view['count'], 0)
            self.assertEqual(view['changed'][0][0], key)
            for side in (0, 1):
                added_or_deleted = ue_diff.compare(None, 'Lamp.uasset', {side: 'a'}, {})
                self.assertEqual(added_or_deleted['count'], len(after.fields))

    def test_blueprint_pin(self):
        before = ue_diff.decode(fixture(True))
        after = ue_diff.decode(fixture(True, 5, False))
        self.assertEqual(before.skipped, 0)
        self.assertEqual(before.fields.keys(), after.fields.keys())
        key = next(k for k, item in before.fields.items() if item.label == 'In · Input')
        self.assertIn('int = 1 ← VariableGet', before.fields[key].value)
        self.assertEqual(after.fields[key].value, 'int = 5')

    def test_graph_ownership_and_connections(self):
        a = ue_diff.decode(fixture(True, sections=True))
        b = ue_diff.decode(fixture(True, connected=False, sections=True))
        with patch('ue_diff.read', side_effect=[a, b]):
            view = ue_diff.compare(None, 'Light.uasset', {1: 'a', 2: 'b'}, {})
        self.assertEqual(view['preferred'], 'Event Graph')
        sections = view['sections']
        self.assertEqual(sections['Functions'][0]['name'], 'Toggle')
        self.assertEqual(sections['Macros'][0]['name'], 'Pulse')
        component = sections['Components'][0]['unchanged'][0][1][1]
        self.assertEqual((component.group, component.value), ('Lamp', 'SpotLightComponent'))
        self.assertEqual(sections['Variables'], [])
        event = sections['Event Graph'][0]
        source, target = event['views'][1]
        self.assertEqual(source['pins'][0]['links'], [target['pins'][0]['key']])
        self.assertEqual(event['views'][2][0]['pins'][0]['links'], [])
        self.assertIn(source['key'], a.fields)
        self.assertEqual({row[0] for row in event['changed']},
                         {source['pins'][0]['key'], target['pins'][0]['key']})

    def test_invalid_packages(self):
        sample = fixture(True)
        for data in (b'', sample[:60], sample[:-1], sample[:16] + bytes(4) + sample[20:],
                     sample[:48] + integer(2**30) + sample[52:]):
            with self.assertRaises(Unsupported):
                ue_diff.decode(data)
        with self.assertRaisesRegex(Unsupported, 'LFS'):
            ue_diff.decode(b'version https://git-lfs.github.com/spec/v1\n')
        with patch('gitrepo.git', return_value=b'20000000') as git:
            with self.assertRaisesRegex(Unsupported, '16 MiB'):
                ue_diff.read(None, 'a', 'big.uasset')
            self.assertEqual(git.call_count, 1)
