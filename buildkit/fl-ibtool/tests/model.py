"""model.py FILE.mom: what a compiled Core Data model says in predicates and expressions, one line each, for smoke.sh. The same words come out of the files of Xcode's momc."""
import plistlib
import sys

archive = plistlib.load(open(sys.argv[1], 'rb'))
OPERATORS = {0: '<', 1: '<=', 2: '>', 3: '>=', 4: '==', 5: '!=', 6: 'matches', 7: 'like', 8: 'begins', 9: 'ends', 10: 'in', 99: 'contains', 100: 'between'}


def at(value):
    return archive['$objects'][value.data] if isinstance(value, plistlib.UID) else value


def kind(one):
    return at(one['$class'])['$classname'] if isinstance(one, dict) and '$class' in one else ''


def items(one):
    one = at(one)
    return dict(zip(map(at, one['NS.keys']), map(at, one['NS.objects']))) if 'NS.keys' in one else [at(each) for each in one['NS.objects']]


def text(one):
    one = at(one)
    name = kind(one).replace('NS', '')
    if name == 'KeyPathExpression':
        place, inside = at(one['NSOperand']), items(one['NSArguments'])[0]
        path = at(inside['NSKeyPath']) if 'NSKeyPath' in inside else text(inside)
        return '%s:%s' % (at(one['NSSelectorName']).rstrip(':').replace('valueFor', ''), path) if kind(place) == 'NSSelfExpression' else '(%s).%s' % (text(place), path)
    if name == 'FunctionExpression':
        return '%s(%s)' % (at(one['NSSelectorName']), ', '.join(map(text, items(one['NSArguments']))))
    if name == 'ConstantValueExpression':
        value = at(one.get('NSConstantValue'))
        return 'nil' if 'NSConstantValue' not in one else 'date %r' % value['NS.time'] if kind(value) == 'NSDate' else repr(value)
    if name == 'VariableExpression':
        return '$' + at(one['NSVariable'])
    if name == 'AggregateExpression':
        return '{%s}' % ', '.join(map(text, items(one['NSCollection'])))
    if name == 'SubqueryExpression':
        return 'subquery(%s, %s, %s)' % (text(one['NSExpression']), at(one['NSVariable']), text(one['NSSubpredicate']))
    if name == 'CompoundPredicate':
        return '%s(%s)' % (('not', 'and', 'or')[at(one['NSCompoundPredicateType'])], ', '.join(map(text, items(one['NSSubpredicates']))))
    if name == 'ComparisonPredicate':
        how = at(one['NSPredicateOperator'])
        options, which = at(how.get('NSOptions', how.get('NSFlags', 0))), at(how.get('NSModifier', 0))
        return '%s%s %s%s %s' % (('', 'all ', 'any ')[which], text(one['NSLeftExpression']), OPERATORS[at(how['NSOperatorType'])], options or '', text(one['NSRightExpression']))
    return name or repr(one)


model = at(archive['$top']['root'])
for name, entity in sorted(items(model['NSEntities']).items()):
    print('entity', name, 'shown as', text(entity['NSCoreSpotlightDisplayName']) if 'NSCoreSpotlightDisplayName' in entity else 'nothing')
    for key, one in sorted(items(entity['NSProperties']).items()):
        said = [kind(one)]
        if 'NSDerivationExpression' in one:
            said.append(text(one['NSDerivationExpression']))
        if 'NSCompositeElements' in one or kind(one) == 'NSCompositeAttributeDescription':
            said += [at(part['NSPropertyName']) for word, value in sorted(one.items()) if word.startswith('NS') and 'lements' in word for part in items(value)]
        said += [text(each) for each in items(one['NSValidationPredicates'])] if 'NSValidationPredicates' in one and at(one['NSValidationPredicates']) != '$null' else []
        if 'NSFetchRequest' in one:
            said.append(text(at(one['NSFetchRequest'])['NSPredicate']))
        print('  ' + ' | '.join([key, *said]))
    for index in items(entity['NSFetchIndexDescriptions']) if 'NSFetchIndexDescriptions' in entity else []:
        print('  index', at(index['NSIndexName']), 'where', text(index['NSPartialIndexPredicate']))
for name, one in sorted(items(model['NSFetchRequestTemplates']).items()):
    print('request', name, 'for', at(at(one['NSEntity'])['NSEntityName']), 'limit', one['NSFetchLimit'], 'type', one['NSResultType'], 'flags', one['NSFetchRequestFlags'], '|', text(one['NSPredicate']))
