"""What would stop a build, or the phone after it, and can be read in the project before: a configuration that it does not have, an iOS that no phone has."""
import argparse
import re

import packages
import project as reader
from advice import FIRST_PHONE
from listen import Fail, read_json, say

DEBUG = re.compile('debug|dev', re.I)


def look(project, path, target, ask):
    """PROJECT: flb's. ASK: how flb asks Frostline"""
    try:
        oldest, started = reader.about(str(path), target)
    except (ValueError, KeyError):                          # the build says what is wrong with it
        return
    if oldest and project.config not in oldest:
        choose(project, path, list(oldest), started)
    made_for, why = oldest.get(project.config), ''
    if project.options.ios and (made_for == '' or packages.newer(made_for, project.options.ios)):      # it makes nothing newer than it is
        made_for = project.options.ios
    if made_for == '':
        made_for, why = (read_json(packages.KIT / 'sdk/default/SDK/SDKSettings.json') or {}).get('Version'), ' (its project names no iOS, and then it is the SDK\'s, in Xcode too)'
    older_phone(project, target, made_for, ask, why)


def choose(project, path, names, started):
    """Xcode's templates call the configuration for development Debug, and a project can have only names of its own. Then it is the one in which a scheme starts the app."""
    likely = [one for one in started if DEBUG.search(one)] or started or [one for one in names if DEBUG.search(one)] or names
    if project.options.config or len(likely) != 1 and not started:
        raise Fail('%s has no configuration %s. Choose one with --config: %s' % (path.name, project.config, ', '.join(names)))
    say('%s has no configuration Debug; %s is taken%s. --config takes another one: %s' % (path.name, likely[0], ', in which a scheme of the project starts the app' if started else '', ', '.join(names)))
    project.config = likely[0]


def older_phone(project, target, oldest, ask, why=''):
    """An app for a newer iOS than the phone's does not start there. That is said before the build, which can take minutes. Frostline is asked only for an app that could be one."""
    phone = phone_ios(ask) if packages.newer(oldest, FIRST_PHONE) else None
    if phone and packages.newer(oldest, phone):
        text = ('%s is made for iOS %s or later%s, and the phone here runs iOS %s. `--ios %s` builds it for that one and changes nothing in the project; where the app uses what only a newer '
                'iOS has, the compiler says so' % (target, oldest, why, phone, phone))
        if project.options.command == 'run':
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
