#!/bin/ash
# stub.sh - harness stand-in (ARM BusyBox ash) for every command of the scripts under test that
# changes state or touches hardware. The name it is called by picks the command; each call is
# recorded in /trace/log. Arguments are logged as [arg1][arg2]... so that word splitting and
# quoting differences show up. Not shipped. (It runs under /bin/ash directly, not through the
# fake root's /bin/sh wrapper, so that it never gets the trace prelude.)
#
# The harness gives every script a terminal as stdin (tty_run.py), like the console rcS has on
# the camera. A command started in the background ("cmd &") gets /dev/null as stdin instead (a
# shell without job control must do so; BusyBox ash forkchild()), so a stub without a terminal
# first logs "NOTTY <command> <args>": the dry run then knows that the script did not wait for it.
n=${0##*/}
log() { printf '%s\n' "$*" >> /trace/log; }
args() { for a in "$@"; do printf '[%s]' "$a"; done; }
[ -t 0 ] || log "NOTTY $n $(args "$@")"
case "$n" in
mknod)
    # mknod NAME TYPE MAJOR MINOR (no options: the scripts under test use none)
    case "$1" in -*) log "MKNOD $(args "$@") UNSUPPORTED"; exit 2 ;; esac
    if [ -e "$1" ] || [ -L "$1" ]; then
        log "MKNOD $1 $2 $3 $4 EEXIST"
        echo "mknod: $1: File exists" >&2
        exit 1
    fi
    [ $# = 4 ] || { log "MKNOD $(args "$@") BADARGS"; exit 2; }
    # a device node cannot be made in a user namespace: a marker file stands in for it
    printf '%s %s %s\n' "$2" "$3" "$4" > "$1" && log "MKNOD $1 $2 $3 $4 created"
    ;;
mkdir)
    new=""
    for a in "$@"; do case "$a" in -*) ;; *) [ -d "$a" ] || new="$new $a" ;; esac; done
    /bin/busybox mkdir "$@"; rc=$?
    log "CMD mkdir $* rc=$rc"
    for a in $new; do [ -d "$a" ] && log "MKDIR $a created"; done
    exit $rc
    ;;
mount)
    log "MOUNT $(args "$@")"
    case " $* " in
        *" -o bind "*|*" --bind "*) /bin/busybox mount "$@"; rc=$?; log "MOUNT-rc $rc"; exit $rc ;;
    esac
    ;;
ifconfig)
    log "IFCONFIG $(args "$@")"
    [ $# = 1 ] && printf '%s     Link encap:Ethernet  HWaddr 02:00:00:00:00:01\n' "$1"
    ;;
fw_printenv)
    log "FW_PRINTENV $(args "$@")"
    [ -f /trace/fw_env ] && cat /trace/fw_env
    rc=0; [ -f /trace/fw_rc ] && rc=$(cat /trace/fw_rc)
    [ "$rc" = 0 ] || echo "Cannot read environment, using default" >&2
    exit "$rc"
    ;;
sleep)
    log "SLEEP $(args "$@")"
    if [ -f /trace/real_sleep ]; then
        /bin/busybox sleep "$@"; rc=$?; log "SLEEP-rc $rc"; exit $rc
    fi
    ;;
enable_sensor)
    # the path it was started by: the vendor tool (/mnt/app) or ours (somewhere in the rootfs)
    case "$0" in /*) p=$0 ;; *) p=$(pwd)/${0#./} ;; esac
    log "CMD enable_sensor $(args "$@") path=$p cwd=$(pwd)"
    ;;
*)
    log "CMD $n $(args "$@")"
    ;;
esac
exit 0
