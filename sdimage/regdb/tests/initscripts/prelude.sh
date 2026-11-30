# prelude.sh - sourced by the harness shell (the image's ARM BusyBox ash, under qemu) right
# before the init script under test: by sh_wrapper.sh when the kernel starts the script through
# its "#!/bin/sh" line, or directly for the sourced stock reference. Not shipped.
#
# Builtin echo / printf output that lands in the fake /sys, /proc or /dev trees is recorded in
# /trace/log, in order ("W <path> <data> <result>"), and applied with the kernel's sysfs GPIO
# semantics, so a script sees what it would see on the camera:
#   export N      creates gpioN/{direction,value} (direction "in"); a second export: EBUSY
#   unexport N    removes gpioN; a pin that is not exported: EINVAL
#   direction     in | out | high | low (out and low drive 0, high drives 1); else EINVAL
#   value         EPERM while the pin is an input (gpiolib-sysfs value_store); else 0 / 1
# Every side effect of the emulation is logged too ("EMU ..."), so the harness can replay the log
# and prove that it explains the final state of the fake trees (nothing was written untraced).
# Output anywhere else (console, pipes, other files) passes through unchanged.

__tlog() { command printf '%s\n' "$*" >> /trace/log; }

__terr() {   # $1 = path, $2 = data, $3 = errno name, $4 = message
    __tlog "W $1 $2 $3"
    command echo "sh: write error: $4" >&2
    return 1
}

# $1 = the text written; fd 9 = the redirection target. Returns 2 if the target is not traced.
__tw() {
    __p=$(/bin/busybox readlink /.proc/self/fd/9 2>>/trace/stderr) || __p=
    case "$__p" in
        /sys/*|/proc/*|/dev/*) ;;
        *) return 2 ;;
    esac
    __d=$1
    case "$__p" in
    /sys/class/gpio/export)
        case "$__d" in ''|*[!0-9]*) __terr "$__p" "$__d" EINVAL "Invalid argument"; return ;; esac
        __g=/sys/class/gpio/gpio$__d
        [ -e "$__g" ] && { __terr "$__p" "$__d" EBUSY "Device or resource busy"; return; }
        /bin/busybox mkdir "$__g"
        command echo in > "$__g/direction"
        command echo 0 > "$__g/value"
        command echo "$__d" >&9
        __tlog "W $__p $__d ok"
        __tlog "EMU dir $__g"
        __tlog "EMU file $__g/direction in"
        __tlog "EMU file $__g/value 0"
        ;;
    /sys/class/gpio/unexport)
        __g=/sys/class/gpio/gpio$__d
        case "$__d" in ''|*[!0-9]*) __terr "$__p" "$__d" EINVAL "Invalid argument"; return ;; esac
        [ -d "$__g" ] || { __terr "$__p" "$__d" EINVAL "Invalid argument"; return; }
        /bin/busybox rm -rf "$__g"
        command echo "$__d" >&9
        __tlog "W $__p $__d ok"
        __tlog "EMU rmdir $__g"
        ;;
    /sys/class/gpio/gpio*/direction)
        __v=${__p%/direction}/value
        case "$__d" in
            in)       __dd=in ;;
            out|low)  __dd=out; command echo 0 > "$__v"; __tlog "EMU file $__v 0" ;;
            high)     __dd=out; command echo 1 > "$__v"; __tlog "EMU file $__v 1" ;;
            *)        __terr "$__p" "$__d" EINVAL "Invalid argument"; return ;;
        esac
        command echo "$__dd" >&9
        __tlog "W $__p $__d ok"
        __tlog "EMU file $__p $__dd"
        ;;
    /sys/class/gpio/gpio*/value)
        if [ "$(/bin/busybox cat "${__p%/value}/direction")" = in ]; then
            __terr "$__p" "$__d" EPERM "Operation not permitted"; return
        fi
        case "$__d" in ''|*[!0-9]*) __terr "$__p" "$__d" EINVAL "Invalid argument"; return ;; esac
        [ "$__d" = 0 ] && __vv=0 || __vv=1
        command echo "$__vv" >&9
        __tlog "W $__p $__d ok"
        __tlog "EMU file $__p $__vv"
        ;;
    *)
        command echo "$__d" >&9
        __tlog "W $__p $__d ok"
        ;;
    esac
    return 0
}

echo() {
    exec 9>&1
    __tw "$*"; __rc=$?
    exec 9>&-
    if [ $__rc = 2 ]; then command echo "$@"; return; fi
    return $__rc
}

printf() {
    exec 9>&1
    __s=$(command printf "$@")
    __tw "$__s"; __rc=$?
    exec 9>&-
    if [ $__rc = 2 ]; then command printf "$@"; return; fi
    return $__rc
}
