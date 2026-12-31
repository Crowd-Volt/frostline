"""What Xcode calls each kind of file, by its ending. Needed for files that a project lists without a type, and for synchronized folders, which list none."""
import os

FILES = {
    '.swift': 'sourcecode.swift', '.m': 'sourcecode.c.objc', '.mm': 'sourcecode.cpp.objcpp', '.c': 'sourcecode.c.c', '.cpp': 'sourcecode.cpp.cpp',
    '.cc': 'sourcecode.cpp.cpp', '.cxx': 'sourcecode.cpp.cpp', '.cp': 'sourcecode.cpp.cpp', '.c++': 'sourcecode.cpp.cpp', '.tcc': 'sourcecode.cpp.cpp', '.C': 'sourcecode.cpp.cpp',
    '.M': 'sourcecode.cpp.objcpp', '.i': 'sourcecode.c.c.preprocessed', '.mi': 'sourcecode.c.objc.preprocessed', '.ii': 'sourcecode.cpp.cpp.preprocessed',
    '.mii': 'sourcecode.cpp.objcpp.preprocessed', '.s': 'sourcecode.asm', '.asm': 'sourcecode.asm.asm', '.d': 'sourcecode.dtrace', '.defs': 'sourcecode.mig', '.mig': 'sourcecode.mig',
    **dict.fromkeys(('.l', '.lm', '.lmm', '.lpp', '.lp', '.lxx'), 'sourcecode.lex'), **dict.fromkeys(('.y', '.ym', '.ymm', '.ypp', '.yp', '.yxx', '.yy'), 'sourcecode.yacc'),
    '.h': 'sourcecode.c.h', '.pch': 'sourcecode.c.h', **dict.fromkeys(('.hpp', '.hp', '.hxx', '.h++', '.H', '.pch++', '.hh', '.ipp'), 'sourcecode.cpp.h'),
    '.metal': 'sourcecode.metal', '.modulemap': 'sourcecode.module-map', '.storyboard': 'file.storyboard', '.xib': 'file.xib', '.xcassets': 'folder.assetcatalog',
    '.xcdatamodeld': 'wrapper.xcdatamodeld', '.xcmappingmodel': 'wrapper.xcmappingmodel', '.icon': 'folder.iconcomposer.icon',
    '.plist': 'text.plist.xml', '.strings': 'text.plist.strings', '.stringsdict': 'text.plist.stringsdict', '.xcstrings': 'text.json.xcstrings',
    '.entitlements': 'text.plist.entitlements', '.xcprivacy': 'text.xml', '.xcconfig': 'text.xcconfig', '.storekit': 'text.json', '.json': 'text.json',
    '.xcappextensionpoints': 'text.plist.xcappextensionpoints', '.yml': 'text.yaml', '.yaml': 'text.yaml', '.txt': 'text', '.md': 'net.daringfireball.markdown', '.html': 'text.html', '.htm': 'text.html', '.css': 'text.css',
    '.js': 'sourcecode.javascript', '.svg': 'text.svg', '.sh': 'text.script.sh', '.py': 'text.script.python', '.rb': 'text.script.ruby',
    '.png': 'image.png', '.jpg': 'image.jpeg', '.jpeg': 'image.jpeg', '.gif': 'image.gif', '.heic': 'image.heic', '.webp': 'image.webp', '.pdf': 'image.pdf',
    '.wav': 'audio.wav', '.mp3': 'audio.mp3', '.m4a': 'audio.m4a', '.caf': 'audio.caf', '.aiff': 'audio.aiff', '.mp4': 'video.mp4', '.m4v': 'video.mp4', '.mov': 'video.quicktime',
    '.a': 'archive.ar', '.dylib': 'compiled.mach-o.dylib', '.tbd': 'sourcecode.text-based-dylib-definition', '.app': 'wrapper.application', '.framework': 'wrapper.framework', '.xcframework': 'wrapper.xcframework',
    '.intentdefinition': 'file.intentdefinition', '.mlmodel': 'file.mlmodel', '.mlkitmodel': 'file.mlmodel', '.dae': 'text.xml.dae', '.mlpackage': 'folder.mlpackage', '.sks': 'file.sks'}
# folders that count as one file
FOLDERS = {
    '.xcassets': 'folder.assetcatalog', '.xcdatamodeld': 'wrapper.xcdatamodeld', '.xcdatamodel': 'wrapper.xcdatamodel', '.xcmappingmodel': 'wrapper.xcmappingmodel',
    '.bundle': 'wrapper.plug-in', '.framework': 'wrapper.framework', '.xcframework': 'wrapper.xcframework', '.app': 'wrapper.application', '.appex': 'wrapper.app-extension',
    '.scnassets': 'wrapper.scnassets', '.docc': 'folder.documentationcatalog', '.icon': 'folder.iconcomposer.icon', '.rcproject': 'file.rcproject',
    '.mlpackage': 'folder.mlpackage', '.playground': 'file.playground', '.xcstickers': 'folder.stickers', '.spriteatlas': 'folder.skatlas', '.atlas': 'folder.skatlas',
    '.mlmodelc': 'folder.mlmodelc', '.xcodeproj': 'wrapper.pb-project', '.storyboardc': 'wrapper.storyboardc', '.swiftpm': 'folder', '.help': 'folder'}
COMPILED = {
    'sourcecode.swift', 'sourcecode.c.objc', 'sourcecode.cpp.objcpp', 'sourcecode.c.c', 'sourcecode.cpp.cpp', 'sourcecode.metal', 'sourcecode.asm',
    'sourcecode.c.c.preprocessed', 'sourcecode.c.objc.preprocessed', 'sourcecode.cpp.cpp.preprocessed', 'sourcecode.cpp.objcpp.preprocessed', 'sourcecode.asm.asm',
    'sourcecode.dtrace', 'sourcecode.mig', 'sourcecode.lex', 'sourcecode.yacc',
    'wrapper.xcdatamodeld', 'wrapper.xcdatamodel', 'wrapper.xcmappingmodel', 'file.intentdefinition', 'file.mlmodel', 'folder.mlpackage',
    'folder.documentationcatalog', 'file.rcproject'}
# What is linked, and the setting in which the linker is told its folder. An .xcframework needs none: the engine takes the part that fits out of it.
LINKED = {'wrapper.framework': 'FRAMEWORK_SEARCH_PATHS', 'archive.ar': 'LIBRARY_SEARCH_PATHS', 'compiled.mach-o.dylib': 'LIBRARY_SEARCH_PATHS',
          'sourcecode.text-based-dylib-definition': 'LIBRARY_SEARCH_PATHS', 'wrapper.xcframework': None}
HEADERS = {'sourcecode.c.h', 'sourcecode.cpp.h'}
NEVER_IN_THE_PRODUCT = {'text.plist.entitlements', 'wrapper.pb-project'}
# Some project generators write this name for an Icon Composer document
ALIASES = {'wrapper.icon': 'folder.iconcomposer.icon'}


def by_name(name, folder=False):
    """The type of a file called NAME, or of a folder: None for a plain one"""
    ending = os.path.splitext(name)[1]
    if folder:
        return FOLDERS.get(ending.lower())
    return FILES.get(ending) or FILES.get(ending.lower(), 'file')            # a.C is C++ and a.c is C, but a.CPP is a.cpp


def of(one):
    """The type of a file reference of a project file"""
    said = next((value for value in (one.get('explicitFileType'), one.get('lastKnownFileType')) if value not in (None, '', 'undefined', 'unknown')), None)
    return ALIASES.get(said, said) if said else by_name(one.get('path') or one.get('name') or '')


def classes(kind, attributes):
    """Whom the classes are for that a build makes from a file of KIND, or None when it makes none: an intent definition's are public and a model's belong to the project, unless
    the file's ATTRIBUTES in its target say otherwise. swift-build makes none on its own."""
    if kind == 'file.intentdefinition':
        for word, whom in (('NoIntentClassGeneration', 'no_codegen'), ('no_codegen', 'no_codegen'), ('project_codegen', 'project'), ('private_codegen', 'private'), ('Private', 'private')):
            if word in attributes:
                return whom
        return 'public'
    if kind in ('file.mlmodel', 'folder.mlpackage'):
        return 'public' if 'Public' in attributes else 'private' if 'Private' in attributes else 'project'
    return None
