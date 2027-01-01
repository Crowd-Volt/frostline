# For Ruby tools that were written on a Mac, fastlane among them: RUBYOPT=-r/PATH/TO/swb/on-path/bash.rb
# They begin a line with `set -o pipefail`, so that a build that fails is not hidden by what formats its words. Ruby gives a line to /bin/sh, which is bash on a Mac. The sh of
# Ubuntu and Debian does not know that word and runs nothing. Such a line, and no other, gets bash here.
require 'open3'
require 'pty'

module BuildkitBash
  def self.words(all)
    at = all.first.is_a?(Hash) ? 1 : 0                       # variables can stand before the line, and options behind it
    line, *more = all.drop(at)
    return all unless line.is_a?(String) && line.match?(/\Aset -o pipefail\b/) && more.all?(Hash)
    all.take(at) + ['/bin/bash', '-c', line] + more
  end
end
PTY.singleton_class.prepend(Module.new { def spawn(*all, &block) = super(*BuildkitBash.words(all), &block) })
Open3.singleton_class.prepend(Module.new { def popen2e(*all, **more, &block) = super(*BuildkitBash.words(all), **more, &block) })
