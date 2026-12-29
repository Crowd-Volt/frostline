"""The table of iOS's own services, read from the runtime itself.

On an iPhone launchd knows every service of iOS from its launch lists and starts one when somebody sends it the first message. A phone here
knew only the ones that somebody had written into a list, and an app that asked for any other was refused. This file makes the table that
DisplayHost reads instead (arm-display/service_table.h): each job of LaunchDaemons, LaunchAgents and LaunchAngels, and each XPC service inside
a framework, with its program and its names. Nothing of it is written by hand but the short lists below: what never starts, and why, what
Frostline answers itself, and which framework an app reaches a service by.

DisplayHost opens the table when an app asks for a name that nobody on the phone serves, and not before, so a phone whose app asks for
nothing pays nothing. It is a text: a head line, one line for each job, and the names in the order of their bytes, each with the place of its
job's line, so that a name is found with a dozen reads and nothing is kept in memory.

    python3 service_table.py RUNTIMEROOT            the table for people: every job, its program, its names, what a question for it does
    python3 service_table.py RUNTIMEROOT --names    one line for each name
"""

import hashlib
import json
import os
import plistlib
import re
import sys
import time
from pathlib import Path

HEAD = 'frostline-services 1'
FOLDERS = (('d', 'LaunchDaemons'), ('d', 'LaunchAgents'), ('a', 'LaunchAngels'))
NAME = re.compile(r'[A-Za-z0-9._@-]{1,127}')
NONE = '-'

# What an app's question does not start, by the job's label (without com.apple.). The reason is what `frostline logs --native` and `look`
# say to whoever wrote the app. Everything that is not here starts.
NEVER = {
    # it would tell Apple something about this machine or its apps
    'ap.adprivacyd': "it is Apple's advertising",
    'ap.promotedcontentd': "it is Apple's advertising",
    'ap.PromotedContentJetService': "it is Apple's advertising",
    'webkit.adattributiond': 'it reports clicks on advertisements',
    'rtcreportingd': 'it sends usage reports to Apple',
    'geoanalyticsd': 'it sends usage reports to Apple',
    'parsec-fbf': 'it sends usage reports to Apple',
    'securityuploadd': 'it sends usage reports to Apple',
    'feedbackd': 'it sends reports to Apple',
    'diagnosticextensionsd': 'it collects reports for Apple',
    'iCloudDriveCore.telemetry-disk-checker': 'it sends usage reports to Apple',
    'proactive.AppleIntelligenceReportingProcessingService': 'it collects reports for Apple',
    'metricmeasurement.MetricMeasurementHelper': 'it measures for Apple',
    'triald': "it fetches Apple's experiments",
    'trial.TrialArchivingService': "it belongs to Apple's experiments",
    'SiriTTSService.TrialProxy': "it belongs to Apple's experiments",
    'mlhostd': 'it learns for Apple from what is on the phone',
    'mlruntimed': 'it learns for Apple from what is on the phone',
    'privacyaccountingd': 'it keeps the App Privacy Report, which nobody reads here',
    # it keeps a line open to Apple
    'apsd': "it keeps a line open to Apple's push servers; `frostline device push` delivers a notification without them",
    'identityservicesd': 'it signs a phone in to iMessage and FaceTime',
    'ids_simd': 'it signs a phone in to iMessage and FaceTime',
    'ids.IDSCredentialsAgent': 'it signs a phone in to iMessage and FaceTime',
    'idsfoundation.IDSRemoteURLConnectionAgent': 'it needs a paired watch',
    'mobileassetd': "it downloads Apple's assets, hundreds of megabytes",
    'assetsubscriptiond': "it downloads Apple's assets, hundreds of megabytes",
    'MobileAsset.DownloadService.Builtin': "it downloads Apple's assets, hundreds of megabytes",
    'MobileAsset.ManifestStorageService': "it belongs to the download of Apple's assets",
    'findmy.findmylocated': 'it is Find My, which needs an Apple Account',
    # MEASURED on iOS 26.5: with it, iOS's download service asked gateway.icloud.com on phones whose app wanted a hundred services, in 2 of 2 rounds, and
    # not on the version before. INFERRED that this one is the cause: it alone asks that service without having done so before. Kept from it, it
    # asks again without end and the app waits for good (MEASURED). Not started, CloudKit gets its refusal at once
    'cloudd': "it would ask Apple's iCloud servers, and nobody is signed in here",
    # MEASURED on iOS 26.5: an app that asks for its passes on its main thread stood still for 1.2 to 1.5 s while this one started, each of 14 times.
    # Without it the answer is there after 12 to 36 ms and is the same but for one word: no passes, and none can be added
    'passd': 'there is no Wallet on this phone, and an app that asks for its passes would stand still while it starts',
    # MEASURED on iOS 26.5: it starts, looks at the app and gives no answer in 90 s, six times of six, so an app that asks BADownloadManager for its
    # downloads on its main thread stands still. Without it the app has an error after 0.1 to 0.5 s
    'backgroundassets.user': "it fetches an app's own downloads for it, and gives the app no answer on this phone",
    'amsengagementd': "it fetches Apple's own offers for the App Store",
    'parsecd': "it fetches web suggestions from Apple's servers, and takes more than two processors while they do not answer",
    # the parts of a phone that SpringBoard lives with
    'splashboard': "it keeps SpringBoard's launch pictures",
    'purplebuddy.budd': 'it sets up a new phone',
    'UserEventAgent-System': 'it runs the timers of the whole system',
    'springboard.SBRendererService': 'it draws for SpringBoard',
    'CarPlayApp': 'it needs a car',
    'carkitd': 'it needs a car',
    'VoiceOverTouch': 'it is VoiceOver itself, which is not switched on',
    'scrod': 'it is a part of VoiceOver, which is not switched on',
    'assistivetouchd': 'it is AssistiveTouch, which is not switched on',
    'fullkeyboardaccess': 'it is Full Keyboard Access, which is not switched on',
    'commandandcontrol': 'it is Voice Control, which is not switched on',
    'datamigrator': 'there is no older iOS here whose data it could move',
    'migrationpluginwrapper': 'there is no older iOS here whose data it could move',
    'DragUI.druid': 'it draws what is dragged from app to app, beside a home screen',
    # hardware
    'rapportd': 'it looks for Apple devices nearby, and this phone has no radio',
    'nanobackupd': 'it needs a paired watch',
    'nanoprefsyncd.2': 'it needs a paired watch',
    'nanoregistrylaunchd': 'it needs a paired watch',
    'nanotimekitcompaniond': 'it needs a paired watch',
    'companiond': 'it sets up a device nearby',
    'appleidsetupd': 'it sets up a device nearby',
    'devicesharingd': 'it needs a device nearby',
    'tvremoted': 'it needs an Apple TV',
    'sosd': 'it calls for help in an emergency',
    # a company's phones, and Xcode
    'devicemanagementclient.mdmd': 'it belongs to a phone that a company manages',
    'devicemanagementclient.mdmuserd': 'it belongs to a phone that a company manages',
    'devicemanagementclient.teslad': 'it belongs to a phone that a company manages',
    'devicemanagementclient.managedappsd': 'it belongs to a phone that a company manages',
    'remotemanagementd': 'it belongs to a phone that a company manages',
    'webinspectord': "it waits for Safari's web inspector on a Mac",
    'instruments.deviceservice': 'it waits for Instruments on a Mac',
    'gputoolsserviced': 'it waits for Xcode on a Mac',
    'gputools.GPUToolsReplayService': 'it waits for Xcode on a Mac',
    'dt.previewsd': 'it waits for Xcode on a Mac',
    'dt.ViewHierarchyAgent': 'it waits for Xcode on a Mac',
    'accessibility.axAuditDaemon.deviceservice': 'it waits for Xcode on a Mac',
    # it takes the machine: large models, or it reads everything on the phone
    'photoanalysisd': 'it looks through the whole photo library',
    'assetsd.nebulad': 'it keeps the photo library in iCloud',
    'cloudphotod': 'it keeps the photo library in iCloud',
    'intelligenceplatformd': 'it learns from everything on the phone',
    'knowledgeconstructiond': 'it learns from everything on the phone',
    'spotlightknowledged.updater': 'it learns from everything on the phone',
    'siriknowledged': 'it learns from everything on the phone',
    'siriinferenced': 'it learns from everything on the phone',
    'suggestd': 'it learns from everything on the phone and takes two processors while it does',
    'peopled': 'it learns from everything on the phone',
    'biomesyncd': 'it carries what a phone learned to other devices',
    'modelmanagerd': 'the models of Apple Intelligence are not on this phone',
    'generativeexperiencesd': 'the models of Apple Intelligence are not on this phone',
    'textcomposerd': 'the models of Apple Intelligence are not on this phone',
    'mediaanalysisd-generation': 'the models of Apple Intelligence are not on this phone',
    # it cannot live here
    'iokitsimd': "its program is a script for a Mac's own tools",
    'GSSCred': 'it keeps Kerberos sign-ins and ends at its start here',
    'coredatad': 'it wants a library that this iOS does not bring',
    'musicd': 'it ends at its start in every simulator, by its own words',
    'syslogd': 'it writes log files for a Mac; `frostline logs --native` has what the app says',
    'logd': "it ended the app and five of iOS's services when it ran here (iOS 26.5)",
    'logd_helper': 'it belongs to logd, which does not run here',
}

# What Frostline answers in the place of Apple's program: the names that it plays are served, the job's others are refused with this reason.
PLAYED = {
    'SpringBoard': 'Frostline shows the app without a home screen',
    'backboardd': 'Frostline itself is the screen, the touches and the buttons',
    'runningboardd': 'Frostline itself starts and ends the programs',
    'diagnosticd': 'Frostline reads the logs itself',
    'usernotificationsd': 'Frostline shows the notifications itself',
    'managedconfiguration.profiled': 'Frostline answers that nothing is restricted',
    'tccd': 'Frostline itself asks the person whether the app may (`frostline device privacy`)',
    'SafariBookmarksSyncAgent': 'Frostline answers that there are no bookmarks',
    'webkit.webpushd': "Frostline has no push for web pages",
    'MTLCompilerService': 'Frostline compiles shaders itself',
    'UIKit.KeyboardManagement': 'Frostline places the keyboard itself',
    'BrowserEngineKit.Intermediary': "Frostline starts WebKit's helpers itself",
    'corelocation.GNSSLocationService': 'the phone has the place that you give it',
}

# What a launch starts itself or leaves out on purpose (launch.py: the parts of the phone, and the words of --variant that switch one off). An app's
# question changes nothing about it: a phone without the installer must not get one because an app asked.
LAUNCHS_OWN = ('trustd', 'securityd', 'notifyd', 'cfprefsd.xpc.daemon', 'cfprefsd.xpc.daemon.system', 'containermanagerd', 'containermanagerd.system',
               'mobile.installd', 'lsd', 'pluginkit.pkd', 'configd_sim', 'TextInput.kbd', 'pasteboard.pasted', 'locationd', 'systemstatusd', 'sharingd',
               'liveactivitiesd', 'chronod', 'FileCoordination', 'iconservices.iconservicesagent', 'dt.automationmode-writer')

# iOS's services ask each other for these at their own start, whatever the app wanted: who tidies up, plans work for the night, keeps a diary, talks to
# other devices. MEASURED on iOS 26.5: with them one question about health brought 34 programs and one about the calendar 25; without them both get
# the same answer, from a few. So they start for an app, and for a service of iOS unless it is one of DOES_WITHOUT.
FOR_AN_APP_ALONE = (
    'dasd', 'biomed', 'cdpd', 'syncdefaultsd', 'followupd', 'businessservicesd', 'recentsd', 'email.maild', 'icloudmailagent',
    'appleaccountd', 'familycircled', 'countryd', 'eligibilityd', 'keychainsharingmessagingd', 'TrustedPeersHelper', 'mediaremoted', 'financed', 'swcd',
    'donotdisturbd', 'mobiletimerd', 'replicatord', 'localizationswitcherd', 'deviceaccessd', 'intelligencecontextd',
    'textunderstandingd', 'ScreenTimeAgent', 'ManagedSettingsAgent', 'routined', 'assistantd', 'siri.context.service', 'corespeechd', 'mediastream.mstreamd',
    'coreservices.useractivityd', 'FaceTime.FTConversationService', 'CallKit.CallDirectoryMaintenance', 'healthappd', 'healthrecordsd', 'activitysharingd',
    'health.records', 'health.records.legacy-ingestion', 'HealthAlgorithms.DayStreamProcessorService', 'HealthAlgorithms.HistoricalAnalyzerService')

# The services that have answered apps for a while without any of those (the probe in canon/stack/runner/tests/service-probe asks them). Not one that nobody has
# tried: MEASURED, passd asks for financed again every three seconds, and an app that asked passd on its main thread stood still for good; healthd without
# sleepd and ScreenTimeAgent without dmd look the name up without pause (0.8 of a processor each), so those two come for anybody.
DOES_WITHOUT = (
    'calaccessd', 'remindd', 'healthd', 'sleepd', 'ctkd', 'accountsd', 'akd', 'AuthenticationServicesCore.AuthenticationServicesAgent', 'storekitd', 'appstored',
    'amsaccountsd', 'itunesstored', 'translationd', 'gamed', 'devicecheckd', 'videosubscriptionsd', 'shazamd', 'ScreenTimeAgent', 'dmd', 'UsageTrackingAgent',
    'managedappdistributiond', 'linkd', 'siriactionsd', 'telephonyutilities.callservicesd')

# What may ask the internet: those of the services above whose answer to the app comes from there. Every other one of the table finds no server's name
# (launcher.c names_of_nobody): its own housekeeping would tell Apple of a phone that somebody runs a test on. MEASURED on iOS 26.5: with the names
# answered, one start of each asked for 25 servers of Apple's 4,000 times, nearly all of it for itself. The same for three whose answer does lie there,
# because nothing asked for them before: swcd (it has Apple fetch every web address that the app declares), itunescloudd and weatherd.
# Such a service finds nobody who fetches for it either (launcher.c linux_display_service_kept_in).
ONLINE = (
    'accountsd', 'akd', 'AuthenticationServicesCore.AuthenticationServicesAgent',   # sign-in and passkeys
    'storekitd', 'appstored', 'amsaccountsd', 'itunesstored', 'managedappdistributiond',   # purchases
    'calaccessd', 'remindd',   # a calendar that the app subscribes to
    'translationd', 'gamed', 'devicecheckd', 'videosubscriptionsd', 'shazamd')

# A service that the start of every app asks for by itself: UIKit's keyboard wants to know whether there is a saved password, CoreText whether
# somebody installed a font. They answered nothing before and an app that never uses them would pay for them.
EVERY_START = {
    'fontservicesd': 'every app asks for it at its start; fonts in the app itself work without it',
    # and that every web view asks for. MEASURED on iOS 26.5 over 76 real apps: 8, 12 and 11 ask, and their pages are right without
    'Safari.SafeBrowsing.Service': "every web view asks for it; pages open without Apple's list of dangerous ones",
    'webprivacyd': 'every web view asks for it; pages open without its list of trackers',
    'AppSSODaemon': "every web view asks for it; it belongs to a company's single sign-on",
    # and that every file picker and every sheet of another program asks for. MEASURED on iOS 26.5: the picker is there 0.8 s earlier without, four times each
    'appprotectiond': 'every file picker asks for it; nobody can lock or hide an app on this phone, and the answer is the same',
    # and that every test asks for, before the app under test is there
    'distnoted.xpc.daemon': 'every test asks for it at its start; it carries notices between the programs of a Mac',
}
# The same for single names of a service: such a name starts nothing and nobody is told of it; it is served while the service runs for another
# reason. MEASURED on iOS 26.5.
QUIET_NAMES = (
    'com.apple.AuthenticationServices.AutoFill',   # UIKit's keyboard, in every app; its service costs 86 MB
    'com.apple.logd', 'com.apple.runningboard',   # every process
    'com.apple.backboard.hid.services', 'com.apple.iphone.axserver-systemwide',   # UIKit, in every app: the lights around the touches, the reader of the whole screen
    # a shop asks it on its main thread (PKPaymentAuthorizationController.canMakePayments): without the service it has the right answer in 8 ms, as on a
    # Mac, and the service takes seconds to its first one
    'com.apple.passd.in-app-payment',
    'com.apple.geoanalyticsd')   # every map, to report that it was used
# Names that apps ask for and no launch list has. name: (how the app reaches it, the reason, whether nobody is told of it).
# MEASURED on iOS 26.5 over 76 real apps: 38 ask for the first (with their own name behind it), 10 for the second, one for the third.
NOBODY = {
    'com.apple.metal.simulator': ('Metal', 'Frostline draws without the Mac behind it', True),
    'com.apple.PowerManagement.control': ('ProcessInfo', 'this phone has no battery to watch', True),
    'com.apple.metrickit.xpc': ('MetricKit', 'a simulator has no reports of its use, on a Mac neither', False),
}

# How an app reaches a service, in the words of whoever writes the app. For the line that says what was refused; a job without a row is told
# by the framework its program lies in.
REACHED_BY = {
    'AuthenticationServicesCore.AuthenticationServicesAgent': 'AuthenticationServices (passkeys, saved passwords)',
    'akd': 'AuthenticationServices (Sign in with Apple)',
    'accountsd': 'Accounts',
    'appstored': 'StoreKit',
    'storekitd': 'StoreKit',
    'itunesstored': 'StoreKit',
    'amsaccountsd': 'StoreKit',
    'passd': 'PassKit (Apple Pay, Wallet)',
    'financed': 'FinanceKit',
    'merchantd': 'ProximityReader (Tap to Pay)',
    'cloudd': 'CloudKit',
    'bird': 'iCloud Drive',
    'syncdefaultsd': 'NSUbiquitousKeyValueStore',
    'apsd': 'push notifications',
    'mobileassetd': 'downloads of Apple (languages, voices, models)',
    'assistantd': 'Intents (Siri)',
    'siriactionsd': 'AppIntents, Intents (Shortcuts)',
    'linkd': 'AppIntents',
    'biomed': 'AppIntents (donations)',
    'suggestd': 'suggestions of iOS (QuickType, contacts, events)',
    'modelmanagerd': 'FoundationModels (Apple Intelligence)',
    'generativeexperiencesd': 'Writing Tools, Image Playground (Apple Intelligence)',
    'textcomposerd': 'Writing Tools (Apple Intelligence)',
    'mediaremoted': 'MediaPlayer (now playing, remote commands)',
    'itunescloudd': 'MusicKit, MediaPlayer',
    'musicd': 'MusicKit',
    'calaccessd': 'EventKit',
    'remindd': 'EventKit (reminders)',
    'healthd': 'HealthKit',
    'homed': 'HomeKit',
    'gamed': 'GameKit',
    'gamesaved': 'GameSave',
    'translationd': 'Translation',
    'weatherd': 'WeatherKit',
    'weatherkit.authservice': 'WeatherKit',
    'mobiletimerd': 'AlarmKit',
    'dasd': 'BackgroundTasks',
    'swcd': 'universal links, shared web credentials',
    'managedappdistributiond': 'MarketplaceKit',
    'devicecheckd': 'DeviceCheck',
    'ScreenTimeAgent': 'ScreenTime, FamilyControls',
    'FamilyControlsAgent': 'FamilyControls',
    'ManagedSettingsAgent': 'ManagedSettings',
    'UsageTrackingAgent': 'DeviceActivity',
    'telephonyutilities.callservicesd': 'CallKit, LiveCommunicationKit',
    'videosubscriptionsd': 'VideoSubscriberAccount',
    'shazamd': 'ShazamKit',
    'sensorkitd': 'SensorKit',
    'wcd': 'WatchConnectivity',
    'mediaanalysisd': 'VisionKit (Live Text)',
    'mediaanalysisd.service': 'VisionKit (Live Text)',
    'photoanalysisd': 'Photos (people, memories)',
    'backgroundassets.user': 'BackgroundAssets',
    'donotdisturbd': 'Intents (Focus status)',
    'StatusKitAgent': 'Focus status',
    'rapportd': 'devices nearby',
    'sharingd': 'the share sheet, AirDrop',
    'handwritingd': 'PencilKit',
    'idcredd': 'IdentityDocumentServices',
    'coreidvd': 'PassKit (identity)',
    'assessmentagent': 'AutomaticAssessmentConfiguration',
    'progressd': 'ClassKit',
    'communicationtrustd': 'SensitiveContentAnalysis',
    'WebBookmarks.webbookmarksd': 'SafariServices',
    'webinspectord': "Safari's web inspector",
    'privacyaccountingd': 'any framework that reads personal data',
    'triald': "Apple's experiments, asked by many frameworks",
    'fontservicesd': 'CoreText (fonts from other apps)',
    'logd': 'OSLog',
    'textkit.nsattributedstringagent': 'NSAttributedString (HTML)',
    'mlcompiler.services.compiler': 'CoreML',
    'LinkPresentation.LinkSnapshotGeneratorService': 'LinkPresentation',
    'audio.systemsoundserver-simd': 'AudioToolbox (system sounds)',
    'FileCoordination': 'Foundation (NSFileCoordinator)',
    'GameController.gamecontrollerd': 'GameController',
    'Safari.History': 'SafariServices',
    'Safari.passwordbreachd': 'passwords (known leaks)',
    'TextInput.kbd': 'the keyboard',
    'announced': 'announced messages (AirPods)',
    'appleaccountd': 'Accounts (Apple Account)',
    'appprotectiond': 'locked and hidden apps',
    'asktod': 'PermissionKit (ask a parent)',
    'aslmanager': 'the old system log (asl)',
    'avconferenced': 'FaceTime, speech translation',
    'browserkitd': 'BrowserKit',
    'coredatad': 'CoreData (CloudKit)',
    'countryd': 'the country the phone is in',
    'deviceaccessd': 'AccessorySetupKit, DeviceDiscoveryExtension',
    'devicemanagementclient.managedappsd': 'ManagedApp',
    'distnoted.xpc.daemon': 'distributed notifications',
    'dmd': 'the management of a device',
    'eligibilityd': 'features that depend on the region',
    'findmy.findmylocated': 'Find My',
    'icloudmailagent': 'iCloud Mail',
    'iokitsimd': 'IOKit',
    'keychainsharingmessagingd': 'shared passwords',
    'managedassetsd': 'assets of a managed device',
    'mobilegestalt.xpc': 'what the device is',
    'naturallanguaged': 'NaturalLanguage',
    'photosface': 'a watch face',
    'pluginkit.pkd': 'extensions (PluginKit)',
    'relatived': 'CoreMotion (relative motion)',
    'remoteappintentsd': 'AppIntents (another device)',
    'routined': 'CoreLocation (visits, places)',
    'safarifetcherd': 'Safari (reading list)',
    'safetycheckd': 'Safety Check',
    'storagedatad': 'the use of storage',
    'syslogd': 'the old system log (asl, syslog)',
    'textunderstandingd': 'what iOS reads in a text',
    'toolkitd': 'AppIntents (tools)',
    'SpringBoard': 'UIKit (the home screen)',
    'backboardd': 'UIKit (the screen, touches)',
    'managedconfiguration.profiled': 'the restrictions of a managed phone',
    'webkit.webpushd': 'WebKit (web push)',
    'splashboard': 'launch pictures',
}


def feature_flags(runtime):
    """whether a feature flag of this runtime is on, from its own lists"""
    root, on = Path(runtime) / 'System/Library/FeatureFlags', {}
    for file in [*sorted(root.glob('Domain/*.plist')), *sorted(root.glob('Unified/Domain/*.plist'))]:
        for name, row in (_plist(file) or {}).items():
            if isinstance(row, dict):
                on.setdefault('%s/%s' % (file.stem, name), bool(row.get('Enabled', row.get('DevelopmentPhase') == 'FeatureComplete')))
    for domain, rows in (_plist(root / 'Global.plist') or {}).items():
        for name, row in (rows.items() if isinstance(rows, dict) else ()):
            on['%s/%s' % (domain, name)] = bool(isinstance(row, dict) and row.get('Enabled', False))
    return lambda name: on.get(name, False)


def decided(value, flag):
    """VALUE of a launch list with its conditions (#IfFeatureFlagEnabled, #Then, #Else) decided; None: it is not there"""
    if isinstance(value, dict):
        for question, want in (('#IfFeatureFlagEnabled', True), ('#IfFeatureFlagDisabled', False)):
            if question in value:
                return decided(value.get('#Then' if flag(str(value[question])) == want else '#Else'), flag)
        rows = {k: decided(v, flag) for k, v in value.items()}
        return {k: v for k, v in rows.items() if v is not None}
    if isinstance(value, list):
        return [v for v in (decided(v, flag) for v in value) if v is not None]
    return value


def _plist(path):
    """the property list, or None: some lists of the runtime are empty files, and one job that cannot be read is no reason to lose the others"""
    try:
        doc = plistlib.loads(Path(path).read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    return doc if isinstance(doc, dict) else None


def job_may_end_idle(job):
    """Whether a job's own launch list lets launchd end it while it has nothing to do: it counts its transactions (EnableTransactions, or
    EnablePressuredExit, which implies them), Apple does not refuse it in words (EnablePressuredExit false: locationd, lsd, notifyd and 19
    more in iOS 26.5) and it is not to be kept running whatever happens (KeepAlive true)."""
    may = job.get('EnablePressuredExit')
    return bool(may or job.get('EnableTransactions')) and may is not False and job.get('KeepAlive') is not True


def job_tag(program):
    """a job's short name on the phone, from its program's: the one run.py gives it, so that logs and switches call it the same"""
    return re.sub(r'[^a-z0-9_]', '_', os.path.basename(program).lower())


def _text(value):
    """a field of the table: what would break its line (a tab, a new line, the sign between two arguments) is not possible in it"""
    value = str(value)
    if re.search(r'[\t\n\x00]', value):
        raise ValueError('a launch list of this runtime has a field with a control character: %r' % value)
    return value


def _launchd_jobs(root, flag):
    for kind, folder in FOLDERS:
        base = root / 'System/Library' / folder
        for file in sorted(base.glob('*.plist')) if base.is_dir() else ():
            raw = _plist(file)
            job = decided(raw, flag) if raw else None
            if not job or not isinstance(job.get('Label'), str) or job.get('Disabled') is True:
                continue
            # a list for another kind of machine: the session after a sign-out, a factory's build
            if job.get('LimitLoadToSessionType') == 'PostLogOutSync' or job.get('_LimitLoadToVariant') == 'HasFactoryContent':
                continue
            arguments = [a for a in job.get('ProgramArguments') or [] if isinstance(a, str)]
            program = job.get('Program') or (arguments[0] if arguments else '')
            services = {n: v for n, v in (job.get('MachServices') or {}).items() if NAME.fullmatch(n) and v is not False}
            quiet = {n for n, v in services.items() if isinstance(v, dict) and (v.get('_ExperimentalNonLaunching') or v.get('HideUntilCheckIn'))} | set(QUIET_NAMES) & set(services)
            env = {k: v for k, v in (job.get('EnvironmentVariables') or {}).items() if isinstance(v, str)}
            yield {'kind': kind, 'label': job['Label'], 'program': program, 'names': services, 'quiet': quiet, 'arguments': arguments[1:],
                   'env': env, 'idle': job_may_end_idle(job), 'user': job.get('UserName') if isinstance(job.get('UserName'), str) else 'root'}


def _framework_services(root):
    """the XPC services inside frameworks. launchd finds these by the frameworks a program loaded; each has one name, its bundle's"""
    for base in ('System/Library/Frameworks', 'System/Library/PrivateFrameworks', 'System/Cryptexes/OS/System/Library/Frameworks',
                 'System/Cryptexes/OS/System/Library/PrivateFrameworks'):
        folder = root / base
        for bundle in sorted(folder.glob('*.framework/XPCServices/*.xpc')) if folder.is_dir() else ():
            info = _plist(bundle / 'Info.plist')
            name = (info or {}).get('CFBundleIdentifier')
            if not isinstance(name, str) or not NAME.fullmatch(name):
                continue
            program = '/%s/%s' % (bundle.relative_to(root), info.get('CFBundleExecutable') or bundle.stem)
            yield {'kind': 'x', 'label': name, 'program': program, 'names': {name: True}, 'quiet': set(), 'arguments': [], 'env': {}, 'idle': True, 'user': 'mobile'}


def framework_of(program):
    """the framework a program lies in, as one names it in a source file, or ''"""
    found = re.search(r'/([A-Za-z0-9_]+)\.framework/', program)
    return found[1] if found else ''


def jobs(runtime):
    """Every job of the runtime in RUNTIME (its RuntimeRoot), in the order of the table: {kind, label, tag, state, why, reached, program, names,
    quiet, arguments, env, idle, user}. state: '' it starts when an app asks or a service that an app brought, 'app' for an app alone, 'never', 'played',
    'every-start', 'launch' (LAUNCHS_OWN) or 'absent' (no such program)."""
    root = Path(runtime)
    rows, tags, held = [], set(), {}
    for job in [*_launchd_jobs(root, feature_flags(root)), *_framework_services(root)]:
        short = job['label'].removeprefix('com.apple.')
        job['state'], job['why'] = '', ''
        for state, rule in (('never', NEVER), ('played', PLAYED), ('every-start', EVERY_START)):
            if short in rule:
                job['state'], job['why'] = state, rule[short]
        if not job['state'] and short in FOR_AN_APP_ALONE:
            job['state'], job['why'] = 'app', 'it starts for an app; the service that asks does without it'
        if short in LAUNCHS_OWN:
            job['state'], job['why'] = 'launch', 'the launch decides whether it runs'
        if not job['state'] and job['kind'] == 'a':
            job['state'], job['why'] = 'never', "it is a screen of iOS's own, which has no place on this phone yet"
        file = root / job['program'].lstrip('/')
        if not job['program'].startswith('/') or not file.is_file():
            job['state'], job['why'] = 'absent', 'this iOS brings no program for it'
        job['reached'] = REACHED_BY.get(short) or framework_of(job['program'])
        # a name belongs to the first job that has it: launchd refuses the second
        job['names'] = [n for n in sorted(job['names']) if held.setdefault(n, len(rows)) == len(rows)]
        if not job['names']:
            continue
        tag = base = job_tag(job['program'] or job['label'])
        for more in range(2, 100):
            if tag not in tags:
                break
            tag = '%s_%d' % (base, more)
        tags.add(tag)
        job['tag'] = tag
        rows.append(job)
    for name, (reached, why, silent) in NOBODY.items():
        if name not in held:
            rows.append({'kind': 'n', 'label': name, 'tag': job_tag(name), 'state': 'never', 'why': why, 'reached': reached, 'program': '', 'names': [name],
                         'quiet': {name} if silent else set(), 'arguments': [], 'env': {}, 'idle': False, 'user': ''})
    return rows


STATES = {'': 's', 'app': 'a', 'never': 'n', 'played': 'p', 'every-start': 'e', 'launch': 'o', 'absent': 'm'}


def table(rows):
    """the bytes that DisplayHost reads (arm-display/service_table.h)"""
    lines, names, at = [], {}, len(HEAD) + 1 + 2 * 11   # the head line: HEAD, the place of the names and their length, ten digits each
    for job in rows:
        env = ['%s=%s' % (k, v) for k, v in sorted(job['env'].items())]
        if any('|' in x for x in [*job['arguments'], *env]):
            raise ValueError('%s: an argument holds the sign that divides them' % job['label'])
        short = job['label'].removeprefix('com.apple.')
        fields = (job['kind'] + STATES[job['state']] + ('i' if job['idle'] else '-') + ('w' if short in ONLINE else '-') + ('o' if short in DOES_WITHOUT else '-'), job['label'], job['tag'], job['program'] or NONE, ','.join(job['names']),
                  '|'.join(job['arguments']) or NONE, '|'.join(env) or NONE, job['reached'] or NONE, job['why'] or NONE)
        line = '\t'.join(_text(f) for f in fields).encode() + b'\n'
        for name in job['names']:
            names[name.encode()] = b'%s\t%d%s\n' % (name.encode(), at, b'q' if name in job['quiet'] else b'')
        lines.append(line)
        at += len(line)
    index = b''.join(names[n] for n in sorted(names))
    head = b'%s %010d %010d\n' % (HEAD.encode(), at, len(index))
    assert len(head) == len(HEAD) + 1 + 2 * 11, head
    return head + b''.join(lines) + index


def ensure(folder, runtime, seal):
    """The table of the runtime in RUNTIME as a file in FOLDER (outside of every place a phone's app can write), made once for this SEAL
    (the runtime's own digest) and this program. Returns {path, sha256, bytes, cache, seconds}."""
    start = time.monotonic()
    folder = Path(folder)
    key = hashlib.sha256(('%s\n%s' % (seal, hashlib.sha256(Path(__file__).read_bytes()).hexdigest())).encode()).hexdigest()[:32]
    path = folder / ('services-%s.table' % key)
    cache = 'hit'
    try:
        data = path.read_bytes()
        assert data.startswith(HEAD.encode() + b' ')
        try:
            os.utime(path)   # its date says when a phone was last started with it, which the clean-up below goes by
        except OSError:
            pass
    except (OSError, AssertionError):
        cache, data = 'made', table(jobs(runtime))
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        for old in folder.glob('services-*.table'):   # of a kit or a runtime that nobody started for a month
            try:
                if time.time() - old.stat().st_mtime > 30 * 86400:
                    old.unlink()
            except OSError:
                pass
        part = path.with_name('.%s.%d' % (path.name, os.getpid()))
        part.write_bytes(data)
        part.chmod(0o600)
        os.replace(part, path)
    return {'path': str(path), 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data), 'cache': cache, 'seconds': round(time.monotonic() - start, 4)}


def main(argv):
    if not argv or not (Path(argv[0]) / 'System/Library/LaunchDaemons').is_dir():
        print(__doc__, file=sys.stderr)
        return 2
    rows = jobs(argv[0])
    if '--json' in argv:
        print(json.dumps([dict(r, quiet=sorted(r['quiet'])) for r in rows]))
    elif '--names' in argv:
        for r in rows:
            for n in r['names']:
                print('\t'.join((n, r['label'], r['state'] or 'starts', 'non-launching' if n in r['quiet'] else '')))
    else:
        print('\t'.join(('label', 'kind', 'an app that asks', 'reason', 'reached by', 'runs as', 'ends when idle', 'program', 'names')))
        kinds = {'d': 'launchd job', 'a': 'screen of iOS', 'x': 'service of a framework', 'n': 'no service'}
        for r in rows:
            print('\t'.join((r['label'], kinds[r['kind']], {'': 'starts it', 'app': 'starts it, some services of iOS do not'}.get(r['state'], r['state']), r['why'] or '-', r['reached'] or '-', r['user'], 'yes' if r['idle'] else 'no', r['program'], ' '.join(r['names']))))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
