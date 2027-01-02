# Read by Ruby before CocoaPods (toolchain/pod): what Podfiles, podspecs and CocoaPods itself take from a Mac.
require 'open3'

# ---------------------------------------------------------------- tar
# A Mac's tar takes the names of files as patterns, and it keeps quiet about what a Mac wrote into an archive beside the files. Expo asks /usr/bin/tar for
# '*.xcframework/Info.plist', and reads what tar prints as a part of the file. GNU tar needs --wildcards for the one and two words for the other. The second word
# also leaves out the ._NAME files with a Mac's own data: with one of them beside its only folder, a pod was unpacked in the wrong place and installed empty.
# All of them stand in TAR_OPTIONS too, for the tar that a Makefile or a script of a pod starts, as that of media_kit does.
module BuildkitTar
  WITH_VALUE = 'bCfgHKLNTVX'.freeze                     # the letters of GNU tar's options that take the next word
  AS_ON_A_MAC = ['--wildcards', '--warning=no-unknown-keyword', '--exclude=._*'].freeze

  def self.words(all)
    env, command = all.partition { |one| one.is_a?(Hash) }
    first, *rest = command
    return all unless first == '/usr/bin/tar' && rest.drop(1).any? { |one| one !~ /\A-/ && one =~ /[*?\[]/ }
    rest = rest.shift.each_char.flat_map { |letter| WITH_VALUE.include?(letter) ? ["-#{letter}", rest.shift] : ["-#{letter}"] } + rest unless rest.first.start_with?('-')
    env + [first, '--wildcards'] + rest
  end
end
ENV['TAR_OPTIONS'] = [ENV['TAR_OPTIONS'], *BuildkitTar::AS_ON_A_MAC.reject { |one| ENV['TAR_OPTIONS'].to_s.split.include?(one) }].compact.join(' ')
Open3.singleton_class.prepend(Module.new do
  %i[capture2e capture2 capture3 popen3 popen2 popen2e].each { |name| define_method(name) { |*all, **more, &block| super(*BuildkitTar.words(all), **more, &block) } }
end)

# ---------------------------------------------------------------- the Ruby of a Mac is 2.6
[File, Dir].each { |place| place.define_singleton_method(:exists?) { |path| exist?(path) } unless place.respond_to?(:exists?) }
Object.class_eval { def =~(_other) = nil } unless Object.method_defined?(:=~)         # any object could be asked

# ---------------------------------------------------------------- a target for tests that the project does not have
# Flutter's own Podfile names RunnerTests, and a project from before Flutter 3.10 has no such target. flb asks again with FL_PODS_WITHOUT=NAME: that one is left out when it
# stands inside another target and asks for no pod of its own.
module BuildkitWithout
  def target(name, options = nil, &block)
    return super unless ENV['FL_PODS_WITHOUT'] == name.to_s && !current_target_definition.root?
    parent = current_target_definition
    super
    own = parent.children.find { |one| one.name == name.to_s }
    parent.children.delete(own) if own && own.children.empty? && own.non_inherited_dependencies.empty?
  end
end

# ---------------------------------------------------------------- a file is made beside the one whose place it takes
# The gem that writes project files makes them in /tmp and moves them. It looks whether that is the same disk, but a folder that is mounted at a second place is one too, and
# nothing can be moved out of it: `pod install` ended with "Invalid cross-device link" in some containers.
module BuildkitBeside
  def default_tmpdir_for_file(file, folder) = folder || File.dirname(file)
end

# ---------------------------------------------------------------- the list of all pods
# `source 'https://github.com/CocoaPods/Specs.git'`, the line of older Podfiles, makes CocoaPods clone the whole history of that list, over a gigabyte. Its server has
# the same podspecs one by one. The Podfile.lock keeps the name that the Podfile uses.
module BuildkitSpecs
  HISTORY, SERVER = %r{\Ahttps?://github\.com/cocoapods/specs(\.git)?/*\z}i, 'https://cdn.cocoapods.org/'.freeze
  singleton_class.attr_accessor :named

  module Podfile
    def source(address)
      return super unless address.is_a?(String) && HISTORY.match?(address)
      BuildkitSpecs.named = address
      super(SERVER)
    end
  end

  module Lockfile
    def generate_spec_repos(*)
      made = super
      return made unless BuildkitSpecs.named && made.key?('trunk')
      kept = made.reject { |name, _| name == 'trunk' }
      kept.merge(BuildkitSpecs.named => Pod::YAMLHelper.sorted_array((Array(made[BuildkitSpecs.named]) + made['trunk']).uniq))
    end
    private :generate_spec_repos
  end

  # All of them are read later than this file, so each is taken when its body ends. The name comes from Module itself: a module can have a method `name` of its own.
  def self.wait
    left = { 'Pod::Podfile::DSL' => ->(one) { one.prepend(Podfile, BuildkitWithout) }, 'Pod::Lockfile' => ->(one) { one.singleton_class.prepend(Lockfile) },
             'Atomos' => ->(one) { one.singleton_class.prepend(BuildkitBeside) } }
    trace = TracePoint.new(:end) do |at|
      change = left.delete(Module.instance_method(:name).bind_call(at.self)) if at.self.is_a?(Module)
      change&.call(at.self)
      trace.disable if left.empty?
    end
    trace.enable
  end
end
BuildkitSpecs.wait
