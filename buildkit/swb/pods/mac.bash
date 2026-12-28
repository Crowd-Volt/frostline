# Every bash script that `pod install` or a phase of a build starts reads this first (BASH_ENV): programs of a Mac that scripts call by their full path. Bash takes a
# function of that name. `command` passes by the functions of the script itself, which may have a `cp` that calls /bin/cp.
[ -e /usr/bin/ditto ] || function /usr/bin/ditto { command ditto "$@"; }
[ -e /usr/bin/xcrun ] || function /usr/bin/xcrun { command xcrun "$@"; }
function /bin/cp { command cp "$@"; }                 # it is there, and it does not know -X, which React Native's script says; script-bin/cp does
# The one that was set before. It is this file itself when a script of a build or of a pod starts another build or `pod install`.
[ -z "${FL_BASH_ENV:-}" ] || [ "$FL_BASH_ENV" -ef "${BASH_SOURCE[0]}" ] || . "$FL_BASH_ENV"
