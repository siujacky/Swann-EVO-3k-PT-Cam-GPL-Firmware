#!/bin/ash
# sh_wrapper.sh - the fake root's /bin/sh in the init-script dry run (the image's BusyBox ash
# under qemu, as /bin/ash). Not shipped.
#
# The scripts under test are started the way the camera starts them: init execs /etc/init.d/rcS,
# rcS runs "$i start", and the kernel then reads the script's own "#!" line and permission bits.
# A script whose "#!" names an interpreter the image does not have (e.g. /bin/bash), or that is
# not executable, fails right there, as on the camera. When the "#!" line is "#!/bin/sh", the
# kernel runs this wrapper with the script path as $1: it runs the script with the trace prelude
# (prelude.sh) first, with the same $0 and arguments. Everything else is plain ash.
case "$1" in
    /etc/init.d/*) [ -f "$1" ] && exec /bin/ash -c '. /trace/prelude.sh; . "$0"' "$@" ;;
esac
exec /bin/ash "$@"
