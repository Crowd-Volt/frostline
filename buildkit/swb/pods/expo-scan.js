// Read by Node before each script of a build (NODE_OPTIONS=--require=...).
//
// A build phase of Expo ("[Expo] Configure project") looks through the Swift files of the packages for classes with @ExpoModule and registers them. Its
// program for that comes for Linux too (@expo/modules-macros-linux-arm64), but expo-modules-autolinking asks for it on a Mac alone:
//     async function scanNativeModulesAsync(searchResults, platform) {
//         // The scanner is a macOS binary.
//         if (process.platform !== 'darwin') { return null; }
// The same phase then stops, because modules are missing. Here that one line is left out while Node reads the file. The file itself stays as it is.
'use strict';
const Module = require('module');
const path = require('path');

const FILE = path.join('expo-modules-autolinking', 'build', 'platforms', 'apple', 'apple.js');
const LINE = /(function scanNativeModulesAsync\b[^{]*\{[^{}]*?)if \(process\.platform !== 'darwin'\) \{\s*return null;\s*\}/;

const compile = Module.prototype._compile;
Module.prototype._compile = function (content, filename, ...rest) {
  if (typeof filename === 'string' && filename.endsWith(path.sep + FILE)) content = content.replace(LINE, '$1');
  return compile.call(this, content, filename, ...rest);
};
