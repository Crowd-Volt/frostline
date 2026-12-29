"""What would stop a build, or the phone after it, and can be read in the project before: a configuration that it does not have, an iOS that no phone has, a launch page."""
import argparse
import re
import shlex

import packages
import project as reader
from advice import FIRST_PHONE
from listen import ELSEWHERE, Fail, read_json, say

DEBUG = re.compile('debug|dev', re.I)


def look(project, path, target, ask):
    """PROJECT: flb's. ASK: how flb asks Frostline"""
    try:
        oldest, started = reader.about(str(path), target)
    except (ValueError, KeyError):                          # the build says what is wrong with it
        return
    if oldest and project.config not in oldest:
        choose(project, path, list(oldest), started)
    launch_page(project, path, target)
    made_for, why = in_the_line(project) or oldest.get(project.config), ''
    if project.options.ios and (made_for == '' or packages.newer(made_for, project.options.ios)):      # it makes nothing newer than it is
        made_for = project.options.ios
    if made_for == '':
        made_for, why = (read_json(packages.KIT / 'sdk/default/SDK/SDKSettings.json') or {}).get('Version'), ' (its project names no iOS, and then it is the SDK\'s, in Xcode too)'
    older_phone(project, target, made_for, ask, why)


def choose(project, path, names, started):
    """Xcode's templates call the configuration for development Debug, and a project can have only names of its own. Then it is the one in which a scheme starts the app."""
    fits = [one for one in names if 'Debug' in one] if project.kind == 'javascript' else names        # their scripts look for that word
    able = fits if fits and not project.options.config else names
    started = [one for one in started if one in fits]
    likely = [one for one in started if DEBUG.search(one)] or started or [one for one in fits if DEBUG.search(one)] or fits
    if project.options.config or len(likely) != 1 and not started:
        raise Fail('%s has no configuration %s. Choose one with --config: %s%s' % (path.name, project.config, ', '.join(able), '' if fits else '. No name has the word Debug in it, so the app will have its JavaScript inside'))
    say('%s has no configuration Debug; %s is taken%s. --config takes another one: %s' % (path.name, likely[0], ', in which a scheme of the project starts the app' if started else '', ', '.join(names)))
    project.config = likely[0]


def launch_page(project, path, target):
    """The templates of React Native and Expo have one storyboard, and iOS shows it only while the app starts. An app does without: UILaunchScreen in its Info.plist is a plain page."""
    found = reader.launch_page(str(path), target, project.config)
    if found:
        file, name, info = map(str, found)
        splash = next((one for one in (read_json(folder / 'node_modules/expo-splash-screen/package.json') for folder in (project.root, *project.root.parents)) if one), {}) if project.kind == 'javascript' else {}
        if splash and packages.newer('55', splash.get('version')):              # from 55 on it looks first whether there is one
            raise Fail('storyboards cannot be built on Linux with this version of flb, and expo-splash-screen %s ends an app that comes without %s. Its versions from 55 on, those of Expo SDK 55 and later, '
                       'do not. %s' % (splash['version'], name, ELSEWHERE))
        raise Fail("%s has a storyboard for the page that iOS shows while the app starts, and storyboards cannot be built on Linux with this version of flb. The app does not need it. These two lines "
                   "take it out of the project and give the app a plain page in its place; then run flb again:\n  sed -i %s %s\n  %s -c 'Delete :UILaunchStoryboardName' -c 'Add :UILaunchScreen dict' %s"
                   % (target, shlex.quote('/%s in Resources/d' % re.sub(r'([][\\/.*^$])', r'\\\1', name)), shlex.quote(file), shlex.quote(str(packages.KIT / 'swb/bin/PlistBuddy')), shlex.quote(info)))


def in_the_line(project):
    """The iOS that the settings of a line of xcodebuild name"""
    said = [one.partition('=')[2] for one in project.settings if one.partition('=')[0].partition('[')[0] == packages.OLDEST]
    return said[-1] if said else None


def needs_a_phone(options):
    return options.command in ('run', 'dev') or options.command == 'test' and not options.list


def older_phone(project, target, oldest, ask, why=''):
    """An app for a newer iOS than the phone's does not start there. That is said before the build, which can take minutes. Frostline is asked only for an app that could be one."""
    phone = phone_ios(ask) if packages.newer(oldest, FIRST_PHONE) else None
    if phone and packages.newer(oldest, phone):
        way = '--ios ' + phone if vars(project.options).get('words') is None else '%s=%s' % (packages.OLDEST, phone)         # the second at the end of a line of xcodebuild
        text = ('%s is made for iOS %s or later%s, and the phone here runs iOS %s. `%s` builds it for that one and changes nothing in the project; where the app uses what only a newer '
                'iOS has, the compiler says so' % (target, oldest, why, phone, way))
        if needs_a_phone(project.options):
            raise Fail(text)
        say(text)


def package(ios, described):
    """SwiftPM compiles a package for the iOS that its manifest names, whatever flb asks for. The app would say that it is made for the older one and end there at the first
    thing which that one does not have, without a word from the compiler."""
    said = next((one.get('version') for one in described.get('platforms') or () if one.get('platformName') == 'ios'), None)
    if ios and packages.newer(said, ios):
        raise Fail('Package.swift makes this app for iOS %s, and --ios does not change that in a package. Write .iOS("%s") there, then build again' % (said, ios))


def phone_ios(ask):
    """The iOS of Frostline's phone, or None when Frostline is not here or does not say it"""
    try:
        checks = ask('flb', 'doctor', minutes=1).get('checks') or ()
    except Fail:
        return None
    found = re.match(r'iOS (\d+(\.\d+)*)', next((str(one.get('saw')) for one in checks if one.get('name') == 'runtime'), ''))
    return found[1] if found else None


def version(text):
    """What --ios takes"""
    if not re.fullmatch(r'\d+(\.\d+)*', text):
        raise argparse.ArgumentTypeError('%r is no version of iOS, such as 26.5' % text)
    return text


def values(root):
    """A project in JavaScript that shows which addresses and keys it needs, and does not have them"""
    example = next((root / name for name in ('.env.example', '.env.sample', '.env.template') if (root / name).is_file()), None)
    if example and not any(root.glob('.env')) and not any(root.glob('.env.local')):
        say('the project has a %s and no .env, where such an app finds its addresses and keys. If it stops at one, copy the file to .env and put your own values in' % example.name)
