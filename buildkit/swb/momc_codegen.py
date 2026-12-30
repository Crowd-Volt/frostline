"""The classes that Xcode writes for a Core Data model: `momc --action generate`. The model is XML, the classes are text, so nothing of Core Data is needed.

An entity with the code generation "class" gets a class and its properties, one with "category" only the properties. The names of the files are those that
swift-build expects. --dry-run prints them."""
import os
import plistlib
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SCALARS = {'Integer 16': ('Int16', 'int16_t'), 'Integer 32': ('Int32', 'int32_t'), 'Integer 64': ('Int64', 'int64_t'), 'Double': ('Double', 'double'), 'Float': ('Float', 'float'),
           'Boolean': ('Bool', 'BOOL')}
OBJECTS = {**dict.fromkeys(SCALARS, ('NSNumber', 'NSNumber')), 'Decimal': ('NSDecimalNumber', 'NSDecimalNumber'), 'String': ('String', 'NSString'), 'Date': ('Date', 'NSDate'),
           'Binary': ('Data', 'NSData'), 'UUID': ('UUID', 'NSUUID'), 'URI': ('URL', 'NSURL'), 'ObjectID': ('NSManagedObjectID', 'NSManagedObjectID')}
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
    return 'NSManagedObject' if entity is None else (entity.get('representedClassName') or entity.get('name')).rpartition('.')[2]


def capital(name):
    return name[:1].upper() + name[1:]


class Model:
    def __init__(self, path):
        self.root = ET.parse(path).getroot()
        self.entities = {one.get('name'): one for one in self.root.findall('entity')}
        self.chosen = [one for one in self.entities.values() if one.get('codeGenerationType') in ('class', 'category')]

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
        """(kind, name, the entity or attribute it is about, many, ordered)"""
        for one in entity:
            if one.tag in ('attribute', 'relationship', 'fetchedProperty'):
                yield one.tag, one.get('name'), one, one.get('toMany') == 'YES', one.get('ordered') == 'YES'

    # ------------------------------------------------------------ Swift
    def swift(self, entity, name, parent):
        body, more = [], []
        for kind, key, one, many, ordered in self.properties(entity):
            if kind == 'attribute':
                scalar, type_ = one.get('usesScalarValueType') == 'YES', one.get('attributeType')
                text = one.get('customClassName') or 'NSObject' if type_ == 'Transformable' else OBJECTS.get(type_, ('NSObject',))[0]
                body.append('@NSManaged public var %s: %s' % (key, SCALARS[type_][0] if scalar and type_ in SCALARS else text + '?'))
            elif kind == 'fetchedProperty':
                body.append('@NSManaged public var %s: [NSFetchRequestResult]' % key)
            else:
                other, all_ = class_of(self.entities.get(one.get('destinationEntity'))), 'NSOrderedSet' if ordered else 'NSSet'
                body.append('@NSManaged public var %s: %s?' % (key, all_ if many else other))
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
                    more += ['', 'extension %s {' % name, *('    @objc(%s) @NSManaged public func %s' % call for call in calls), '}']
        foundation = 'public ' if re.search(r'\b(Date|Data|UUID|URL|NS(Ordered)?Set|NS(Decimal)?Number|NSObject)\b', ' '.join(body)) else ''       # Swift warns of one too many
        head = HEAD + '%simport Foundation\npublic import CoreData\n\n'
        lines = ['extension %s {' % name, '    @nonobjc public class func fetchRequest() -> NSFetchRequest<%s> {' % name,
                 '        NSFetchRequest<%s>(entityName: "%s")' % (name, entity.get('name')), '    }', '', *('    ' + line for line in body), '}', *more]
        if parent == 'NSManagedObject':
            lines += ['', 'extension %s: Identifiable {}' % name]
        made = {name + '+CoreDataProperties.swift': head % foundation + '\n'.join(lines) + '\n'}
        if entity.get('codeGenerationType') == 'class':
            made[name + '+CoreDataClass.swift'] = head % '' + '@objc(%s)\npublic class %s: %s {}\n' % (name, name, parent)
        return made

    # ------------------------------------------------------------ Objective-C
    def objective_c(self, entity, name, parent):
        declared, dynamic, others, own = [], [], set(), entity.get('codeGenerationType') == 'class'
        for kind, key, one, many, ordered in self.properties(entity):
            dynamic.append('@dynamic %s;' % key)
            type_, how = one.get('attributeType'), 'nullable, nonatomic, retain'
            if kind == 'attribute' and one.get('usesScalarValueType') == 'YES' and type_ in SCALARS:
                declared.append('@property (nonatomic) %s %s;' % (SCALARS[type_][1], key))
            elif kind == 'fetchedProperty':
                declared.append('@property (%s) NSArray *%s;' % (how, key))
            else:
                other = class_of(self.entities.get(one.get('destinationEntity'))) if kind == 'relationship' else \
                    one.get('customClassName') or 'NSObject' if type_ == 'Transformable' else OBJECTS.get(type_, ('', 'NSObject'))[1]
                others.add(other)
                all_, word = 'NSOrderedSet<%s *>' % other if ordered else 'NSSet<%s *>' % other, capital(key)
                declared.append('@property (%s) %s *%s;' % (how, all_ if many else other, key))
                if many:
                    declared += ['- (void)add%sObject:(%s *)value;' % (word, other), '- (void)remove%sObject:(%s *)value;' % (word, other),
                                 '- (void)add%s:(%s *)values;' % (word, all_), '- (void)remove%s:(%s *)values;' % (word, all_)]
                if many and ordered:
                    declared += ['- (void)insertObject:(%s *)value in%sAtIndex:(NSUInteger)index;' % (other, word), '- (void)removeObjectFrom%sAtIndex:(NSUInteger)index;' % word,
                                 '- (void)insert%s:(NSArray<%s *> *)values atIndexes:(NSIndexSet *)indexes;' % (word, other), '- (void)remove%sAtIndexes:(NSIndexSet *)indexes;' % word,
                                 '- (void)replaceObjectIn%sAtIndex:(NSUInteger)index withObject:(%s *)value;' % (word, other),
                                 '- (void)replace%sAtIndexes:(NSIndexSet *)indexes with%s:(NSArray<%s *> *)values;' % (word, word, other)]
        properties, made = name + '+CoreDataProperties', {}
        if own:
            above = '' if parent == 'NSManagedObject' else '#import "%s%s.h"\n' % (parent, '+CoreDataClass' if any(class_of(one) == parent and one.get('codeGenerationType') == 'class' for one in self.chosen) else '')
            made[name + '+CoreDataClass.h'] = '%s#import <CoreData/CoreData.h>\n%s\n@interface %s : %s\n@end\n\n#import "%s.h"\n' % (HEAD, above, name, parent, properties)
            made[name + '+CoreDataClass.m'] = '%s#import "%s+CoreDataClass.h"\n\n@implementation %s\n@end\n' % (HEAD, name, name)
        request = '+ (NSFetchRequest<%s *> *)fetchRequest' % name
        made[properties + '.h'] = '%s#import "%s.h"\n%s\n@interface %s (CoreDataProperties)\n%s;\n%s\n@end\n' % (
            HEAD, name + '+CoreDataClass' if own else name, ''.join('@class %s;\n' % one for one in sorted(others - {name})), name, request, '\n'.join(declared))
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
    if made and model.root.get('sourceLanguage', 'Swift') == 'Swift':        # one more file that swift-build expects of Xcode's momc
        made[Path(source).stem + '+CoreDataModel.swift'] = HEAD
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
