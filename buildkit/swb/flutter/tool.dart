// The command line of Flutter's own tool, on Linux and for iOS (swb/flutter/sdk.py puts it together and compiles it).
//
// Off a Mac the tool takes Xcode as absent, and `flutter pub get` then writes the files of an iOS project as if Swift packages could not be used. This is the
// tool's own `main` with one change: what it asks about Xcode is answered with the Xcode that the SDK comes in (FLB_XCODE_VERSION, FLB_XCODE_BUILD). All else,
// the search for plugins, the registrant, Generated.xcconfig, the Swift packages, is the release's own code.
//
// The tool looks for a type in its own overrides, then in its parent's, then among its defaults. `context.run` is that parent here, so this wins over the default.
import 'dart:io' as io;

import 'package:flutter_tools/executable.dart' as executable;
import 'package:flutter_tools/src/base/context.dart';
import 'package:flutter_tools/src/base/file_system.dart';
import 'package:flutter_tools/src/base/logger.dart';
import 'package:flutter_tools/src/base/platform.dart';
import 'package:flutter_tools/src/base/project_migrator.dart';
import 'package:flutter_tools/src/base/user_messages.dart';
import 'package:flutter_tools/src/base/version.dart';
import 'package:flutter_tools/src/build_info.dart';
import 'package:flutter_tools/src/cache.dart';
import 'package:flutter_tools/src/context_runner.dart' show runInContext;
import 'package:flutter_tools/src/globals.dart' as globals;
import 'package:flutter_tools/src/ios/mac.dart' show XcodeBuildResult, upgradePbxProjWithFlutterAssets;
import 'package:flutter_tools/src/ios/plist_parser.dart';
import 'package:flutter_tools/src/ios/xcodeproj.dart';
import 'package:flutter_tools/src/project.dart';
import 'package:process/process.dart';
// FLB: the imports of mac.dart

class FlbPlistError implements Exception {
  FlbPlistError(this.message);
  final String message;
  @override
  String toString() => message;
}

/// The tool's own parser runs /usr/bin/plutil, which is a Mac's. This one runs the plutil of the kit (FLB_PLUTIL).
class FlbPlistParser extends PlistParser {
  // written out for the Dart of older releases: 2.16 has no super parameters
  FlbPlistParser({required FileSystem fileSystem, required Logger logger, required ProcessManager processManager, required this.plutil})
    : _pm = processManager, super(fileSystem: fileSystem, logger: logger, processManager: processManager);
  final String plutil;
  final ProcessManager _pm;

  /// A file that is not there is null, as in the tool's own parser. Any other failure stops the command: a change to the project must not go on as if
  /// the file had no keys.
  String? _run(List<String> args) {
    final String path = args.last;
    if (!io.File(path).existsSync()) {
      globals.printTrace('plutil: $path does not exist');
      return null;
    }
    final io.ProcessResult r = _pm.runSync(<String>[plutil, ...args]);
    if (r.exitCode != 0) {
      throw FlbPlistError('plutil ${args.join(' ')} failed (exit ${r.exitCode}): ${(r.stderr as String).trim()}');
    }
    return (r.stdout as String).trim();
  }

  @override
  String? plistXmlContent(String plistFilePath) => _run(<String>['-convert', 'xml1', '-o', '-', plistFilePath]);

  @override
  String? plistJsonContent(String filePath) => _run(<String>['-convert', 'json', '-o', '-', filePath]);

  @override
  bool replaceKey(String plistFilePath, {required String key, String? value}) =>
      _run(value == null ? <String>['-remove', key, plistFilePath] : <String>['-replace', key, '-string', value, plistFilePath]) != null;

  @override
  bool insertKeyWithJson(String plistFilePath, {required String key, required String json}) =>
      _run(<String>['-insert', key, '-json', json, plistFilePath]) != null;
}

/// What `buildXcodeProject` calls its app. Only the project is asked for below.
class FlbApp {
  const FlbApp(this.project);
  final IosProject project;
}

/// The changes that `flutter build ios` makes to a project before it builds a Debug app for the simulator, Swift packages among them. The body is the beginning
/// of `buildXcodeProject` in the release's own mac.dart; sdk.py puts it here, so each release has its own list.
Future<XcodeBuildResult> flbUpdate({
  required FlbApp app,
  required BuildInfo buildInfo,
  EnvironmentType environmentType = EnvironmentType.simulator,
  String? deviceID,
}) async {
  // FLB: the beginning of buildXcodeProject
  return XcodeBuildResult(success: true);
}

/// A Debug build, of the flavor in FLB_FLAVOR when there is one. sdk.py writes it out of the release's own BuildInfo.debug, whose words are others in each release.
final BuildInfo flbDebug = BuildInfo.debug;

Future<int> updateProject() async =>
    (await flbUpdate(app: FlbApp(FlutterProject.current().ios), buildInfo: flbDebug)).success ? 0 : 1;

Future<void> main(List<String> args) async {
  final String text = io.Platform.environment['FLB_XCODE_VERSION'] ?? '';
  final String build = io.Platform.environment['FLB_XCODE_BUILD'] ?? '';
  final Version? version = Version.parse(text);
  if (version == null) {
    io.stderr.writeln('flb: FLB_XCODE_VERSION=$text is not a version');
    io.exit(2);
  }
  final Map<Type, Generator> overrides = <Type, Generator>{
    // ignore: invalid_use_of_visible_for_testing_member
    XcodeProjectInterpreter: () => XcodeProjectInterpreter.test(
      processManager: const LocalProcessManager(),
      version: version,
      build: build,
    ),
  };
  final String? plutil = io.Platform.environment['FLB_PLUTIL'];
  if (plutil != null && plutil.isNotEmpty) {
    overrides[PlistParser] = () => FlbPlistParser(
      fileSystem: globals.fs, logger: globals.logger, processManager: globals.processManager, plutil: plutil);
  }
  if (args.isNotEmpty && args.first == '--flb-update-project') {
    Cache.flutterRoot = Cache.defaultFlutterRoot(
      platform: const LocalPlatform(), fileSystem: globals.localFileSystem, userMessages: UserMessages());
    int rc;
    try {
      rc = await runInContext<int>(updateProject, overrides: overrides);
    } on FlbPlistError catch (e) {
      io.stderr.writeln('error: the iOS project could not be brought up to date: $e');
      rc = 1;
    }
    io.exit(rc);
  }
  // Where a running app is reached. The address has a secret word in it, and every account can read the words of a command, but not its environment.
  final String? address = io.Platform.environment['FLB_DEBUG_URL'];
  final List<String> words = <String>[...args, if (address != null) ...<String>['--debug-url', address]];
  await context.run<void>(name: 'flb', overrides: overrides, body: () => executable.main(words));
}
