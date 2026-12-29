"""An .xcworkspace: a list of projects and packages that are built together. CocoaPods makes one of the app's project and its own, Pods.xcodeproj."""
import hashlib
import os
import sys
from xml.etree import ElementTree

import pbx

LOCK = 'xcshareddata/swiftpm/Package.resolved'


def members(workspace):
    """The paths that WORKSPACE lists, in its order. A path counts from the group it stands in, or from the workspace's own folder."""
    base = os.path.dirname(os.path.abspath(workspace))
    try:
        root = ElementTree.parse(os.path.join(workspace, 'contents.xcworkspacedata')).getroot()
    except (OSError, ElementTree.ParseError) as error:
        raise pbx.NotAProject('%s is no Xcode workspace: %s' % (workspace, error)) from error
    found = []

    def walk(group, folder):
        for one in group:
            kind, _, path = one.get('location', '').partition(':')
            path = os.path.normpath(os.path.join({'container': base, 'absolute': '/'}.get(kind, folder), path))
            if one.tag == 'Group':
                walk(one, path)
            elif one.tag == 'FileRef':
                found.append(path)
    walk(root, base)
    return found


def projects(workspace):
    """Its projects. One that is not there is left out and said, as Xcode shows it in red and builds the others."""
    found = []
    for path in dict.fromkeys(one for one in members(workspace) if one.endswith('.xcodeproj')):
        if os.path.isdir(path):
            found.append(path)
        else:
            print('warning: the workspace lists %s, which is not there; the others are built' % path, file=sys.stderr)
    if not found:
        raise pbx.NotAProject('%s holds no Xcode project' % workspace)
    return found


def packages(workspace):
    """Its folders that are Swift packages. Xcode takes them instead of published packages of the same name."""
    return [one for one in members(workspace) if os.path.isfile(os.path.join(one, 'Package.swift'))]


def defined(value):
    """The identifiers that an object of swift-build's gives to itself and to what is in it. A dependency's is that of another object."""
    found, waiting = set(), [value]
    while waiting:
        one = waiting.pop()
        if isinstance(one, dict):
            found |= {one['guid']} if 'guid' in one else set()
            waiting += [each for key, each in one.items() if key != 'dependencies']
        elif isinstance(one, list):
            waiting += one
    return found


def renamed(value, names):
    if isinstance(value, dict):
        return {key: renamed(one, names) for key, one in value.items()}
    if isinstance(value, list):
        return [renamed(one, names) for one in value]
    return names.get(value, value) if isinstance(value, str) else value


def apart(contents, path, known):
    """CONTENTS, the objects of the project PATH, with other names for the identifiers that a project before it has too: a project that was made as a copy of another
    keeps them, and Xcode tells them apart. KNOWN, {identifier: project}, is filled."""
    mine = defined(contents)
    twice = {one for one in mine if known.setdefault(one, path) != path}
    if not twice:
        return contents
    mark = hashlib.sha256(path.encode()).hexdigest()[:12]
    names = {one: '%s-%s' % (one, mark) for one in twice}
    known.update({name: path for name in names.values()})
    return renamed(contents, names)
