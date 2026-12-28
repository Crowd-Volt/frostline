"""The schemes of an Xcode project or workspace: what `-scheme NAME` means.

A scheme is an XML file in xcshareddata/xcschemes of a project or a workspace, or in xcuserdata, where it is one person's own. It says which targets are built, in which
configuration, and what runs before and after a build. Where a project has no such file, Xcode makes a scheme for each of its targets and for each product of a package that
it links; `xcodebuild -scheme NAME` takes these too. made() says the same, and writes nothing into the project.

The actions of a build are scripts. When one before the build fails, the others before it still run, but nothing is built; one after the build that fails makes the whole a
failure too: so does Xcode 27. They run for `clean` too, with ACTION=clean, and begin in a folder for temporary files and not in the project's. Those of a scheme that is one
person's own do not run, because they came with somebody's folder and not with the project."""
import functools
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import pbx
import workspace

APPLICATION = 'com.apple.product-type.application'
TESTS = ('com.apple.product-type.bundle.unit-test', 'com.apple.product-type.bundle.ui-testing')
SCRIPT = 'Xcode.IDEStandardExecutionActionsCore.ExecutionActionType.ShellScriptAction'
# the part of a scheme that says in which configuration each action of xcodebuild builds
CONFIGURED = {'build': 'LaunchAction', 'run': 'LaunchAction', 'test': 'TestAction', 'build-for-testing': 'TestAction', 'profile': 'ProfileAction', 'analyze': 'AnalyzeAction', 'archive': 'ArchiveAction'}
DEFAULTS = {'ProfileAction': 'Release', 'ArchiveAction': 'Release'}


class Failed(ValueError):
    pass


def say(text):
    print(text, file=sys.stderr, flush=True)


once = functools.lru_cache(maxsize=None)(say)                         # `flb dev` asks before every build
project = functools.lru_cache(maxsize=None)(pbx.Project)             # one of ten megabytes takes seconds to read


def containers(path):
    """PATH, a project or a workspace, and the projects that the workspace lists"""
    return [str(path), *(workspace.projects(str(path)) if str(path).endswith('.xcworkspace') else [])]


def files(path):
    """{name: file} of the schemes of PATH. One of the workspace goes before one of a project in it, and a shared one before somebody's own."""
    found = {}
    for one in containers(path):
        for place in [one] if one.endswith('.xcworkspace') else [one, one + '/project.xcworkspace']:
            own = sorted(Path(place, 'xcuserdata').glob('*/xcschemes'))
            for folder in (Path(place, 'xcshareddata/xcschemes'), *own):
                for file in sorted(folder.glob('*.xcscheme')):
                    found.setdefault(file.stem, file)
    return found


def targets(path):
    """[(project, identifier, name, product type)] of all targets of PATH"""
    found = []
    for one in containers(path):
        if one.endswith('.xcodeproj'):
            found += [(one, identity, name, product) for identity, name, product, _ in project(one).targets()]
    return found


def products(path):
    """The products of packages that the projects of PATH link"""
    return sorted({one['productName'] for each in containers(path) if each.endswith('.xcodeproj') for one in project(each).o.values()
                   if one.get('isa') == 'XCSwiftPackageProductDependency' and one.get('productName') and not one['productName'].startswith('plugin:')})


def names(path):
    """What `xcodebuild -list` calls the schemes of PATH"""
    return sorted(files(path)) or sorted({name for _, _, name, _ in targets(path)} | set(products(path)))


def configurations(path):
    """([names of the configurations], the one that counts when nobody names one) of the project PATH"""
    one = project(str(path))
    listed = one.o[one.root['buildConfigurationList']]
    return [one.o[each]['name'] for each in listed['buildConfigurations']], listed.get('defaultConfigurationName', 'Release')


def has_configuration(path, name):
    """Raise when no project of PATH has a configuration NAME. The engine would take another one and say nothing."""
    known = []
    for one in containers(path):
        if one.endswith('.xcodeproj') and os.path.isdir(one):
            known += [each for each in configurations(one)[0] if each not in known]
    if name not in known:
        raise Failed('The %s named "%s" does not contain a build configuration named "%s". These are there: %s' % (kind(path), Path(path).stem, name, ', '.join(known) or 'none'))


def kind(path):
    return 'workspace' if str(path).endswith('.xcworkspace') else 'project'


def about(path):
    """What `xcodebuild -list` says about PATH: {kind, name, schemes}, and for a project {targets, configurations, default} too"""
    found = {'kind': kind(path), 'name': Path(path).stem, 'schemes': names(path)}
    if found['kind'] == 'project':
        try:
            known, default = configurations(path)
        except (KeyError, TypeError) as error:
            raise Failed('%s cannot be read: it has no %s' % (path, error)) from error
        found.update(targets=[name for _, _, name, _ in targets(path)], configurations=known, default=default)
    return found


def as_text(found):
    """FOUND, from about(), in the words of `xcodebuild -list`, line by line: Flutter's tool reads them"""
    said = ['Information about %s "%s":' % (found['kind'], found['name'])]
    for title, rows in (('Targets', found.get('targets')), ('Build Configurations', found.get('configurations')), ('Schemes', found['schemes'])):
        if rows is not None:
            said.append('    %s:\n%s\n' % (title, ''.join('        %s\n' % row for row in rows).rstrip('\n')))
        if rows is not None and title == 'Build Configurations':
            said.append('    If no build configuration is specified and -scheme is not passed then "%s" is used.\n' % found['default'])
    return '\n'.join(said)


def as_json(found):
    return json.dumps({found['kind']: {name: value for name, value in sorted(found.items()) if name not in ('kind', 'default')}}, indent=2, ensure_ascii=False)


def find(path, name):
    """The scheme NAME of PATH"""
    file = files(path).get(name)
    if file:
        return Scheme(name, path, file)
    mine = [one for one in targets(path) if one[2] == name]
    if len(mine) > 1:
        raise Failed('%d projects of the workspace have a target %s and none has a scheme of that name: %s' % (len(mine), name, ', '.join(os.path.basename(one[0]) for one in mine)))
    if mine:
        return Scheme(name, path, target=mine[0])
    if name in products(path):
        return Scheme(name, path, product=name)
    raise Failed('The %s named "%s" does not contain a scheme named "%s". These are there: %s' % (kind(path), Path(path).stem, name, ', '.join(names(path)) or 'none'))


def configured(folder, name):
    """The configuration that the scheme NAME runs. FOLDER is a project, a workspace, or a folder that has them, or has them in its folder ios. None when nothing there has a file of
    that name: the build itself says then what is missing."""
    folder = Path(folder)
    places = [folder] if folder.suffix in ('.xcodeproj', '.xcworkspace') else [one for each in (folder, folder / 'ios') for ending in ('*.xcworkspace', '*.xcodeproj') for one in sorted(each.glob(ending))]
    for one in places:
        try:
            file = files(one).get(name)
        except ValueError:
            continue
        if file:
            return Scheme(name, one, file).configuration()
    return None


def of_app(path, app):
    """The shared schemes of PATH that start the target APP and have scripts of their own for a build. The one with the app's name stands alone."""
    found = [one for name, file in files(path).items() if 'xcshareddata' in file.parts for one in [Scheme(name, path, file)] if one.runs() == app]
    return [one for one in [each for each in found if each.name == app] or found if one.actions('Pre') or one.actions('Post')]


def for_app(path, app):
    """(what to build for the target APP of PATH when nobody named a scheme, whether that is a scheme). It says so when there are scripts."""
    found = [one.name for one in of_app(path, app)]
    if len(found) == 1:
        once('flb: the scheme %s starts this app and has scripts of its own for a build, so it is built by the scheme. --target %s builds without them' % (found[0], app))
        return found[0], True
    if found:
        once('flb: warning: these schemes start this app and have scripts of their own for a build, which do not run now: %s. --scheme NAME builds by one of them' % ', '.join(found))
    return app, False


class Scheme:
    """A scheme from FILE, or the one that Xcode makes for a TARGET, (project, identifier, name, product type), or for the PRODUCT of a package"""
    def __init__(self, name, path, file=None, target=None, product=None):
        self.name, self.path, self.file, self.target, self.product = name, str(path), file, target, product
        self.xml = ElementTree.Element('Scheme')
        if file:
            try:
                self.xml = ElementTree.parse(file).getroot()
            except (OSError, ElementTree.ParseError) as error:
                raise Failed('the scheme %s cannot be read: %s' % (file, error)) from error
            self.beside = next(one for one in file.parents if one.suffix in ('.xcodeproj', '.xcworkspace') and one.name != 'project.xcworkspace').parent
        action = self.xml.find('BuildAction')
        self.build = ElementTree.Element('BuildAction') if action is None else action

    def reference(self, one):
        """{identity, name, project} of a BuildableReference. A project is a path; a target of a package has none."""
        container = one.get('ReferencedContainer', '')
        kind, _, path = container.partition(':')
        project = os.path.normpath(path if kind == 'absolute' else os.path.join(self.beside, path)) if path.endswith('.xcodeproj') else None
        return {'identity': one.get('BlueprintIdentifier', ''), 'name': one.get('BlueprintName', ''), 'project': project, 'product': one.get('BuildableName', '')}

    def entries(self, purpose='Running'):
        """The targets that are built for PURPOSE (Running, Testing, Profiling, Archiving, Analyzing), in the order of the scheme"""
        if self.target:
            project, identity, name, product = self.target
            return [{'identity': identity, 'name': name, 'project': project, 'product': ''}] if purpose in ('Testing', 'Analyzing') or product not in TESTS else []
        if self.product:
            return [{'identity': '', 'name': self.product, 'project': None, 'product': ''}]
        found = []
        for entry in self.build.iter('BuildActionEntry'):
            one = entry.find('BuildableReference')
            if one is not None and one.get('BlueprintName') and entry.get('buildFor' + purpose, 'YES') == 'YES':
                found.append(self.reference(one))
        return found

    def runs(self):
        """The name of the target that this scheme starts, an app, or None"""
        if self.target:
            return self.name if self.target[3] == APPLICATION else None
        for one in self.xml.findall('LaunchAction/BuildableProductRunnable/BuildableReference'):
            if one.get('BlueprintName'):
                return one.get('BlueprintName')
        return next((one['name'] for one in self.entries() if one['product'].endswith('.app')), None)

    def configuration(self, action='build'):
        """The configuration that ACTION of xcodebuild builds when the line names none"""
        part = CONFIGURED[action]
        one = self.xml.find(part)
        return one.get('buildConfiguration') if one is not None and one.get('buildConfiguration') else DEFAULTS.get(part, 'Debug')

    def one_after_the_other(self):
        """Whether the targets are built in the order of the list ("Manual Order") and not side by side"""
        return self.build.get('parallelizeBuildables') == 'NO'

    def implicit(self):
        """Whether a target that is linked and not named as a dependency is built first ("Find Implicit Dependencies"). A new scheme has it on."""
        return self.build.get('buildImplicitDependencies') != 'NO'

    def actions(self, phase):
        """The actions before (PHASE 'Pre') or after ('Post') a build"""
        return self.build.findall('%sActions/ExecutionAction' % phase)

    def run_actions(self, phase, settings, env, folder, built=True, action='build'):
        """Run the actions of PHASE for ACTION, build or clean, and say whether all went well. SETTINGS(project, identity, name) gives the build settings of a target, ENV is the environment for all, FOLDER takes the scripts. BUILT:
        whether the build came out well; after one that did not the scripts run only when the scheme says so."""
        found = self.actions(phase)
        if found and 'xcshareddata' not in self.file.parts:
            say('warning: the scheme %s is one person\'s own and not shared, so its scripts for the build do not run' % self.name)
            return True
        if phase == 'Post' and not built and self.build.get('runPostActionsOnFailure') != 'YES':
            return True
        well = True
        for number, one in enumerate(found):
            content = one.find('ActionContent')
            title = content.get('title', 'Run Script') if content is not None else 'Run Script'
            what = 'the %s-action "%s" of the scheme %s' % (phase.lower(), title, self.name)
            if one.get('ActionType') != SCRIPT or content is None:
                say('warning: %s is no script (%s) and is left out' % (what, one.get('ActionType', '').rpartition('.')[2] or 'no type'))
                continue
            say(what)
            more = {}                                           # without a target to take settings from, a script knows no ACTION either
            provider = content.find('EnvironmentBuildable/BuildableReference')
            if provider is not None:
                asked = self.reference(provider)
                more = settings(asked['project'], asked['identity'], asked['name']) | {'ACTION': action}
            why = self.run_script(content, {**env, **more, 'SCHEME_NAME': self.name, 'PATH': env['PATH']}, Path(folder, '%s-%d.sh' % (phase.lower(), number)))
            if why:
                say('error: %s %s, and that is a failure of the whole, as with Xcode. A build by the target alone runs no script of a scheme' % (what, why))
                well = False
        return well

    def run_script(self, content, env, file):
        """What went wrong with the script of CONTENT, or None"""
        import scripts
        shell = shlex.split(content.get('shellToInvoke') or '/bin/sh')
        text = content.get('scriptText', '')
        if shell[0] in ('sh', '/bin/sh'):
            shell[0] = str(Path(__file__).with_name('bin') / 'mac-sh')
        if os.path.basename(shell[0]) in ('mac-sh', 'bash'):
            text = scripts.for_linux(text)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        try:
            done = subprocess.run([*shell, str(file)], env=env, cwd=file.parent, stdin=subprocess.DEVNULL, stdout=sys.stderr)
        except OSError as error:
            return 'could not start: %s' % error
        return 'ended with status %d' % done.returncode if done.returncode else None

