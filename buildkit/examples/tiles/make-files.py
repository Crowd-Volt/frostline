#!/usr/bin/env python3
"""Write the files of this example that no person would write by hand: two models, a scene with its picture, and an intent definition.
usage: make-files.py    (before the first build: the models and the picture are not in the repository; again after a change here)"""
import json
import plistlib
import shutil
import struct
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent / 'Tiles'


# ---------------------------------------------------------------- Core ML: y = weight * x + offset
# The numbers of the fields are those of the format as Apple publishes it (Model.proto, FeatureTypes.proto, GLMRegressor.proto).
def varint(value):
    out = bytearray()
    while value > 127:
        out.append(value & 127 | 128)
        value >>= 7
    return bytes([*out, value])


def field(number, value):
    if isinstance(value, int):
        return varint(number * 8) + varint(value)
    return varint(number * 8 + 2) + varint(len(value)) + value


def line(weight, offset, version=1):
    number = field(2, b'')                                                       # FeatureType.doubleType
    x, y = (field(1, name) + field(2, words) + field(3, number) for name, words in ((b'x', b'A number'), (b'y', b'The line at x')))
    about = field(1, x) + field(10, y) + field(11, b'y') + field(100, field(1, b'A line'))
    regressor = field(1, field(1, struct.pack('<d', weight))) + field(2, struct.pack('<d', offset))
    return field(1, version) + field(2, about) + field(300, regressor)


def package(path, model):
    shutil.rmtree(path, ignore_errors=True)
    (path / 'Data/com.apple.CoreML').mkdir(parents=True)
    (path / 'Data/com.apple.CoreML/model.mlmodel').write_bytes(model)
    name = '0B9C1F3E-7A55-4E7A-9C1D-2F64A1B0C3D8'
    (path / 'Manifest.json').write_text(json.dumps({'fileFormatVersion': '1.0.0', 'itemInfoEntries': {name: {
        'author': 'com.apple.CoreML', 'description': 'CoreML Model Specification', 'name': 'model.mlmodel', 'path': 'com.apple.CoreML/model.mlmodel'}}, 'rootModelIdentifier': name}, indent=2) + '\n')


# ---------------------------------------------------------------- SceneKit: a house on a meadow
def png(path, side, colour):
    rows = b''.join(b'\0' + b''.join(bytes(colour(x, y)) for x in range(side)) for y in range(side))
    part = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + part(b'IHDR', struct.pack('>IIBBBBB', side, side, 8, 2, 0, 0, 0)) + part(b'IDAT', zlib.compress(rows, 9)) + part(b'IEND', b''))


def source(name, stride, values, names):
    params = ''.join('<param name="%s" type="float"/>' % one for one in names)
    return '<source id="%s"><float_array id="%s-array" count="%d">%s</float_array><technique_common><accessor source="#%s-array" count="%d" stride="%d">%s</accessor></technique_common></source>' % (
        name, name, len(values), ' '.join('%g' % v for v in values), name, len(values) // stride, stride, params)


def box(name, size, low=0.0):
    """A box of SIZE that stands on LOW, with normals and texture coordinates"""
    points, normals, triangles = [], [], []
    for axis in range(3):
        for side in (-1, 1):
            u, v = (axis + 1) % 3, (axis + 2) % 3
            first = len(points)
            for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                corner = [0, 0, 0]
                corner[axis], corner[u], corner[v] = side, a * side, b
                points.append([corner[0] * size[0] / 2, low + (corner[1] + 1) * size[1] / 2, corner[2] * size[2] / 2])
            normals.append([side if one == axis else 0 for one in range(3)])
            triangles += [(first + k, len(normals) - 1, k) for k in (0, 1, 2, 0, 2, 3)]
    return shape(name, points, normals, triangles)


def roof(name, size, low):
    x, y, z = size[0] / 2, low + size[1], size[2] / 2
    points = [[-x, low, z], [x, low, z], [x, low, -z], [-x, low, -z], [0, y, 0]]
    normals = [[0, .7, .7], [.7, .7, 0], [0, .7, -.7], [-.7, .7, 0], [0, -1, 0]]
    triangles = [(one, side, corner) for side in range(4) for corner, one in enumerate((side, (side + 1) % 4, 4))] + [(one, 4, corner) for corner, one in enumerate((0, 3, 2, 0, 2, 1))]
    return shape(name, points, normals, [(a, b, c % 4) for a, b, c in triangles])


def shape(name, points, normals, triangles):
    flat = lambda rows: [value for row in rows for value in row]
    return ('<geometry id="%s-shape" name="%s"><mesh>%s%s%s<vertices id="%s-vertices"><input semantic="POSITION" source="#%s-points"/></vertices>'
            '<triangles material="paint" count="%d"><input semantic="VERTEX" source="#%s-vertices" offset="0"/><input semantic="NORMAL" source="#%s-normals" offset="1"/>'
            '<input semantic="TEXCOORD" source="#%s-uv" offset="2" set="0"/><p>%s</p></triangles></mesh></geometry>') % (
        name, name, source(name + '-points', 3, flat(points), 'XYZ'), source(name + '-normals', 3, flat(normals), 'XYZ'), source(name + '-uv', 2, [0, 0, 1, 0, 1, 1, 0, 1], 'ST'),
        name, name, len(triangles) // 3, name, name, name, ' '.join('%d %d %d' % one for one in triangles))


def paint(name, words):
    return '<effect id="%s-effect"><profile_COMMON>%s</profile_COMMON></effect>' % (name, words)


def colour(*rgb):
    return '<technique sid="common"><lambert><diffuse><color sid="diffuse">%g %g %g 1</color></diffuse></lambert></technique>' % rgb


def house():
    parts = {'walls': (box('walls', (2, 1.5, 2)), colour(.9, .8, .6)), 'roof': (roof('roof', (2.6, 1, 2.6), 1.5), colour(.8, .2, .15)), 'door': (box('door', (.5, 1, .1)), colour(.35, .2, .1)),
             'meadow': (box('meadow', (6, .1, 6), -.1), '<newparam sid="surface"><surface type="2D"><init_from>grass</init_from></surface></newparam><newparam sid="sampler"><sampler2D><source>surface</source>'
                        '</sampler2D></newparam><technique sid="common"><lambert><diffuse><texture texture="sampler" texcoord="UV"/></diffuse></lambert></technique>'),
             'vane': (box('vane', (.8, .1, .05), 2.5), colour(.1, .1, .1))}
    places = {'door': '<translate sid="place">0 0 1.03</translate>', 'vane': '<rotate sid="spin">0 1 0 0</rotate>'}
    nodes = ''.join('<node id="%s" name="%s">%s<instance_geometry url="#%s-shape"><bind_material><technique_common><instance_material symbol="paint" target="#%s-paint">'
                    '<bind_vertex_input semantic="UV" input_semantic="TEXCOORD" input_set="0"/></instance_material></technique_common></bind_material></instance_geometry></node>' % (n, n, places.get(n, ''), n, n) for n in parts)
    spin = source('spin-time', 1, [0, 1, 2], ['TIME']) + source('spin-angle', 1, [0, 120, 240], ['ANGLE']) + (
        '<source id="spin-kind"><Name_array id="spin-kind-array" count="3">LINEAR LINEAR LINEAR</Name_array><technique_common><accessor source="#spin-kind-array" count="3" stride="1"><param name="INTERPOLATION" type="name"/></accessor></technique_common></source>'
        '<sampler id="spin-sampler"><input semantic="INPUT" source="#spin-time"/><input semantic="OUTPUT" source="#spin-angle"/><input semantic="INTERPOLATION" source="#spin-kind"/></sampler><channel source="#spin-sampler" target="vane/spin.ANGLE"/>')
    return ('<?xml version="1.0" encoding="utf-8"?>\n<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">\n<asset><created>2026-01-01T00:00:00Z</created><modified>2026-01-01T00:00:00Z</modified>'
            '<unit name="meter" meter="1"/><up_axis>Y_UP</up_axis></asset>\n<library_images><image id="grass" name="grass"><init_from>grass.png</init_from></image></library_images>\n<library_effects>%s</library_effects>\n<library_materials>%s</library_materials>\n'
            '<library_geometries>\n%s\n</library_geometries>\n<library_cameras><camera id="eye-lens" name="eye-lens"><optics><technique_common><perspective><yfov sid="yfov">45</yfov><aspect_ratio>1</aspect_ratio><znear>0.1</znear><zfar>50</zfar></perspective></technique_common></optics></camera></library_cameras>\n'
            '<library_lights><light id="sky" name="sky"><technique_common><ambient><color>0.5 0.55 0.6</color></ambient></technique_common></light>'
            '<light id="sun" name="sun"><technique_common><directional><color>0.9 0.85 0.75</color></directional></technique_common></light></library_lights>\n'
            '<library_animations><animation id="spinning" name="spinning">%s</animation></library_animations>\n'
            '<library_visual_scenes><visual_scene id="scene" name="scene">\n%s<node id="eye" name="eye"><translate sid="place">0 1.6 7</translate><instance_camera url="#eye-lens"/></node>'
            '<node id="sky-node" name="sky-node"><instance_light url="#sky"/></node><node id="sun-node" name="sun-node"><rotate>0 1 0 30</rotate><rotate>1 0 0 -50</rotate><instance_light url="#sun"/></node>\n</visual_scene></library_visual_scenes>\n'
            '<scene><instance_visual_scene url="#scene"/></scene>\n</COLLADA>\n') % (
        '\n'.join(paint(n, words) for n, (_, words) in parts.items()), ''.join('<material id="%s-paint" name="%s-paint"><instance_effect url="#%s-effect"/></material>' % (n, n, n) for n in parts),
        '\n'.join(one for one, _ in parts.values()), spin, nodes)


# ---------------------------------------------------------------- an intent of SiriKit
def tea():
    def words(key, text, name):
        return {key: text, key + 'ID': name}

    def parameter(tag, name, title, kind, **more):
        return {'INIntentParameterConfigurable': True, **words('INIntentParameterDisplayName', title, 'tEa%03d' % tag), 'INIntentParameterDisplayPriority': tag, 'INIntentParameterName': name, 'INIntentParameterPromptDialogs': [
            {'INIntentParameterPromptDialogCustom': True, 'INIntentParameterPromptDialogType': 'Configuration'}, {'INIntentParameterPromptDialogCustom': True, 'INIntentParameterPromptDialogType': 'Primary'}],
            'INIntentParameterTag': tag, 'INIntentParameterType': kind, **more}
    space = 'tEa1lE'
    return {
        'INEnums': [{**words('INEnumDisplayName', 'Leaf', 'tEa100'), 'INEnumGeneratesHeader': True, 'INEnumName': 'Leaf', 'INEnumType': 'Regular', 'INEnumValues': [
            {**words('INEnumValueDisplayName', name, 'tEa1%02d' % at), **({'INEnumValueIndex': at} if at else {}), 'INEnumValueName': name} for at, name in enumerate(('unknown', 'green', 'oolong'))]}],
        'INIntentDefinitionModelVersion': '1.2', 'INIntentDefinitionNamespace': space, 'INIntentDefinitionSystemVersion': '25F71', 'INIntentDefinitionToolsBuildVersion': '17F113', 'INIntentDefinitionToolsVersion': '26.5',
        'INIntents': [{
            'INIntentCategory': 'order', 'INIntentConfigurable': True, **words('INIntentDescription', 'Orders tea', 'tEa001'), 'INIntentIneligibleForSuggestions': True, 'INIntentLastParameterTag': 3,
            'INIntentManagedParameterCombinations': {'leaf,cups,name': {'INIntentParameterCombinationSupportsBackgroundExecution': True, **words('INIntentParameterCombinationTitle', 'Order ${cups} cups of ${leaf} for ${name}', 'tEa002'), 'INIntentParameterCombinationUpdatesLinked': True}},
            'INIntentName': 'OrderTea', 'INIntentParameters': [
                parameter(1, 'leaf', 'Leaf', 'Integer', INIntentParameterEnumType='Leaf', INIntentParameterEnumTypeNamespace=space),
                parameter(2, 'cups', 'Cups', 'Integer', INIntentParameterMetadata={'INIntentParameterMetadataDefaultValue': 1, 'INIntentParameterMetadataMaximumValue': 9, 'INIntentParameterMetadataMinimumValue': 1, 'INIntentParameterMetadataType': 'Field'}),
                parameter(3, 'name', 'Name', 'String', INIntentParameterMetadata={'INIntentParameterMetadataCapitalization': 'Words', 'INIntentParameterMetadataDefaultValueID': 'tEa003'})],
            'INIntentResponse': {'INIntentResponseCodes': [{'INIntentResponseCodeName': 'success', 'INIntentResponseCodeSuccess': True}, {'INIntentResponseCodeName': 'failure'}]},
            **words('INIntentTitle', 'Order Tea', 'tEa004'), 'INIntentType': 'Custom', 'INIntentVerb': 'Order'}],
        'INTypes': []}


if __name__ == '__main__':
    (HERE / 'Halver.mlmodel').write_bytes(line(0.5, 0))
    package(HERE / 'Tripler.mlpackage', line(3, 1, version=6))
    (HERE / 'art.scnassets').mkdir(exist_ok=True)
    (HERE / 'art.scnassets/house.dae').write_text(house())
    png(HERE / 'art.scnassets/grass.png', 8, lambda x, y: (60 + 20 * ((x + y) % 2), 150 + 10 * (x % 3), 60))
    (HERE / 'Tea.intentdefinition').write_bytes(plistlib.dumps(tea()))
