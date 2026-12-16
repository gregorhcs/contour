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


def fixture(blueprint=False, number=1, connected=True, sections=False):
    names = ['None']
    imports = []
    exports = []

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

    def pin(owner, label, direction, other):
        def ref(i):
            return integer(i) + integer(i) * 4

        empty_text = bytes(4) + b'\xff' + bytes(4)
        pin_type = name('int') + name('None') + bytes(53)
        links = integer(1) + bytes(4) + ref(other) if connected else bytes(4)
        return (integer(1) + bytes(4) + ref(owner) * 2 + name(label) + empty_text +
                bytes(4) + bytes([direction]) + pin_type + string(str(number)) +
                bytes(8) + empty_text + links + bytes(4) + integer(1) * 2 + bytes(20))

    if blueprint:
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
                integer(len(names)) + integer(name_offset) + bytes(20) +
                pack('<4i', len(exports), export_offset, len(imports), import_offset))

    name_table = b''.join(string(s) + bytes(4) for s in names)
    name_at = len(summary(0, 0, 0, 0))
    import_at = name_at + len(name_table)
    export_at = import_at + 40 * len(imports)
    header = export_at + 112 * len(exports)
    data = table = b''
    for cls, outer, title, props, tail in exports:
        table += (pack('<4i', cls, 0, 0, outer) + title + bytes(4) +
                  pack('<qq', len(props + tail), header + len(data)) + bytes(52) +
                  pack('<qq', 0, len(props)))
        data += props + tail
    return summary(header, name_at, import_at, export_at) + name_table + b''.join(imports) + table + data


class AssetTests(unittest.TestCase):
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
