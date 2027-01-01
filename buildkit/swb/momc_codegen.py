"""The classes that Xcode writes for a Core Data model: `momc --action generate`. The model is XML, the classes are text, so nothing of Core Data is needed.

An entity with the code generation "class" gets a class and its properties, one with "category" only the properties. The names of the files are those that
swift-build expects. --dry-run prints them."""
import os
import plistlib
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

SCALARS = {'Integer 16': ('Int16', 'int16_t'), 'Integer 32': ('Int32', 'int32_t'), 'Integer 64': ('Int64', 'int64_t'), 'Double': ('Double', 'double'), 'Float': ('Float', 'float'),
           'Boolean': ('Bool', 'BOOL'), 'Date': ('TimeInterval', 'NSTimeInterval')}
OBJECTS = {**dict.fromkeys(SCALARS, ('NSNumber', 'NSNumber')), 'Decimal': ('NSDecimalNumber', 'NSDecimalNumber'), 'String': ('String', 'NSString'), 'Date': ('Date', 'NSDate'),
           'Binary': ('Data', 'NSData'), 'UUID': ('UUID', 'NSUUID'), 'URI': ('URL', 'NSURL'),
           'Composite': ('[String: Any]', 'NSDictionary <NSString *, id>')}
HEAD = '// Written by flb from the Core Data model. Changes here are lost.\n'


def model_file(path):
    """The XML of a model, or of the current version of a versioned one"""
    path = Path(path)
    if path.suffix == '.xcdatamodeld':
        current = path / '.xccurrentversion'
        name = plistlib.loads(current.read_bytes()).get('_XCCurrentVersionName') if current.is_file() else None
        path = path / name if name else sorted(path.glob('*.xcdatamodel'))[-1]
    if not (path / 'contents').is_file():
        raise ValueError('%s is a model of Xcode 3; open it once in a newer Xcode' % path)
    return path / 'contents'


def class_of(entity):
    """The class of its objects. An entity whose class nobody named has the general one."""
    return bare(entity is not None and entity.get('representedClassName') or 'NSManagedObject')


def bare(name):
    """The name of a class without its module"""
    return name.rpartition('.')[2]


def value_class(attribute, language):
    """The class of an attribute that is no plain number: 0 in Swift, 1 in Objective-C. Only a transformable one has the class that its author chose."""
    kind = attribute.get('attributeType')
    return bare(attribute.get('customClassName') or 'NSObject') if kind == 'Transformable' else OBJECTS.get(kind, ('NSObject', 'NSObject'))[language]


def scalar(attribute):
    """Whether a number is a plain Int16 or int16_t and no NSNumber. Models older than the choice do not say, and Xcode writes a plain one for them; a date only where it is asked for."""
    kind, asked = attribute.get('attributeType'), attribute.get('usesScalarValueType')
    return kind in SCALARS and (asked == 'YES' or asked is None and kind != 'Date')


def capital(name):
    return name[:1].upper() + name[1:]


class Model:
    def __init__(self, path):
        self.root = ET.parse(path).getroot()
        self.entities = {one.get('name'): one for one in self.root.findall('entity')}
        self.chosen = [one for one in self.entities.values() if one.get('codeGenerationType') in ('class', 'category') and one.get('representedClassName')]      # Xcode writes none without a name
        self.parents = {one.get('parentEntity') for one in self.entities.values()}

    def files(self):
        language = self.root.get('sourceLanguage', 'Swift')
        if self.chosen and language not in ('Swift', 'Objective-C'):
            raise ValueError('classes in %s are not supported' % language)
        make, made = self.swift if language == 'Swift' else self.objective_c, {}
        for entity in self.chosen:
            if not re.fullmatch(r'[^\W\d]\w*', class_of(entity)):
                raise ValueError('the class of the entity %s has a name that is none: %r' % (entity.get('name'), class_of(entity)))
            made.update(make(entity, class_of(entity), class_of(self.entities.get(entity.get('parentEntity')))))
        return made

    def properties(self, entity):
        """(kind, name, the entity or attribute it is about, many, ordered). Xcode writes nothing for a fetched property: its app declares it, with the class it wants."""
        for one in entity:
            if one.tag in ('attribute', 'relationship'):
                yield one.tag, one.get('name'), one, one.get('toMany') == 'YES', one.get('ordered') == 'YES'

    # ------------------------------------------------------------ Swift
    def swift(self, entity, name, parent):
        body, more, named = [], [], set()       # the classes of others as the model names them, with their module
        for kind, key, one, many, ordered in self.properties(entity):
            if kind == 'attribute':
                named |= {one.get('customClassName') or ''} if one.get('attributeType') == 'Transformable' else set()
                body.append('@NSManaged nonisolated public var %s: %s' % (key, SCALARS[one.get('attributeType')][0] if scalar(one) else value_class(one, 0) + '?'))
            else:
                target = self.entities.get(one.get('destinationEntity'))
                named |= {target.get('representedClassName') or ''} if target is not None else set()
                other, all_ = class_of(self.entities.get(one.get('destinationEntity'))), 'NSOrderedSet' if ordered else 'NSSet'
                body.append('@NSManaged nonisolated public var %s: %s?' % (key, all_ if many else other))
                if many:
                    word = capital(key)
                    calls = [('add%sObject:' % word, 'addTo%s(_ value: %s)' % (word, other)), ('remove%sObject:' % word, 'removeFrom%s(_ value: %s)' % (word, other)),
                             ('add%s:' % word, 'addTo%s(_ values: %s)' % (word, all_)), ('remove%s:' % word, 'removeFrom%s(_ values: %s)' % (word, all_))]
                    if ordered:
                        calls += [('insertObject:in%sAtIndex:' % word, 'insertInto%s(_ value: %s, at idx: Int)' % (word, other)),
                                  ('removeObjectFrom%sAtIndex:' % word, 'removeFrom%s(at idx: Int)' % word),
                                  ('insert%s:atIndexes:' % word, 'insertInto%s(_ values: [%s], at indexes: NSIndexSet)' % (word, other)),
                                  ('remove%sAtIndexes:' % word, 'removeFrom%s(at indexes: NSIndexSet)' % word),
                                  ('replaceObjectIn%sAtIndex:withObject:' % word, 'replace%s(at idx: Int, with value: %s)' % (word, other)),
                                  ('replace%sAtIndexes:with%s:' % (word, word), 'replace%s(at indexes: NSIndexSet, with values: [%s])' % (word, other))]
                    more += ['', 'extension %s {' % name, *('    @objc(%s) @NSManaged nonisolated public func %s' % call for call in calls), '}']
        foundation = 'public ' if re.search(r'\b(Date|Data|UUID|URL|NS(Ordered)?Set|NS(Decimal)?Number|NSObject|TimeInterval)\b', ' '.join(body)) else ''       # Swift warns of one too many
        head = HEAD + '%simport Foundation\npublic import CoreData\n\n'
        lines = ['extension %s {' % name, '    @nonobjc public class func fetchRequest() -> NSFetchRequest<%s> {' % name,
                 '        NSFetchRequest<%s>(entityName: "%s")' % (name, entity.get('name')), '    }', '', *('    ' + line for line in body), '}', *more]
        if parent == 'NSManagedObject':
            lines += ['', 'extension %s: Identifiable {}' % name]
        modules = ''.join('import %s\n' % one for one in sorted({one.rpartition('.')[0] for one in named} - {''}))
        made = {name + '+CoreDataProperties.swift': head % foundation + (modules and modules + '\n') + '\n'.join(lines) + '\n'}
        if entity.get('codeGenerationType') == 'class':
            # A class "of the app's own module" is looked for as Module.Name, which is the name that Swift gives it by itself.
            plain = '' if '.' in entity.get('representedClassName', '') else '@objc(%s)\n' % name
            made[name + '+CoreDataClass.swift'] = head % '' + '%spublic class %s: %s {}\n' % (plain, name, parent)
        return made

    # ------------------------------------------------------------ Objective-C
    def objective_c(self, entity, name, parent):
        declared, accessors, dynamic, others, own = [], [], [], set(), entity.get('codeGenerationType') == 'class'
        for kind, key, one, many, ordered in self.properties(entity):
            dynamic.append('@dynamic %s;' % key)
            type_, only = one.get('attributeType'), 'readonly, ' if kind == 'attribute' and one.get('derived') == 'YES' else ''
            how = 'nullable, %snonatomic, %s' % (only, 'copy' if kind == 'attribute' and type_ in OBJECTS and type_ != 'Binary' else 'retain')
            if kind == 'attribute' and scalar(one):
                declared.append('@property (%snonatomic) %s %s;' % (only, SCALARS[type_][1], key))
            else:
                other = class_of(self.entities.get(one.get('destinationEntity'))) if kind == 'relationship' else value_class(one, 1)
                # Xcode also writes what is no name, such as [String], and then its own header does not compile.
                others |= {other} if (kind == 'relationship' or type_ not in OBJECTS) and re.fullmatch(r'\w+', other) else set()
                all_, word = 'NSOrderedSet<%s *>' % other if ordered else 'NSSet<%s *>' % other, capital(key)
                declared.append('@property (%s) %s *%s;' % (how, all_ if many else other, key))
                if many:
                    accessors += ['- (void)add%sObject:(%s *)value;' % (word, other), '- (void)remove%sObject:(%s *)value;' % (word, other),
                                 '- (void)add%s:(%s *)values;' % (word, all_), '- (void)remove%s:(%s *)values;' % (word, all_)]
                if many and ordered:
                    accessors += ['- (void)insertObject:(%s *)value in%sAtIndex:(NSUInteger)idx;' % (other, word), '- (void)removeObjectFrom%sAtIndex:(NSUInteger)idx;' % word,
                                 '- (void)insert%s:(NSArray<%s *> *)value atIndexes:(NSIndexSet *)indexes;' % (word, other), '- (void)remove%sAtIndexes:(NSIndexSet *)indexes;' % word,
                                 '- (void)replaceObjectIn%sAtIndex:(NSUInteger)idx withObject:(%s *)value;' % (word, other),
                                 '- (void)replace%sAtIndexes:(NSIndexSet *)indexes with%s:(NSArray<%s *> *)values;' % (word, word, other)]
        properties, made = name + '+CoreDataProperties', {}
        if own:
            # Those that the header knows: itself, and the classes above it, whose headers it has.
            known, up = {'NSManagedObject'}, entity
            while up is not None and class_of(up) not in known:
                known.add(class_of(up))
                up = self.entities.get(up.get('parentEntity'))
            ahead = '\n@class %s;\n' % ', '.join(sorted(others - known)) if others - known else ''
            above = '#import <CoreData/CoreData.h>\n' if parent == 'NSManagedObject' else '#import "%s%s.h"\n' % (parent, '+CoreDataClass' if any(class_of(one) == parent and one.get('codeGenerationType') == 'class' for one in self.chosen) else '')
            made[name + '+CoreDataClass.h'] = '%s#import <Foundation/Foundation.h>\n%s%s\n@interface %s : %s\n@end\n\n#import "%s.h"\n' % (HEAD, above, ahead, name, parent, properties)
            made[name + '+CoreDataClass.m'] = '%s#import "%s+CoreDataClass.h"\n\n@implementation %s\n@end\n' % (HEAD, name, name)
        request = '+ (NSFetchRequest<%s *> *)fetchRequest' % name
        made[properties + '.h'] = '%s#import "%s.h"\n\nNS_ASSUME_NONNULL_BEGIN\n\n@interface %s (CoreDataProperties)\n%s%s;\n%s\n@end\n%s\nNS_ASSUME_NONNULL_END\n' % (
            HEAD, name + '+CoreDataClass' if own else name, name, request, '' if entity.get('name') in self.parents else ' NS_SWIFT_NAME(fetchRequest())', '\n'.join(declared),
            # Core Data makes these methods while the app runs. In a category of their own nobody misses their implementation.
            '\n@interface %s (CoreDataGeneratedAccessors)\n%s\n@end\n' % (name, '\n'.join(accessors)) if accessors else '')
        made[properties + '.m'] = '%s#import "%s.h"\n\n@implementation %s (CoreDataProperties)\n%s {\n    return [NSFetchRequest fetchRequestWithEntityName:@"%s"];\n}\n%s\n@end\n' % (
            HEAD, properties, name, request, entity.get('name'), '\n'.join(dynamic))
        return made


def main(words):
    paths, rest = [], iter(words)
    for word in rest:
        if word in ('--module', '--action', '--swift-version', '--sdkroot') or re.fullmatch(r'--\w+-deployment-target', word):
            next(rest)
        elif not word.startswith('-'):
            paths.append(word)
    source, folder = paths
    model = Model(model_file(source))
    made = model.files()
    whole = Path(source).stem + '+CoreDataModel'
    if made and model.root.get('sourceLanguage', 'Swift') == 'Swift':        # one more file that swift-build expects of Xcode's momc
        word = re.sub('[^A-Za-z]', '', unicodedata.normalize('NFD', whole[:-len('+CoreDataModel')]))
        made[whole + '.swift'] = HEAD + 'public import Foundation\npublic import CoreData\n\npublic typealias %sFoundationFrameworkSet = NSSet\npublic typealias %sCoreDataFrameworkManagedObject = NSManagedObject\n' % (word, word)
    elif made:                                                               # and the header of all classes, that an app of Objective-C may import
        heads = [class_of(one) + ('+CoreDataClass' if one.get('codeGenerationType') == 'class' else '+CoreDataProperties') for one in model.chosen]
        made[whole + '.h'] = HEAD + '#import <Foundation/Foundation.h>\n#import <CoreData/CoreData.h>\n\n' + ''.join('#import "%s.h"\n' % one for one in heads)
        made[whole + '.m'] = HEAD + '#import "%s.h"\n' % whole
    for name, text in sorted(made.items()):
        path = Path(os.path.abspath(folder)) / name
        if '--dry-run' in words:
            print(path)
        elif not path.is_file() or path.read_text() != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
