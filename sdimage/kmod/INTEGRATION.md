# kmod: cctv-sd's own GPL `motor.ko` and `gpio_driver.ko` (STOCK_AUDIT step 2 #6)

Clean-room GPL-2.0 replacements for the two ODM modules in the data partition
(`/mnt/data/modules/{motor,gpio_driver}.ko`): same module names, same device nodes, same command
syntax, replies, error codes, GPIO sequences and timing, same kernel log lines. Built against
upstream Linux 5.10.130 configured to the camera kernel's module ABI, checked against the stock
kernel's own export table, and tested offline in qemu **side by side with the stock modules**
(they load in the same test kernel, because its module ABI is the camera's).

Status: built, all offline tests pass. **Not yet run on the camera** - section 5 is the RAM-test
checklist, and `RAM-TEST-PENDING` says so until it has passed. Nothing here touches the data
partition: the stock modules stay where they are and are the fallback.

## 1. Files

| Path | What |
|---|---|
| `src/motor.c`, `src/gpio_driver.c`, `src/Kbuild` | the two modules (GPL-2.0-only) |
| `build_kmod.sh` | reproducible build (pinned + GPG-verified kernel.org tarball, pinned cross toolchain, config, ABI checks) |
| `config/vendor-abi.fragment` | kernel configuration (camera module ABI + a qemu test platform) |
| `keys/gregkh.asc`, `keys/autosigner.asc` | kernel.org stable-release key and checksum-autosigner key (both from kernel.org's WKD; fingerprints pinned in `build_kmod.sh`) |
| `tools/vendor_abi.py` | unpacks the stock zImage, reads its kallsyms and `__ksymtab`/`__ksymtab_gpl` |
| `tools/check_modules.py` | vermagic, `struct module`, relocations, imports vs the stock kernel's exports |
| `tools/abi_probe/` | build-time probe of every structure layout the modules touch (never shipped) |
| `tests/run_tests.sh`, `tests/kmodtest.c` | qemu tests (section 9) |
| `tests/s97media_modules.sh` | the S97media block of section 4, verbatim; the qemu tests run it with the camera's BusyBox |
| `tests/check_negative.sh` | shows that `check_modules.py` refuses a missing export, another vermagic, another `struct module` layout |
| `integration/make_diffs.sh`, `integration/*.diff` | the diffs of section 4, made from the files above against the current files and checked |
| `RAM-TEST-PENDING` | exists until the RAM test has passed with exactly `out/*.ko` (build.sh then prints a NOTE) |
| `out/motor.ko`, `out/gpio_driver.ko`, `out/SHA256SUMS`, `out/build-info.txt` | the artifacts |

- Build: `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/kmod/build_kmod.sh` (about 5
  minutes; `KMOD_WORK` = work dir, default `~/cctv-kmod`, 1.4 GB; `KMOD_OUT` = output dir,
  default `kmod/out`; both must be absolute). The cross toolchain is pinned
  (binutils-arm-linux-gnueabihf 2.42-4ubuntu2.11, gcc-13 / cpp-13-arm-linux-gnueabihf
  13.3.0-6ubuntu2~24.04.1cross1): another version stops the build, because the module bytes
  would change, unless `KMOD_OTHER_TOOLCHAIN=1`. Whenever the built modules differ from those in
  `out/`, the build says so and (for the default `KMOD_OUT`) writes `RAM-TEST-PENDING` again.
- Tests: `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/kmod/tests/run_tests.sh` (same
  `KMOD_WORK`; `quick` skips the mutants: about 2 minutes instead of 21). qemu comes from pinned Ubuntu
  packages: `apt-get download`, or the Launchpad librarian when the archive no longer has the
  pinned version (`KMOD_QEMU_FROM=launchpad` forces that); the SHA-256 pins hold either way.
- Diffs: `wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/kmod/integration/make_diffs.sh`
  makes the diffs of section 4 again against the current files and checks them.
- None of these touches `sdimage/out` or anything outside `kmod/` and the work dir. Four builds
  from scratch (the last one after the review changes) gave byte-identical modules.

## 2. The interface (what both modules do; decoded from the stock machine code)

Every statement below was read from the disassembly of the stock modules (relocations included)
and then confirmed by running the stock modules in qemu (section 9). Where STOCK_AUDIT.md 2.7
says otherwise, the audit is wrong; those points are marked **(audit)**.

### motor.ko

- Char region `stepper` (one `/proc/devices` line, dynamic major, minors 0 and 1), class
  `stepper`, devices `stepper0` (tilt, coils GPIO 28, 27, 26, 25) and `stepper1` (pan, GPIO 32,
  31, 30, 29). devtmpfs creates the nodes with mode 0600; on the camera BusyBox mdev, the hotplug
  helper that S01udev sets, then applies the default rule of its empty `/etc/mdev.conf`:
  **0660 root:root** - the same for the stock modules (the mode is mdev's, not the module's;
  tested in qemu with the camera's BusyBox). fops: open, read, write, `default_llseek`. Opening
  another minor of the major gives ENXIO.
- Load: GPIO 23, 24 (IR-cut) and 20 (IR LED) and all 8 coil pins are driven **low** (output).
  Lines are not requested (`gpio_to_desc()` only), so sysfs exports keep working. Default step
  period 1200 us, position 0, no limits (LONG_MIN/LONG_MAX) unless `pos_limits=<tilt>,<pan>`
  (array of 2 int, perm 0444; a value <= 0 means none; limits = +/- value/2).
- `write()`: at most 63 bytes, else EINVAL; EFAULT on a bad buffer; then **a 10 ms sleep**. The
  command code is the first character, arguments start after the first space (no space: no
  arguments). Return value = byte count on success.
  - `0 steps[,us]` and `2 steps[,us]`: relative move, clamped so that pos stays in the limits;
    **both replace a running move (audit: '0' is not busy-checked)**: the stock driver's EBUSY
    check for '0' compares the command character with the number 0 and never fires, so its
    "is busy" message is dead code. `us` (if parsed) sets the step period, minimum 500.
    No number: EINVAL.
  - `1 pos[,us]`: absolute move, target clamped to the limits; **EBUSY while moving** (silent).
  - `3`: stop (remaining steps 0; no further step, the coils go off when the worker next wakes,
    within one step period). One corner case, in both drivers alike: the worker reads the
    remaining steps, writes the coils and only then counts the step, so a stop that lands
    exactly in between is followed by that step and one step back (final position = the
    position at the stop). `4`: position := 0 (log "dev N position reset from X to 0"); a
    running move continues for its remaining steps.
  - `5 total`: limits [-total/2, total/2]; `5 0` removes them; EINVAL (+ log) if total < 0 or the
    current position is outside; limits do not stop a running move.
  - `6 1` / `6 0`: IR on / off on either device (one pending request, a later one replaces it);
    EINVAL (+ log) for other values. Any other code: EINVAL + "Unknown command code: %c".
- `read()`: **a 10 ms sleep**, then
  `pos: <pos>, status: moving|idle, limits: [<min>, <max>]\n` (**audit: the order is [min, max]**,
  e.g. `limits: [-2048, 2048]`; onvifd parses it this way). "moving" = steps remaining != 0.
  Standard file-position semantics (`simple_read_from_buffer`): a second read returns EOF until
  lseek(0); writes do not move the file position.
- One kernel thread `unified_stepper_ir_thread` does everything. It sleeps until a motor has
  steps or an IR request is pending, then: the IR request first, then **motor 0's whole move,
  then motor 1's (never both at once; a diagonal move tilts first, then pans)**, then loops. An IR
  request that arrives during a move waits until the move ends. A step: phase := (phase +/- 1)
  mod 8 of the half-step table 1000, 1100, 0100, 0110, 0010, 0011, 0001, 1001 (coil order as
  listed above; the phase starts at 0 at load and is not reset by '4'), position += 1, then
  `usleep_range(us, us + 100)`. When a move ends, the motor's 4 coils go low.
- IR on: 23 := 0, 100 ms, 24 := 1, 100 ms, 23 := 0, 100 ms, 24 := 0, 100 ms, 20 := 1.
  IR off: 20 := 0, 50 ms, 23 := 1, 100 ms, 24 := 0, 100 ms, 23 := 0, 100 ms, 24 := 0, 100 ms.
  So the latching IR-cut coil gets a **~200 ms pulse (audit: 100 ms)**: 24 for "on", 23 for "off";
  the LED switches ~400 ms after the request (on) or at once (off). (msleep at HZ=500: 102 ms.)

### gpio_driver.ko

- Misc device `gpio` (major 10, dynamic minor) -> `/dev/gpio` (bindlocal.so recognises it by
  this path; mode as for the stepper nodes). Only `unlocked_ioctl` (read/write: EINVAL).
  Argument: 5 x int32 `{group, pin, val, both, rising}`; `pin` is the global GPIO number,
  `group` is only a tag (stored, matched, reported back). The 20 bytes are copied first
  (EFAULT), then cmd > 6 is EINVAL.
- `1` set up {group, pin}: val == 0 input, else output driven low. **Limit checked first**: 20 slots
  (EBUSY + "GPIO limit reached"), then {group, pin} already set up: EALREADY + "GPIO %u-%u already
  configured" (the app triggers this 3 times per start for 0-17, as on stock). The same GPIO with
  another group is a new slot. A pin that is not set up gives EINVAL for 0, 3, 6.
- **`2` never reaches the driver (audit: "set value")**: ioctl number 2 is `FIGETBSZ` (`_IO(0,2)`);
  the VFS answers it for every file: it writes the block size of `/dev`'s file system (4096) over
  `group` and returns 0. Identical for the stock module (tested), so the app's working "set" is
  `6`: drive the pin to val (!= 0 = high). (Both drivers treat 2 like 6 in their code; it is
  unreachable on this kernel.)
- `3`: val := level, the whole struct is copied back. `4`: val := group, both := pin of the last
  interrupt (other fields unchanged), copied back. `5`: register pid = val (0 or negative: none).
- `0`: edge interrupt for a set-up pin: flags IRQF_SHARED | (both == 1 ? both edges : rising == 1
  ? rising : falling) (exact 1s only; e.g. flag 131 for the button, as in the stock boot log).
  EALREADY (+ log) if asked before for that slot, EINVAL if the pin has no IRQ, else request_irq's
  error. The hard-IRQ handler records the last group/pin and, if a pid > 0 is registered, sends
  real-time signal 44 with si_code SI_KERNEL and si_int = (group << 16) | pin to that pid (looked up
  in the initial pid namespace); "No such pid N" if it is gone. bindlocal.so swallows the app's cmd 5,
  so on the camera no signal is ever sent (the IRQ still fires and is counted in /proc/interrupts).

### Differences to the stock modules (all outside the interface; shown by the tests)

| Where | Stock | Ours | Why |
|---|---|---|---|
| unload of motor.ko during a move | the coils stay energised | coils switched off | heat; safer |
| unload of gpio_driver.ko / its error paths | `gpiod_put()` on lines it never requested: this unexports and frees other users' sysfs exports (test: onvifd-style export of GPIO 16 vanishes) | lines are never put; only requested IRQs are freed | stock bug |
| motor.ko init error paths | `cdev_del()` twice after a `device_create()` failure; `gpiod_put()` on lines it never requested | clean unwind (tested: the stock module loads afterwards) | needed for the fallback |
| `/sys/module/<name>/version` | absent | `cctv-sd-1` (MODULE_VERSION) | tells which one is loaded |
| gpio_driver ioctls | unlocked | serialized by a mutex | concurrency only |
| modinfo | ODM author, license "GPL" | author "cctv-sd", license "GPL v2" | ours |

## 3. Vendor kernel ABI and how the build matches it

The camera kernel has no `/proc/config.gz`. Each ABI-relevant option was derived from the stock
image (`tools/vendor_abi.py`: 30,686 kallsyms, 3,831 + 3,612 exports, every export address equal to
its kallsyms address) and from the stock modules:

| Fact | Evidence |
|---|---|
| vermagic `5.10.130 preempt mod_unload ARMv7 thumb2 p2v8`, no MODVERSIONS | all stock modules; no `__versions`/`__kcrctab` |
| UP (no SMP), no spinlock/mutex debugging, no lockdep | no `_raw_spin_lock*` exported (inline UP locks); stock `struct mutex` = 12 bytes; empty `lock_class_key`s in the stock .bss; no `debug_mutex_init`/`lockdep_*` |
| `struct module` 0x1C0, init 0xD0, exit 0x194 | stock `.gnu.linkonce.this_module`; forces: no UNUSED_SYMBOLS, no MODULE_SIG, no MODULES_TREE_LOOKUP (no PERF_EVENTS/TRACING), GENERIC_BUG, KALLSYMS, KPROBES (`register_kprobe` exported) and TREE_SRCU (`srcu_batches_completed`), no TRACEPOINTS (`tracepoint_probe_register` absent) and no JUMP_LABEL (`static_key_slow_inc` not exported), ARM_UNWIND + ARM_MODULE_PLTS (stock `.ARM.exidx`, `.plt`; `get_module_plt` in kallsyms) |
| PREEMPT, PREEMPT_RCU | vermagic; `preempt_schedule`, `__rcu_read_lock` exported (stock gpio_driver imports it) |
| no CPU_SW_DOMAIN_PAN, no LPAE | stock copy_from_user has no DACR switch; `cpu_v7_switch_mm` writes a 32-bit TTBR0 |
| DEBUG_ATOMIC_SLEEP | stock imports `__might_sleep`/`__might_fault` |
| FS_POSIX_ACL, no SECURITY | stock `stepper_open`: inode->i_rdev at 0x2c, file->private_data at 0x80; `posix_acl_create` exported, no `security_*` |
| no STACKPROTECTOR / HARDENED_USERCOPY / sanitizers | no `__stack_chk_*`, `__check_object_size`, `__asan_*`, `__ubsan_*` |
| HZ = 500 | `jiffies_to_msecs` is `j * 2` |
| 32-bit time syscalls, epoll, signalfd, inotify; no eventfd/timerfd/io_uring | kallsyms (`*_time32`; the others alias `sys_ni_syscall`) |

`config/vendor-abi.fragment` sets these on `allnoconfig` (build_kmod.sh fails if any line does not
hold). `tools/abi_probe` then compares 26 layouts of this tree with the stock modules' offsets
(struct module, inode.i_rdev, file.private_data, cdev size/owner, mutex, wait queue head/entry,
miscdevice, file_operations slots, kernel_siginfo si_code/si_int, kernel_param, kparam_array,
thread_info.addr_limit, THREAD_SIZE, L1 cache line): all equal. `tools/check_modules.py` (run by
the build, result PASS) checks for each module: vermagic and name equal to stock, no
`__versions`, struct module size and init/exit offsets equal to stock, **every undefined symbol
exported by the stock kernel** (motor 39, gpio_driver 24; new compared to stock: only
`simple_write_to_buffer`, `simple_read_from_buffer`, `__aeabi_unwind_cpp_pr1`, `__mutex_init`,
`mutex_lock/unlock` - all exported), no sections needing missing features, and only relocation
types the stock modules use (`-mword-relocations`: R_ARM_ABS32, THM_CALL, THM_JUMP24, PREL31).
Every kernel structure the modules touch inline or embed is in that probe: the inline accesses
are inode->i_rdev (iminor), file->private_data and cdev.owner in motor.ko (the same offsets as in
the stock code, checked by disassembly: `ldr [r0,#0x2c]`, `str [r1,#0x80]`, owner at cdev+0x24)
and the kernel_siginfo fields si_signo/si_code/si_int that gpio_driver's interrupt handler fills
after `clear_siginfo()`; the static `file_operations`, `miscdevice` and
`kernel_param`/`kparam_array` initialisers and the embedded `cdev`, `mutex` and wait queue
depend on those layouts too. User copies go through the exported
`simple_{read_from,write_to}_buffer`, so there is no inline uaccess or thread_info code (the
disassembly of ours has no stack-pointer masking and no mrc/mcr; the stock modules have 2 + 4
inline `thread_info->addr_limit` reads from `access_ok()`); no jiffies, no dynamic memory, no
spinlocks.

## 4. Changes to files this component does not own

Two required diffs (S97media, build.sh) and one optional (STOCK_AUDIT.md). They are the files in
`integration/`: `make_diffs.sh` makes them from `tests/s97media_modules.sh` and its build.sh
lines against the current files (the first line of each names the SHA-256 of the file it was
made against; `patch` skips it), applies each to a copy with `patch -F0`, parses the result
(S97media with the camera's BusyBox ash, build.sh with bash) and checks that the blocks below are
the files. Last run: 2026-11-28 (see section 9). Apply from `C:\cctv-1` (WSL `/mnt/c/cctv-1`)
with `patch -p1 < sdimage/kmod/integration/<file>`. If a file changed since, run
`make_diffs.sh` again (then `make_diffs.sh update` refreshes the blocks here).

**v0.8: both required diffs are applied** (section "v0.8 integration" at the end): do not apply them
again. `S97media.diff` is the applied text; `build.sh.diff` was made again on 2026-11-29 against the
integrated `build.sh` (its blocks were placed by hand), so a forward `patch` refuses both as
"previously applied" and `patch -R -p1` takes either out exactly (`-F0`). `make_diffs.sh` is the
pre-integration tool: on the v0.8 tree it stops at the S97media step (the two stock insmod lines are no
longer in a row) and writes nothing.

Other components' pending changes, checked by `make_diffs.sh`:
- The two stock lines `insmod /mnt/data/modules/gpio_driver.ko` and `.../motor.ko` stay in
  S97media, unchanged: they are the fallback, each now preceded by `kmod_ours <module> ||`.
  The assets tests (`assets/tests/build_checks.sh` fixture O2, `assets/tests/check_parts.py`) and
  enable_sensor's edits of them anchor on the motor line; their fixture edit still applies and
  parses (checked). `assets/init_refs.py` therefore keeps requiring both stock modules in the data
  image (section 9).
- **enable_sensor's B-S97media.diff** replaces the line after ours (`cd /mnt/app &&
  ./enable_sensor`). `S97media.diff` has one line of context, so it applies with `-F0` before
  and after B. B after ours applies only with fuzz 2 (its context has the two stock lines in a
  row; the result is then the same file as B first, checked): rather apply B first, or let
  `enable_sensor/integration/make_diffs.py` regenerate B (its edit is anchored on the
  enable_sensor line, which ours keeps).
- The build.sh hunks touch no one else's: `make_diffs.sh` applies ours before and after each of
  the pending build.sh hunks of enable_sensor (B), libs, wpa and tools-c, and after all four
  together, each with `-F0`.

`sdimage/overlay/etc/init.d/S97media` (the block is `tests/s97media_modules.sh`, verbatim):

<!-- integration/S97media.diff -->
```diff
# sdimage/overlay/etc/init.d/S97media: against the file with sha256 f42b1537a5dfa133c3cb4a79264bdfbf63ff436951c7eb704eba5de9b7a82775
--- a/sdimage/overlay/etc/init.d/S97media
+++ b/sdimage/overlay/etc/init.d/S97media
@@ -36,3 +36,38 @@
     done
+    # pan/tilt + IR-cut (motor) and the vendor app's /dev/gpio (gpio_driver): cctv-sd's own GPL
+    # modules with the same interface (/lib/modules/cctv, built by sdimage/kmod) come first. The
+    # stock ones (the two insmod lines at the end) are loaded instead when ours cannot be loaded,
+    # when /mnt/persist/cctv/kmod-stock exists (back to the stock modules without a new image:
+    # touch it and reboot; a factory reset removes it), and for one boot after a boot with ours
+    # that ended within 10 minutes (crash guard: an oops reboots the camera 10 s later, so a crash
+    # at every start would be a reboot loop). kmod-trying exists from here until 10 minutes of
+    # uptime, so any shorter boot (a crash, a power cut, but also a reboot: inittab unmounts
+    # /mnt/persist before anything could remove the file) makes the next boot use the stock ones;
+    # the boot after that tries ours again. A RAM-test or maintenance boot (console=ttyAMA0) has
+    # no guard: someone is watching it, and the boot after it is a normal one again.
+    kmod_why=
+    kmod_try=/mnt/persist/cctv/kmod-trying
+    if [ -e /mnt/persist/cctv/kmod-stock ]; then
+      kmod_why="/mnt/persist/cctv/kmod-stock exists"
+    else
+      case " $(cat /proc/cmdline) " in
+        *" console=ttyAMA0"*) ;;
+        *) if [ -e $kmod_try ]; then
+             rm -f $kmod_try; sync -f /mnt/persist
+             kmod_why="crash guard: the last boot with ours ended within 10 minutes"
+             echo "cctv-sd: kmod: $kmod_why, stock modules for this boot" > /dev/kmsg
+           elif : > $kmod_try; then
+             sync -f /mnt/persist
+             ( sleep 600; rm -f $kmod_try; sync -f /mnt/persist ) < /dev/null > /dev/null 2>&1 &
+           fi ;;
+      esac
+    fi
+    kmod_ours() {   # <module>: 0 when ours is loaded, else 1 and the stock one (next line) loads
+      [ -z "$kmod_why" ] && [ -f /lib/modules/cctv/$1.ko ] && insmod /lib/modules/cctv/$1.ko && return 0
+      echo "[sd] media: $1: using the stock module${kmod_why:+ ($kmod_why)}"
+      return 1
+    }
+    kmod_ours gpio_driver ||
     insmod /mnt/data/modules/gpio_driver.ko
+    kmod_ours motor ||
     insmod /mnt/data/modules/motor.ko
```

`sdimage/build.sh`: install the modules after the overlay checks (the hunk checks the overlay's
S97media, so it has to come after the overlay), and a NOTE while `kmod/RAM-TEST-PENDING` exists,
like regdb's. The delivered diff (2026-11-28, against build.sh `e8883506...`) put the module block
right before the regdb block and the NOTE after regdb's NOTE at the very end. v0.8 has the module
block right after the regdb block and the NOTE right before the SHA256SUMS line (section "v0.8
integration"); the diff below is that integrated state (made against the v0.8 build.sh, applied):

<!-- integration/build.sh.diff -->
```diff
# sdimage/build.sh as integrated in cctv-sd v0.8 (sha256 360b4aea90a77e042846470ff9c26d606552d7a7c7f1cfe8fafd6ff16f8f7568): ALREADY APPLIED - do not apply it again (patch refuses it as previously applied); patch -R -p1 takes kmod's two blocks out again
--- a/sdimage/build.sh
+++ b/sdimage/build.sh
@@ -111,6 +111,21 @@
         "$R/lib/firmware/"
 echo "   + /lib/firmware/{regulatory.db,regulatory.db.p7s,LICENSE.wireless-regdb} ($(sed -n 1p "$HERE/regdb/build-info.txt" | cut -d' ' -f1-2), ISC)"
 
+echo "== kernel modules (byte-exact copy; built by kmod/build_kmod.sh, loaded by S97media)"
+# cctv-sd's own GPL-2.0 motor.ko + gpio_driver.ko (STOCK_AUDIT.md step 2 #6, kmod/INTEGRATION.md).
+# The stock ones stay in the data partition: S97media loads them when ours cannot be loaded, when
+# /mnt/persist/cctv/kmod-stock exists, and for one boot after a boot with ours that ended early.
+( cd "$HERE/kmod/out" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: kmod/out does not match kmod/out/SHA256SUMS"; exit 1; }
+install -d "$R/lib/modules/cctv"
+for m in motor gpio_driver; do
+    install -m 644 "$HERE/kmod/out/$m.ko" "$R/lib/modules/cctv/$m.ko"
+    v=$(tr '\0' '\n' < "$R/lib/modules/cctv/$m.ko" | sed -n 's/^vermagic=//p')
+    [ "$v" = "5.10.130 preempt mod_unload ARMv7 thumb2 p2v8 " ] || { echo "ERROR: $m.ko vermagic '$v'"; exit 1; }
+done
+grep -q '/lib/modules/cctv/' "$R/etc/init.d/S97media" && grep -q 'kmod-trying' "$R/etc/init.d/S97media" ||
+    { echo "ERROR: S97media does not load /lib/modules/cctv with the crash guard (kmod/INTEGRATION.md)"; exit 1; }
+echo "   + /lib/modules/cctv/{motor,gpio_driver}.ko (GPL-2.0; source and build: kmod/)"
+
 echo "== wpa_supplicant (byte-exact copy; built by wpa/build_wpa.sh: hostap 2.12, static, replaces the stock 2.11)"
 # The stock binary is a dynamic uClibc build with GPL-3.0 wolfSSL inside; ours is static musl with
 # hostap's own crypto (nl80211 + wext, control socket, AP mode; no EAP / WPS / P2P / SAE). Same path
@@ -226,6 +241,13 @@
     echo "ERROR: rootfs.sq is $size bytes, over the $MAX_INITRD-byte initrd window"; exit 1
 fi
 cp "$STOCK/kernel.bin" "$OUT/zImage"
+# reminder while cctv-sd's own kernel modules (kmod/) have not passed their RAM test; the marker
+# file goes once they have (build_kmod.sh writes it again whenever the module bytes change)
+if [ -e "$HERE/kmod/RAM-TEST-PENDING" ]; then
+    echo "== NOTE: this image contains cctv-sd's own motor.ko / gpio_driver.ko, NOT yet RAM-tested on the"
+    echo "   camera: RAM-test it (sdimage/V08_RAMTEST.md) before any flash. Delete"
+    echo "   sdimage/kmod/RAM-TEST-PENDING once the test passed."
+fi
 ( cd "$OUT" && sha256sum zImage rootfs.sq > SHA256SUMS )
 echo "== done: rootfs.sq $size bytes (limit $MAX_INITRD)"
 cat "$OUT/SHA256SUMS"
```

The patched build.sh was run on a scratch copy of the tree (section 7): it installs both files,
and the hunk refuses a module whose bytes do not match `out/SHA256SUMS` and an S97media without
`/lib/modules/cctv` or without the crash guard. `build_parts.sh` needs no change: the data
partition keeps the stock modules as the fallback, and its reference check
(`assets/init_refs.py`) keeps requiring `/mnt/data/modules/{gpio_driver,motor}.ko`, so a later
data image cannot silently drop the fallback.

Optional README line for "Building": "Kernel modules (only when changing them):
`wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/kmod/build_kmod.sh`, tests
`kmod/tests/run_tests.sh`."

Optional, `STOCK_AUDIT.md` 2.7 corrections (the four errors of section 2, verified against the
stock modules in qemu; the audit keeps one bullet per line, so the changed lines are long):

<!-- integration/STOCK_AUDIT-optional.diff -->
```diff
# STOCK_AUDIT.md (optional): the four corrections to section 2.7 of kmod/INTEGRATION.md section 2, against the file with sha256 34db21469299a304b647d0a83f6928665a0faa8ac692ba6f3cd6a3572ca86529
--- a/STOCK_AUDIT.md
+++ b/STOCK_AUDIT.md
@@ -507,2 +507,2 @@
-- Role: `/dev/stepper0` is tilt (GPIO 28, 27, 26, 25) and `/dev/stepper1` is pan (GPIO 32, 31, 30, 29), as onvifd uses them. Decoded behaviour: an 8-phase half-step table (1000, 1100, 0100, 0110, 0010, 0011, 0001, 1001). One step per `usleep_range(d, d+100)`, with d = 1200 µs by default and at least 500 µs. The coils are switched off after each move. One kernel thread serves both motors.
-- Write commands (up to 63 bytes, "code arguments"): `0 steps[,us]` relative move (busy error while moving); `2 steps[,us]` relative move that overrides a running one; `1 pos[,us]` absolute move; `3` stop; `4` set the position to 0; `5 total` limits of plus/minus total/2 (0 = no limits); `6 1` IR on (a 100 ms pulse on GPIO 24 moves the IR-cut filter out, then the IR LED on GPIO 20 goes on); `6 0` IR off (GPIO 20 off, then a 100 ms pulse on GPIO 23). A read returns `pos: N, status: moving|idle, limits: [max, min]`.
+- Role: `/dev/stepper0` is tilt (GPIO 28, 27, 26, 25) and `/dev/stepper1` is pan (GPIO 32, 31, 30, 29), as onvifd uses them. Decoded behaviour: an 8-phase half-step table (1000, 1100, 0100, 0110, 0010, 0011, 0001, 1001). One step per `usleep_range(d, d+100)`, with d = 1200 µs by default and at least 500 µs. The coils are switched off after each move. One kernel thread serves both motors: the IR request first, then motor 0's whole move, then motor 1's (never both at once); a read or write first sleeps 10 ms (checked by running the stock module in qemu: sdimage/kmod).
+- Write commands (up to 63 bytes, "code arguments"): `0 steps[,us]` and `2 steps[,us]` relative move that replaces a running one (the stock code meant '0' to fail while moving, but that check compares the command character with 0 and never fires); `1 pos[,us]` absolute move (EBUSY while moving); `3` stop; `4` set the position to 0; `5 total` limits of plus/minus total/2 (0 = no limits); `6 1` IR on (a pulse of 2 x 100 ms on GPIO 24 moves the IR-cut filter out, then the IR LED on GPIO 20 goes on); `6 0` IR off (GPIO 20 off, 50 ms, then 2 x 100 ms on GPIO 23). A read returns `pos: N, status: moving|idle, limits: [min, max]`.
@@ -517,1 +517,1 @@
-- Role: the misc device `/dev/gpio`, with ioctl commands 0–6 on a 20-byte structure {group, pin, val, both, rising}: set a pin to input or output (up to 20 pins), set or get its value, ask for an edge interrupt (rising, falling or both), and register a process (command 5). Each interrupt sends real-time signal 44 with the value (group << 16) | pin to that process. The vendor app uses it for the reset button and the status LEDs, and maybe other pins (not listed). `bindlocal.so` swallows command 5 and the writes to pins 19 and 21. onvifd uses sysfs GPIO instead (`gpio_min.c`).
+- Role: the misc device `/dev/gpio`, with ioctl commands 0–6 on a 20-byte structure {group, pin, val, both, rising}: set a pin to input or output (up to 20 pins), set (command 6; command 2 never reaches the driver: ioctl number 2 is the VFS's FIGETBSZ) or get its value, ask for an edge interrupt (rising, falling or both), and register a process (command 5). Each interrupt sends real-time signal 44 with the value (group << 16) | pin to that process. The vendor app uses it for the reset button and the status LEDs, and maybe other pins (not listed). `bindlocal.so` swallows command 5 and the writes to pins 19 and 21. onvifd uses sysfs GPIO instead (`gpio_min.c`).
```

**Decision on the fallback: yes, in three cases.**
- `insmod` of ours fails: nothing of it is left (tested for three failure points in its init)
  and the stock module from the data partition is loaded, so pan/tilt and IR keep working; the
  console shows `insmod: can't insert ...` and `[sd] media: motor: using the stock module`.
- `/mnt/persist/cctv/kmod-stock` exists: the way back to the stock modules without a new image
  (needs a shell: SSH, or a maintenance boot). It is RAM-tested in section 5, item 13.
- **Crash guard** (normal boots only): an oops panics the camera and it reboots 10 s later
  (rcS: panic_on_oops, panic=10), so a crash in our code at every start would make a flashed
  camera loop. S97media creates `/mnt/persist/cctv/kmod-trying` before it loads ours, and a
  background job removes it after 10 minutes of uptime. If the file is still there at the next
  boot, that boot ended within 10 minutes: this boot removes it and loads the stock modules
  (dmesg: `cctv-sd: kmod: crash guard: the last boot with ours ended within 10 minutes, stock
  modules for this boot`), and the boot after it tries ours again. So a crash early in every
  boot costs one bad boot per reboot of the camera instead of a loop. A false alarm - any boot
  shorter than 10 minutes: a power cut, a watchdog reset, but also a clean reboot from the web
  page or `reboot`, because inittab's `::shutdown:/bin/umount -a -r` runs before init signals
  the processes, so nothing could remove the file in time (BusyBox init.c,
  `run_shutdown_and_kill_processes`) - costs one boot with the stock modules, which is how the
  camera ran before. It is never sticky: a power flicker cannot leave the camera on the stock
  modules for good. A RAM-test or maintenance boot (`console=ttyAMA0`, the test onvifd and
  S81mount_fs use too) skips the guard entirely: it is watched, and the boot after it is a
  normal one. If the settings partition is read-only (S02fs_config's fallback mount), the file
  cannot be made and the guard is off.
- Not covered automatically: a module that loads and misbehaves without crashing, and a crash
  later than 10 minutes into a boot (section 6). That is what the RAM test is for.

## 5. On-camera RAM-test checklist (testboot, serial console)

**For v0.8, run `sdimage/V08_RAMTEST.md` instead** (it carries every check of this section: A1.7, A2
"own kernel modules", A3, A5, A7, A8, F1). This section stays the background (what each line means), and
the checklist for a later change of the modules alone. Where the two differ, V08_RAMTEST.md is right: in v0.8
onvifd calibrates pan/tilt once per boot (items 3 and 8 below).

Expected values come from the stock boot log `sdimage/logs/boot-20261128-184729.log` and the qemu
runs. A testboot has `console=ttyAMA0`, so the crash guard is off in it by design (item 14 is for
the first normal boots after flashing).

1. Boot console, after `[sd] media: MMZ ...`: `gpio driver installed!`, then
   `stepper_single_kthread_numeric: Initializing driver for 2 motors...`, `Received 0 limit
   parameter(s).`, `Motor 0 has no limits.`, `Motor 1 has no limits.`, `Driver loaded
   successfully`, `Unified kthread started` - exactly as stock. There must be **no**
   `insmod: can't insert` and no `[sd] media: ...: using the stock module` line.
   `ls /mnt/persist/cctv/kmod-trying` -> `No such file or directory` (no guard in a testboot).
2. `cat /sys/module/motor/version /sys/module/gpio_driver/version` -> `cctv-sd-1` twice (ours are
   loaded; with stock modules the files do not exist). `grep -E '^(motor|gpio_driver) ' /proc/modules`
   -> both `Live`. `ls -l /dev/stepper0 /dev/stepper1 /dev/gpio` -> character devices
   `crw-rw----` root root (0660 from mdev's default rule, the same with the stock modules;
   `crw-------` would mean that the hotplug helper did not handle them, which is not the
   modules' doing - compare with a stock boot), stepper minors 0/1 on one major, gpio major 10.
   `ps | grep unified` -> the `[unified_stepper]` kernel thread.
3. Calibration at start: the camera sweeps to its end stops and back, as with stock. Who does it
   depends on the image: the vendor app (about a minute after `[sd] main app started`) as long as
   S98tuning does not create `/tmp/booted` (v0.7, and v0.8 with `ptz_calibrate=app`); onvifd
   (onvif/ptz, camera.conf `ptz_calibrate=auto`, logged in `/var/log/onvifd/current`) once S98tuning
   does - v0.8's default (V08_RAMTEST.md A1.11, A3).
   The kernel lines are the same either way: `dmesg | grep stepper_single` adds `dev 0 position
   limits removed.`, `dev 0 position reset from 448 to 0`, `dev 0 position limits updated to
   [-448, 448].` and the same for dev 1 with 2048 (onvifd repeats an axis if another program
   moved it meanwhile: then these lines come twice). Then `cat /dev/stepper0 /dev/stepper1` ->
   `pos: 0, status: idle, limits: [-448, 448]` and `pos: 0, status: idle, limits: [-2048, 2048]`.
4. `dmesg`: `request_irq for pin 16, flag = 131, irq_num = 69` and three `GPIO 0-17 already
   configured` (as stock). No `Oops`, `BUG:` or `WARNING:` trace naming `motor` or `gpio_driver`,
   no `Unknown command code`, no `Invalid IR mode` (compare with a stock boot log for the rest).
5. Manual moves (console): `echo "2 200" > /dev/stepper1; sleep 1; cat /dev/stepper1` -> pans,
   then `pos: 200, status: idle`; `echo "1 0" > /dev/stepper1` -> back; `echo "2 100" > /dev/stepper0`,
   `echo "1 0" > /dev/stepper0` -> tilt. `echo "5 100" > /dev/stepper0` is NOT to be tried (it
   would override the calibrated limits; restart the app or rerun the calibration if it happens).
   After a move the motor must not hum or get warm (coils off).
6. onvifd PTZ from the PC: web page arrows, or
   `curl -X POST -H 'X-CCTV-Request: 1' -d 'move=left' http://<camera>/api/ptz`, then `move=stop`,
   `move=home`; `GET /api/status` (`pan_steps`, `tilt_steps`, limits) and `/api/debug`
   (`stepper_pan`, `stepper_tilt` = the read text) follow the moves; an ONVIF client's
   ContinuousMove / AbsoluteMove / presets work as before.
7. IR: `echo "6 1" > /dev/stepper0` -> IR-cut clicks, IR LEDs glow (visible through a phone
   camera) after ~0.4 s; `echo "6 0" > /dev/stepper0` -> click, LEDs off. The LED pin can be read
   the way S04gpio already handles it at every boot: `echo 20 > /sys/class/gpio/export; cat
   /sys/class/gpio/gpio20/value; echo 20 > /sys/class/gpio/unexport` -> `1` after "6 1", `0` after
   "6 0" (the driver never requests its lines, so the temporary export does not disturb it). In the
   dark the vendor app switches IR itself (cover the lens/light sensor) - same result as stock.
8. Tracking: "Tracking" on in the web page (the app restarts, ~60 s; it recalibrates only without
   `/tmp/booted`, so not in v0.8: V08_RAMTEST.md A5.9), then walk through the view: the camera
   follows (the app's relative moves).
9. Button and lights (onvifd, sysfs): short press -> nothing; 2 s hold -> blue light flashes fast
   (do not hold 10 s). `grep gpio_int /proc/interrupts` -> the count rises with each press and
   release (our handler runs; no signal is sent, bindlocal.so swallows the app's cmd 5). The status
   lights keep following onvifd only (bindlocal.so still swallows the app's writes to 19/21: it
   recognises the device by the fd's path, `/dev/gpio`, which is unchanged):
   `ls -l /proc/$(pidof swann_2505ac)/fd | grep -E 'gpio|stepper'` lists `/dev/gpio` and the
   stepper nodes held open by the app.
10. Speaker (the app drives GPIO 17 through /dev/gpio): talk-back or any sound the app plays is
    heard, as on stock.
11. `/var/log/main/current`: no `Failed to open vertical motor device`, `Failed to open horizontal
    motor device`, `invalid motor direction`, `lseek failed`, `read failed`, and no `insmod` error
    lines (the app has an `insmod %s` path for gpio_driver.ko; if it ever runs it, it fails with
    "File exists" exactly as with the stock module loaded).
12. 15 minutes of normal use (PTZ from the page, IR switch, a tracking session): `dmesg` clean,
    `/api/debug` memory stable, no reboot (a testboot does not arm the watchdog, so watch the
    console for a panic instead).
13. The way back (`kmod-stock`), once: `touch /mnt/persist/cctv/kmod-stock && sync -f /mnt/persist`
    (one empty file in the settings partition; the flashed v0.7 never reads it), then testboot
    the same image again. Console: `[sd] media: gpio_driver: using the stock module
    (/mnt/persist/cctv/kmod-stock exists)` and the same for motor; `ls /sys/module/motor/version`
    -> `No such file or directory` (the stock module is loaded); calibration as in 3;
    `echo "2 100" > /dev/stepper1` pans, `echo "6 1" > /dev/stepper0` and `echo "6 0" >
    /dev/stepper0` switch IR as in 7. Then
    `rm /mnt/persist/cctv/kmod-stock && sync -f /mnt/persist` (a later v0.8 would otherwise keep
    using the stock modules).
14. After flashing (first normal boots; needs SSH, or wait and look later): within 10 minutes of a
    boot `ls /mnt/persist/cctv/kmod-trying` exists and `ps | grep 'sleep 600'` shows the timer;
    after 10 minutes both are gone. If a boot ends within 10 minutes (a crash, a power cut, a
    watchdog reset, also a reboot), the next boot loads the stock modules once (dmesg `cctv-sd:
    kmod: crash guard ...`, no `/sys/module/motor/version`) and the one after it ours again: so
    when setting the camera up after flashing, a boot with the stock modules after a quick
    reboot is expected. Not testable in a testboot (no guard there); the logic was tested in
    qemu with the camera's BusyBox.

## 6. Risks and rollback

- Risk: a hardware-specific difference qemu cannot show (the real GPIO controller instead of
  gpio-mockup). Both modules call the same gpiolib functions in the same order as stock
  (`gpio_to_desc`, `gpiod_direction_*`, `gpiod_set_value[_cansleep]`, `gpiod_get_value`,
  `gpiod_to_irq`), so the camera's controller sees the same calls; still unverified until the RAM
  test.
- Risk: an oops in our code panics the camera (panic_on_oops, reboot after 10 s). A crash within
  10 minutes of every boot no longer loops a flashed camera: the crash guard (section 4) makes the
  next boot use the stock modules, so it costs one bad boot per reboot of the camera (a few
  minutes without video each time). **Not covered**: a crash later than 10 minutes into a boot,
  for example at the first IR switch at dusk. The camera then reboots into ours again and would
  crash again at the same trigger - about once per trigger (daily), not a loop, but a recurring
  outage of a minute or two until someone sets `kmod-stock` (SSH, or a maintenance boot) or
  flashes the previous rootfs. Mitigation: the RAM test runs calibration, PTZ, IR on/off and 15
  minutes of use with our modules first; our code has no dynamic memory, no spinlocks and no
  inline structure access beyond the probed layouts.
- Risk: the guard itself. It writes one empty file to the settings partition (JFFS2) per normal
  boot and removes it 10 minutes later, two tiny writes per boot. Wrong decisions are harmless:
  a false alarm (any boot under 10 minutes, a clean reboot included) loads the stock modules
  for one boot; a failed `: > kmod-trying` (read-only partition) just leaves the guard off.
- Risk: timing. The step and IR timing use the same `usleep_range()`/`msleep()` calls with the same
  values as stock; in qemu (HZ=500 like the camera) GPIO 24 stayed high 207-211 ms, the LED came
  on 415-423 ms after the request, a step at the default period took as long as one at
  ",1200" (within 18 us), "100" as long as 500 us (within 16 us), every read and write slept
  >= 12.5 ms, for stock and ours alike.
- Rollback: a RAM test writes nothing (power-cycle; item 13 writes one file and removes it).
  After flashing: `touch /mnt/persist/cctv/kmod-stock` and reboot (stock modules from the
  untouched data partition), or flash the previous rootfs from U-Boot. The modules can also be
  swapped live on the console when nothing holds them open, but the vendor app keeps
  /dev/stepper* and /dev/gpio open, so rebooting is the simple way.

## 7. Sizes and hashes

| File | Bytes | `xz -9 -c` (xz 5.4.5) | sha256 |
|---|---|---|---|
| `out/motor.ko` | 11,516 | 4,440 | `c27a971039e992a2760a681d61e995dccaa944ed49eb14c6de2199be1e57b00a` |
| `out/gpio_driver.ko` | 6,824 | 2,464 | `394ef2ef0effb81eb334ba4a45a5537eddf1ef6b3d116f56732601ba6dcb00f7` |

Debug info stripped (`--strip-debug`), symbols kept (oops traces stay readable). (`xz -9 -T0`,
xz's multi-threaded container, gives 8 bytes more: 4,448 / 2,472.) The real cost was measured
with build.sh itself, on 2026-11-28 23:04 against the tree of that moment (build.sh sha256
e8883506..., the overlay with the other components' step-1 changes as they stood): a copy of
build.sh with `HERE` pointed at a scratch tree (component dirs linked, overlay copied), `OUT` and
`WORK` in the scratch dir. Without kmod's diffs `rootfs.sq` is **1,654,784 B**; with
`build.sh.diff` and `S97media.diff` it is **1,662,976 B (+8,192 B: the two modules and the
larger S97media; squashfs rounds to 4 KiB)**, 434,176 B under the 2,097,152 B limit. (The first
version of this document measured +8,192 B against the older `sdimage/out/rootfs.sq` of
1,650,688 B; the review measured +4,096 B for the first S97media block, which had no crash
guard.) The stock modules (17,364 B) stay in the data partition. S97media itself grows from
2,235 B / 42 lines to 4,338 B / 77 lines (35 lines added, 11 of them comments).

## 8. Licences

| Item | Licence | Source obligation |
|---|---|---|
| `src/motor.c`, `src/gpio_driver.c` -> `motor.ko`, `gpio_driver.ko` (shipped) | GPL-2.0-only (`MODULE_LICENSE("GPL v2")`) | source, Kbuild, config fragment and build script are in this directory; the binaries also contain code from Linux 5.10.130 headers (GPL-2.0-only): its source is the pinned kernel.org tarball (sha256 in `build_kmod.sh`) - include or offer it with any binary given to others |
| the S97media block (`tests/s97media_modules.sh`), `integration/*` | GPL-2.0-only | in this directory |
| `tools/*`, `tests/*` (not shipped) | GPL-2.0-only | in this directory |
| Linux 5.10.130 (build and test kernel, not shipped) | GPL-2.0-only | kernel.org |
| qemu-system-arm 8.2.2 and its Ubuntu libraries (test only; Ubuntu archive or the Launchpad librarian, same pinned files) | GPL-2.0 and others (Ubuntu packages) | Ubuntu archive / Launchpad |
| glibc static in the test program `kmodtest` (test only) | LGPL-2.1-or-later | not distributed |
| `keys/gregkh.asc`, `keys/autosigner.asc` | public keys | n/a |

## 9. Offline verification (what was run, what it shows)

All runs in WSL (work dir `~/s12-kmod`) on 2026-11-28, on a host shared with other builds (load
average 6-9 on 6 cores).

- `build_kmod.sh` (run again after the review changes, 105 s with the tarball cached, exit 0):
  tarball SHA-256 pinned, good GPG signature by 647F2865 4894E3BD 457199BE 38DBBDC8 6092693E (Greg
  Kroah-Hartman), and kernel.org's current `sha256sums.asc` (signed by the checksum autosigner
  B8868C80 BA62A1FF FAF5FDA9 632D3A06 589DA6B1) lists the same hash (a wrong pinned hash is
  refused - tested); the toolchain pin holds; all fragment lines hold; 26/26 layouts equal the
  stock modules'; `check_modules.py` PASS (vermagic, struct module 0x1C0 / 0xD0 / 0x194, 39 + 24
  imports all exported by the stock kernel, relocation types). The stock zImage unpacks to the
  Image with sha256 5f01646f... (pinned). The modules came out byte-identical to the first
  delivery's (section 7), so `RAM-TEST-PENDING` was left as it was. Refusals, tested: a relative
  `KMOD_WORK` or `KMOD_OUT` (build_kmod.sh, run_tests.sh, check_negative.sh), and another
  toolchain (a copy of build_kmod.sh that pins another gcc-13 version stops before it creates
  its work dir).
- `tests/check_negative.sh`: the checker passes the real modules and fails a copy with one
  export removed from the list, a copy with vermagic "ARMv6", and a copy with cleanup_module
  relocated at 0x198.
- `tests/run_tests.sh` (Linux 5.10.130 with this config under qemu 8.2.2 `-M virt -cpu
  cortex-a7`, gpio-mockup with GPIO 0..63; `/init` is `tests/kmodtest.c`), full mode, final run
  1,226 s, exit 0, "ALL TESTS PASSED". For that run qemu came from the Launchpad librarian
  (`KMOD_QEMU_FROM=launchpad`, an empty qemu dir): all 12 pinned packages downloaded, SHA-256
  OK, the same 12 files as `apt-get download` gave and an identical extracted tree (file and
  symlink lists with contents compared).
  - **ours**: 210 checks PASS. Device nodes/class/region/params, load-time GPIO levels, exact
    read text, chunked reads/lseek/O_RDWR use like the app, every command and error code (empty,
    63/64 bytes, unknown codes, missing/garbage arguments, EFAULT), phase sequences
    forward/backward on both motors (coil levels sampled on the mock lines), stop, busy and
    override behaviour, limits and clamping (relative/absolute, odd totals, out-of-bounds,
    negative), '4' during a move, the single thread (motor 0 before motor 1, both orders), IR
    on/off GPIO sequences, IR during a move, a replaced IR request, minor 2 (ENXIO),
    `pos_limits` (2, 1, none, too many), unload during a move; for /dev/gpio: EFAULT/EINVAL
    order, ioctl 2 = FIGETBSZ, outputs/inputs, duplicates and other groups, edge IRQs on all
    three trigger choices with the signal value and si_code checked by `sigtimedwait`,
    last-event, pid 0 / negative / nonexistent ("No such pid"), the 20-slot limit, unload and
    reload. Added after the review (two-sided, against references measured in the same boot):
    - `M2.default_period0`, `M14.default_period1`: the default period of each stepper (never set
      since the load) against the other stepper at ",1200", 6 interleaved 300-step moves each:
      3-18 us apart in the last two full runs, stock and ours (limit 3 % + 25 us, ~70 us; a
      default of 1300 us would be ~100 us per step slower).
    - `M4.read_sleep`, `M4.write_sleep`: every read and write takes >= 10 ms, the fastest of 5
      under 19 ms (fastest read 12.5-13.7 ms, write 13.7-13.9 ms).
    - `M6.resolution`, `M6.min`, `M6.1200_per_step`: 8 interleaved rounds of 300-step moves at
      500, "100", 600 and 1200 us, each in both directions: 500 -> 600 us +85 to +117 us per
      step, "100" vs 500 us 4-16 us apart (limit: half the 500 -> 600 difference), 500 -> 1200
      us +710 to +736 us.
    - `M7.stop_nostep`: "3" 60 ms after the 2nd step of a 200 ms/step move: the position at once
      is the final one, the coils go from that step's pattern straight to off.
    - `M11.wake_order`: IR request, pan move, tilt move written while a real-time child keeps the
      CPU busy (all three done 155-158 ms before it stopped): IR on, then tilt, then pan.
    - `M12.ir_on`, `M12.ir_off*`: GPIO 24 / 23 high 195-260 ms (measured 207-211), the LED on
      395-500 ms after "6 1" (415-423), 23 up 45-110 ms after "6 0" (53-55).
  - **stock** (the camera's own modules in the same kernel): 208 checks PASS (the same checks
    minus two that only apply to ours), and the transcript of observations, check verdicts and
    70 kernel log lines (289 lines) is **identical** to ours; the 3 allowed differences of
    section 2 are reported (coils after unload mid-move: stock e.g. `1100`, ours `0000`; sysfs
    export after unload: stock gone, ours kept; version file).
  - **fallback** (41 checks PASS): ours built to fail at three points of its init (class,
    second device, thread): insmod fails with ENOMEM, nothing is left (no region, class, node,
    module), the stock module then loads and moves. `tests/s97media_modules.sh` (the S97media
    block of section 4) run by the camera's BusyBox 1.38: ours; stock with `kmod-stock`; stock
    motor + our gpio_driver when our motor fails; stock when `/lib/modules/cctv` is missing; ours
    again - all with the RAM-test kernel command line, so no `kmod-trying` and no timer. After
    `mdev -s` with an empty `/etc/mdev.conf` the three nodes are 0660 root:root, with ours and
    with stock. The crash guard, with a normal boot's command line (`console=null`, as the stock
    U-Boot environment sets it) bind-mounted over `/proc/cmdline`: a boot arms it (file +
    `sleep 600` timer); the timer's end removes the file; a crash (timer killed) leaves it, and
    the next boot loads the stock modules once (file removed, dmesg line) and the one after ours
    again; a reboot (SIGTERM to all) also leaves it, so the next boot uses stock once;
    `kmod-stock` bypasses it; a RAM-test boot neither arms it nor touches a file left from
    before.
  - **S97media block mutants** (`tests/s97media_modules.sh` with one defect each, booted with
    `kmodtest=s97`): all 4 caught - `no_timer` (the timer never removes kmod-trying: K1.uptime
    and 8 more), `sticky` (the boot after a crash keeps the file: K3.after_crash, K4.*, K5, K6),
    `no_fallback` (no stock modules after a crash: K3.after_crash, K3.kmsg, K5), and
    `guard_in_ram_test` (the guard also in console boots: S3, S5.no_guard, K7.console and more).
  - **module mutants**: 22 copies of ours with one defect each, every one caught (failed checks
    and/or a transcript differing from stock). The last ten are the review's; the first seven of
    those passed every check before:

    | Mutant | Defect | Failed checks |
    |---|---|---|
    | halfstep | two phases of the half-step table swapped | M3.phase_fwd, M3.phase_pan, M3.phase_pan_back |
    | busy0 | '0' busy-checked, as the audit described | M8.over0, M8.over0_pos |
    | busy1 | '1' without EBUSY | M8.busy1 |
    | irpulse | IR-cut pulse 10 ms | M12.ir_on |
    | irled | IR LED on GPIO 19 | M2.gpio_low, M11.wake_order, M12.ir_on/off/off_again/wait |
    | limits_order | limits printed [max, min] | 11 read-text checks |
    | min_period | minimum period 100 us | M6.min |
    | coils_on | coils left on after a move | M3.*, M7.stopped, M7.stop_nostep, M11.* |
    | sigvalue | signal value (pin << 16) \| group | G7.rise/fall/... (6) |
    | falling | "falling" requested as rising | G7.fall22, G7.rise22_none |
    | noshared | no IRQF_SHARED | none: transcript (flag value in the kernel log) |
    | limit20 | 21 slots | G8.count |
    | default_2500 | default period 2500 us | M2.default_period0, M14.default_period1 |
    | min_400 | minimum period 400 us | M6.min |
    | ir_on_300ms | IR-cut coil 24 on for 300 ms | M12.ir_on |
    | ir_after_motors | IR request served after the motors | M11.wake_order (worker order "tilt pan IR") |
    | pan_first | pan's move before tilt's | M11.wake_order |
    | no_rw_sleep | no 10 ms sleep in read and write | M4.read_sleep, M4.write_sleep (and M6.*) |
    | stop_one_more | '3' leaves one more step | M7.stop_nostep |
    | ir_off_no50 | no 50 ms between LED off and the 23 pulse | M12.ir_off, M12.ir_off_again |
    | both_motors_at_once | tilt's coils stay on during pan's move | M3.*, M7.*, M11.serial0, M11.wake_order |
    | gpio_out_high | an output set up driven high | G4.out_low |

  Timing verdicts: exact lower bounds (sleeps never end early) and upper bounds only where a
  reference from the same boot exists, or loose ones (qemu on a shared host only adds time). The
  host's speed drifts within seconds, so whole-move times scatter by +/- 15 % even as the
  fastest of three: per-step times come from the position read during the move (intervals a
  stall slowed are dropped) and are only compared between finely interleaved moves. The end of
  a move is taken from the driver's status, not from sampled coil lines (a sample of 4 lines is
  not atomic).
  The review's suggestion to check the order by writing both moves during an IR sequence cannot
  catch `ir_after_motors`: while the worker is busy, requests are served in the same cycle (IR,
  tilt, pan) wherever the loop starts; only the first request after an idle wake-up differs,
  hence the real-time child in `M11.wake_order`.
- `integration/make_diffs.sh`: all diffs made against the current files apply with `-F0` and
  parse; `S97media.diff` also after enable_sensor's B (the same file as B after ours with fuzz
  2), the two stock insmod lines stay once each and the assets tests' fixture edit on them still
  applies and parses; `build.sh.diff` also before and after each pending build.sh hunk of
  enable_sensor (B), libs, wpa and tools-c and after all four; the blocks of section 4 equal the
  files.
- `assets/init_refs.py` (the assets component's reference check, read only) on a copy of the
  init scripts with `S97media.diff`: the same 34 uses of /mnt/app and /mnt/data as without it,
  all present in the built `sdimage/out/{app,data}.sq`; it still requires
  `/mnt/data/modules/{gpio_driver,motor}.ko` (the fallback), and a data tree without the stock
  `motor.ko` is refused.
- build.sh with both diffs, on a scratch copy of the tree (section 7): installs
  `/lib/modules/cctv/{motor,gpio_driver}.ko` (sha256 as in section 7), the image's S97media holds
  the block once, the build ends with the RAM-TEST-PENDING NOTE; the same build stops with an
  ERROR for a module that does not match `out/SHA256SUMS` and for an overlay whose S97media lacks
  the block.
- Not verifiable offline: the camera's GPIO controller and IRQ behaviour, the real motors and
  IR-cut, the vendor app's use under load, mdev's hotplug call on the camera (the qemu test runs
  the same mdev rule through `mdev -s`), the guard on the camera's JFFS2 (the qemu test runs the
  block on the initramfs). The stock modules could be tested in qemu only because this test
  kernel shares their ABI; that is evidence of ABI equality, not of hardware behaviour.

## 10. Changes after the review (2026-11-28)

| Review point | Change |
|---|---|
| node mode under mdev | sections 2 and 5.2: `crw-rw----` (mdev's default rule, as with stock); tested with the camera's BusyBox `mdev -s` |
| tests too weak for timing/order | M2/M14 default period, M4 read/write sleep, M6 per-step comparisons, M7.stop_nostep, M11.wake_order, two-sided IR bounds; the review's 10 mutants are in `run_tests.sh` and all caught |
| crash loop after flashing | crash guard in the S97media block (section 4), its tests K0-K7 and 4 block mutants; risk text in section 6 |
| `kmod-stock` never RAM-tested | checklist item 13 |
| who calibrates | checklist item 3 |
| size baseline | section 7, measured against the current tree |
| inline-access sentence | section 3 |
| reproducibility | qemu from the Launchpad librarian when apt cannot get the pinned files; absolute `KMOD_WORK`/`KMOD_OUT`; `RAM-TEST-PENDING` + build.sh NOTE; pinned cross toolchain, `RAM-TEST-PENDING` rewritten when the module bytes change |
| found while fixing | the S97media diff keeps both stock insmod lines (the assets tests and enable_sensor anchor on them) and applies with and without enable_sensor's B; the build.sh hunk moved off the spot enable_sensor's B uses; `integration/make_diffs.sh` makes and checks every diff; no SIGTERM trap in the guard (inittab unmounts the settings partition before init signals processes) |

## v0.8 integration (2026-11-29)

Integrated into cctv-sd v0.8: `S97media.diff` applied with `-F0` after enable_sensor's B (section 4: it applies
before and after B). `build.sh.diff`'s two blocks were placed by hand: the module block right **after** the regdb
block (the diff put it right before it; it still follows the overlay checks it needs) and the NOTE right before
the SHA256SUMS line, ahead of `== done`, instead of after regdb's NOTE - both so that regdb's
`owned-files-applied.diff` (its rollback recipe) still reverse-applies. The module block is the diff's text
verbatim, the NOTE too except its first comment words ("the same while" became "reminder while": it no longer
follows regdb's NOTE). `integration/make_diffs.sh` makes its diffs against the files before integration and was
not re-run on the integrated tree. `STOCK_AUDIT-optional.diff` applied with `-F0`; onvif/ptz's STOCK_AUDIT hunk 2
(the same motor.ko line) was merged into it. `tests/run_tests.sh` (full, with the mutants,
`KMOD_WORK=~/s12-kmod`): ALL TESTS PASSED. `RAM-TEST-PENDING` stays. RAM test: `sdimage/V08_RAMTEST.md` (A1.7, A2,
A5, A8, F1).

After the v0.8 review (2026-11-29: documentation, the diff, the marker text and one comment in `make_diffs.sh`; the
modules, the S97media block and the image content are unchanged):
- `integration/build.sh.diff` is made again against the integrated `build.sh` (sha256 in its first line): the
  delivered one still applied with `-F0` to the v0.8 build.sh, so following section 4 literally would have added the
  module block and the NOTE a second time. Now a forward `patch` refuses it as previously applied, and `patch -R -p1`
  takes the two blocks out exactly (checked on a copy; regdb's and kmod's rollbacks each apply with `-F0` alone, one
  after the other only with fuzz, as the two blocks are neighbours). Section 4 shows the new file.
- The build NOTE, `RAM-TEST-PENDING` and the text `build_kmod.sh` writes into it point at `sdimage/V08_RAMTEST.md`;
  section 5 says it is the background for that checklist, and its items 3 and 8 say who calibrates in v0.8.
