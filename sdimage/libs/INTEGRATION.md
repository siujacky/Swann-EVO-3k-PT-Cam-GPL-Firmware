# sdimage/libs: the C runtime of the vendor programs

STOCK_AUDIT.md section 3, **step 2 #8** (a libstdc++ shim) and **#9** (uClibc-ng + libgcc_s rebuilt from
source as one set), and the **plan for #4** (move the runtime into the app partition, section 8).

| File (`lib/`) | Goes to | Replaces (stock) | What it is |
|---|---|---|---|
| `libuClibc-1.0.48.so` | rootfs `/lib` | the same name (599,960 B) | uClibc-ng 1.0.48, soname `libc.so.0`, from the signed release |
| `ld-uClibc-1.0.48.so` | rootfs `/lib` | the same name (29,504 B) | its dynamic loader, soname `ld-uClibc.so.1` (`/lib/ld-uClibc.so.0` links to it) |
| `libgcc_s.so.1` | rootfs `/lib` | the same name (124,340 B) | GCC 12.4.0's runtime and ARM unwinder |
| `libstdc++.so.6` | app `/mnt/app/lib` | `libstdc++.so.6.0.30` (1,806,744 B) + 2 links | a 6-symbol shim, our own code (`stdcxx-shim/`) |

Built and tested offline only (WSL, qemu-arm). **Nothing has run on the camera yet**: section 6 is the RAM test.

## 1. Results in short

- **Same ABI as stock, checked file by file** (`tests/abi_compare.py`): libc exports the same 1,765 symbols
  (type, binding and the sizes of all 83 data objects equal; NEEDED, soname, `BIND_NOW`/`STATIC_TLS` flags
  equal), ld.so the same 67, libgcc_s the same 1,159 with the same version nodes (`GLIBC_2.0`, `GCC_3.0` ..
  `GCC_7.0.0`, `GCC_3.5`) and every symbol in its stock node. Hard-float EABI5 flags equal. (The file
  sizes happen to equal stock too: an effect of the page alignment of the RW segment, not evidence of
  identity; the layout differs, section 4.)
- **Same machine code, every function** (`tests/code_compare.py`, run by the build gate and by the tests;
  not only the exported functions): the shipped files are cut into code regions at every local and global
  function of the unstripped build (`symbols/*.syms`) plus the code between them, and each region is
  searched in the stock file. A region counts as identical only if its instruction words are equal and
  every branch target and literal-pool word resolves to the same place (same offset in the stock copy of
  the target function, same PLT symbol, same RW-segment offset, or `.rodata` with equal contents).
  ld.so: **56 of 56** regions identical; libc: **1,933 of 1,946** (13 differ); libgcc_s: **1,181 of 1,295**
  (114 differ). The 127 differing regions are pinned by the SHA-256 of their bytes in
  `tests/code_allowlist.txt`, with the reason per group (section 4): GCC 12.4.0 instead of 12.2.0. All but
  one (the version banner) are executed by the run-time tests (shown by a qemu execution trace), with the
  same results as the stock set. The other direction holds too: the only stock code that no identical new
  region accounts for is the counterparts of the differing ones (libc: 15,764 bytes in 13 pieces against
  the 15,824 bytes of the 13 differing regions = +40 for the 10 inserted stores, +20 for two longer regex
  functions; libgcc_s: 16,128 against 15,248 bytes, its `.text` being 884 bytes smaller; ld.so: none), so
  no stock function is missing. In addition: the unwind entry covering each instruction of every identical
  region equals stock's; the RW segment (data, GOT, dynamic section, relocations) matches word by word with
  relocated words resolved; 149,117 of libc's 149,186 `.rodata` bytes (all of ld.so's and libgcc_s's) are
  verified equal. (Before this, only the exported functions had been compared; the first review found
  5 libc and 8 libgcc_s internal functions that differed unreported: they are now in the allow-list.)
- **FILE layout**: the vendor app inlines uClibc's `getc()` macro at two places (0x309e8 `getchar`,
  0x18c3bc a `getc` loop). They read `__user_locking` at offset 56, `__bufpos` at 16, `__bufgetc_u` at 24:
  the offsets of the new headers; the libc code behind them (`__fgetc_unlocked`, `fgetc`, all of stdio) is
  identical to stock code. The app has no inlined `putc` (it imports no `__fputc_unlocked`).
- **The shim** (4,876 B) exports exactly the app's six libstdc++ imports with exactly its three version
  nodes (`GLIBCXX_3.4`, `CXXABI_1.3.8`, `CXXABI_ARM_1.3.3`) and needs only `libc.so.0`.
- **At run time** (qemu-arm, `LD_BIND_NOW=1`, the stock rootfs/app/data images, isolated namespaces): with the
  new set the vendor app binds its 320 imports (316 bound, 4 weak references nothing defines) to the same
  libraries as with the stock set (checked inside the running app), writes the same log and makes the same main-thread system calls (about 150) up to the point where
  it stops without camera hardware (the stepper-motor device is missing; a NULL access its own signal handler
  keeps returning to) - for every combination of stock/new runtime and stock libstdc++/shim. `enable_sensor`,
  the stock `wpa_supplicant`, `iwconfig`, `fw_printenv` and the vendor BusyBox give identical output, errors
  and exit codes; a C test program over the libc ABI (stdio incl. the inlined macro path, the 7 differing
  system-call wrappers on both their single-threaded and their cancellable path, malloc - fastbins and
  their consolidation, the largest bin, the mmap threshold, realloc, a 20,000-operation stress run -,
  printf/scanf, math, ctype, locales, wide characters, iconv, time zones, threads, cancellation and
  `pthread_exit` through VFP frames, setjmp, signals, dl*, sockets, 29 regex patterns with back-references,
  glob, crypt) gives identical output with both sets; so do `libgcc_test` (902 division and fixed-point
  functions, 4,000 operands each) and `unwind_test` (forced unwinding through `-fexceptions` frames).
- **Tests**: `tests/run_tests.sh`: **124 checks passed, 0 failed** (118 without `--images`; 2026-11-29, on
  the build of section 9 and on images built with the diffs of section 5). 35 of them are negative controls:
  broken variants that must be (and are) detected, among them the review's mutants M1b (malloc) and M3
  (unwinder), caught both statically and at run time, and the checklist's former table form (section 3).
  Last log: `tests/last-run.log`.

## 2. How it is built (`build_libs.sh`)

`wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/libs/build_libs.sh` (no root; about 25 minutes and
6.2 GB in `$LIBS_WORK`, default `~/cctv-libs`; a toolchain built from the same inputs is reused, so a later
run takes a minute). Output: `lib/*`, `lib/SHA256SUMS`, `build-info.txt`. `build_libs.sh sources DIR`
collects the corresponding source (section 10).

- **Toolchain**: Buildroot 2024.05.3 internal toolchain: GCC 12.4.0 (the stock files come from 12.2.0;
  Buildroot 2024.05 offers only 12.4.0 in the 12 series), binutils 2.41, Linux 5.10.223 headers (the camera
  runs 5.10.130), uClibc-ng 1.0.48 with NPTL, TLS, thread_db, wide characters, locales and SSP. Cortex-A7,
  NEON-VFPv4, hard-float EABI, ARM (not Thumb) code like the stock files, 32-bit `time_t`. Options:
  `buildroot.fragment`.
- **uClibc configuration**: `uclibc-ng-1.0.48.config`. Derived from the stock export list (each option has
  its evidence next to it), then corrected until the code matched. The build stops if Buildroot's fixups
  change any option (the built `.config` must equal the file).
- **Downloads**, each in its own directory under `$LIBS_WORK/dl`, checked before use: Buildroot: pinned
  SHA-256 + its GPG-signed `.sign` file (key `AB07 D806 D2CE 741F B886 EE50 B025 BA8B 59C3 6319`, Peter
  Korsgaard; identical from buildroot.org and keyserver.ubuntu.com). Every other source: Buildroot's own hash
  files (inside the verified tarball; `BR2_DOWNLOAD_FORCE_CHECK_HASHES=y`, no mirror), then `sources.sha256`
  (the exact set of 10 files), then the upstream signatures: uClibc-ng (Waldemar Brodkorb, `0A92 FDE3 01DB
  A4A7 9B7A 0AD3 1C0D FF28 D2C1 7D67`, keyserver; no second source published), GCC (Jakub Jelinek `D3A9 3CAD
  751C 2AF4 F8C7 AD51 6C35 B993 09B5 FA62`), binutils (Nick Clifton `3A24 BC1E 8FB4 09FA 9F14 3718 13FC EF89
  DD9E 3C4F`; both also in the GNU keyring), Linux (Greg Kroah-Hartman `647F 2865 4894 E3BD 4571 99BE 38DB
  BDC8 6092 693E`, also kernel.org pgpkeys.git), glibc 2.27 (Carlos O'Donell `7273 542B 3996 2DF7 B299 9314
  1679 2B4E A253 40F8`, GNU keyring + keyserver). Keys: `keys/`. An expired key still verifies a release it
  signed (`EXPKEYSIG` is accepted, the fingerprint must match).
- **Three edits of the unpacked Buildroot tree** (each checked; each was needed to reproduce the stock code):
  1. `package/uclibc/uclibc.mk`: `UCLIBC_BUILD_SSP` stays off (Buildroot turns it on with `UCLIBC_HAS_SSP`).
     The stock libc exports `__stack_chk_fail` but contains no stack-protector code (no relocation against
     `__stack_chk_guard`).
  2. `package/uclibc/uclibc.mk`: `MULTILIB_DIR=lib` on uClibc's make command line: uClibc's Rules.mak turns
     the configured `lib` into `lib/`, which compiles an extra `/lib/:/usr/lib/` search pass into ld.so
     (`LDSO_MULTILIB_DIR`); the stock ld.so has none.
  3. `package/gcc/gcc.mk`: `-mno-unaligned-access` for GCC's target libraries (libgcc_s). The stock libgcc_s
     has no `Tag_CPU_unaligned_access` attribute and its `__aeabi_uread4` is four byte loads; the stock libc
     does allow unaligned access, so uClibc keeps the default. (`BR2_TARGET_OPTIMIZATION` would do the
     opposite: in this Buildroot it reaches uClibc through the toolchain wrapper, not libgcc.)
- **Configuration corrections found by the code comparison** (the first build exported 1,763 of 1,765
  symbols and 1,664 of the exported functions): `UCLIBC_HAS_PROFILING=y` (exports the no-op
  `__cyg_profile_func_enter/exit`), no `LDSO_GNU_HASH_SUPPORT` (the stock ld.so reads only SysV hash tables;
  it changes `struct elf_resolve` offsets that libc's `dl_iterate_phdr` uses), no SHA-256/SHA-512 `crypt()`
  (the stock `crypt` only dispatches `$1$` and DES), plus the three edits above.
- **Locale tables**: uClibc generates its built-in locale tables at build time with host programs that read
  the *build host's* glibc locales. The stock tables are exactly what **glibc 2.27's `en_US.UTF-8`
  (Unicode 10.0.0)** gives: the stock code uses 1536+6528 = 8064 bytes of wctype index tables and 384+1152 =
  1536 bytes of case-map index tables; glibc 2.31, 2.35 and 2.39 give 8608, 8896 and 9056 bytes of wctype
  index tables and 1600 of case-map index tables. The stock
  ISO-8859-1 `en_US` holds C-locale data (so the vendor's host had no ISO-8859-1 `en_US`). `build_libs.sh`
  therefore compiles only `en_US.UTF-8`, from the pinned glibc 2.27 release's `localedata/`, with the host's
  `localedef` into a private `LOCPATH`. (Without it, on Ubuntu with only `C.UTF-8`, the generators fall back
  to C data without a message.) Result: every locale function's code and every table equals stock (section 3).
  `build-info.txt` records a hash of the generated tables; a later build that generates others stops
  (override `LIBS_ALLOW_LOCALE_DRIFT=1`).
- **Stripping** like the stock files: `strip --remove-section=.comment --remove-section=.note`.
- **The shim**: C, `-nostdlib -fno-stack-protector`, no unwind tables, `--hash-style=both` (the ld.so reads
  only SysV hash tables), version script `stdcxx-shim/stdcxx_shim.map`, `-lc`.
- **Symbol files**: the shipped files are stripped like the stock ones, so the build writes what the code
  comparison needs from the unstripped files to `symbols/<lib>.syms` (function, object and ARM mapping
  symbols, the section layout, the SHA-256 of the stripped file they belong to). Not shipped.
- **Gates at the end of every build**: exports / sizes / versions / soname / NEEDED / flags vs. the stock
  files, the shim check, the code comparison of every region against `tests/code_allowlist.txt` (the build
  stops on any other difference, or on a change inside an allow-listed region; `LIBS_ALLOW_CODE_DRIFT=1`
  continues, for a deliberate toolchain change: review, then regenerate the list with `code_compare.py
  allowlist`), recorded in `build-info.txt`; the locale-table hash.
- **Reproducibility**: two builds from scratch in different work directories (2026-11-28) gave bit-identical
  files (the SHA-256 of section 9); the stripped files contain no build paths or time stamps.

## 3. Verification (offline) and what it found

`wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/libs/tests/run_tests.sh [--keep] [--images ROOTFS APP DATA]`
(no root; the last run took 3 minutes; it needs the toolchain of `build_libs.sh` for the test programs). Programs run
under qemu-arm-static, chrooted into copies of the stock rootfs with the stock app partition at `/mnt/app`
and the stock data partition at `/mnt/data`, in private user/mount/net/pid/IPC namespaces (`unshare -rmnpfui`: only
a private loopback, nothing can reach the LAN). Test-only details: WSL has no binfmt handler for ARM, so the
vendor BusyBox becomes a `#!qemu-arm-static` script and `exec()`/`popen()` work as on the camera; a synthetic
U-Boot environment file stands in for `/dev/mtd1` (no camera data).

| Section | What it shows | Negative control (must fail, does) |
|---|---|---|
| A static ABI | exports, data-object sizes, versions, soname/NEEDED/flags; `symbols/*.syms` belong to the files of `lib/` (SHA-256); `code_compare.py`: every code region identical to stock code or allow-listed with its exact bytes, the `wrapper-store` group checked instruction by instruction (stock code plus re-stores of loaded stack arguments only), unwind entries per instruction, RW segment, `.rodata` | a libc copy with one export renamed (`__fgetc_unlocked`); 16 mutants made by `tests/mutate.py` - for libc, libgcc_s and ld.so one changed immediate in a local function, a literal-pool constant, a `bl` target, an `.ARM.exidx` entry, a `.data` word, a `.rodata` byte, an immediate inside an allow-listed region (`__malloc_consolidate`, `unwind_phase2_forced`); the review's M1b and M3 |
| B FILE layout | the offsets the app's two inlined `getc()` sites use = the new headers' offsets (+ the stdio code is identical, A) | the test program built against a FILE with one extra field: offset check and run-time output both differ |
| C import resolution | a model of uClibc's ld.so (search order, first definition wins) binds every import of the app, `enable_sensor`, `wpa_supplicant`, `iwconfig`, `fw_printenv`, BusyBox to the same library with the new set; with the shim, to the same library except libgcc_s's 3 weak references to libstdc++'s EH helpers (see section 4); the app's 1,028 unwind entries use only pr0/pr1 without descriptors | the stock libstdc++ (1,189 entries need its own C++ personality routine); a shim without `__aeabi_atexit` / without version nodes; a libc missing `__fgetc_unlocked` |
| D run time, stock set vs new set | `libc_abi_test` (166 output lines: the `getchar`/`getc`/`putc` inline paths with user locking; `select`, `pselect`, `sendto`/`recvfrom` (UDP and AF_UNIX), `lseek64` past 4 GiB, `mq_timedsend`/`mq_timedreceive` before the first thread and again after; malloc: 1,000 fastbin chunks consolidated by a 200 KiB free, a 17 MiB free chunk in the largest bin (mmap off), the mmap threshold, realloc 16 B -> 2 MiB -> 16 B, 20,000 random malloc/calloc/memalign/realloc/free with every written byte checked, `mallinfo()` numbers; locale data; 29 regex patterns; cancellation through 7 and `pthread_exit` through 6 VFP-saving frames: all handlers run, innermost first); `libgcc_test`: 902 libgcc_s functions (64-bit division, fixed-point conversions and the 196 fixed-point operations that reach the differing local helpers) with 4,000 operands each plus edge values: identical results; `unwind_test` (`-fexceptions`): `pthread_exit` and `pthread_cancel` through 6 frames with `pthread_cleanup_push` and `__attribute__((cleanup))` handlers (GCC's C personality routine), `_Unwind_Backtrace`; wide-character tables of `C` and `en_US.UTF-8` (classes, case maps, widths, U+0000..U+2FFFF): identical; vendor BusyBox (27 commands), `wpa_supplicant`/`iwconfig`/`fw_printenv` (10 runs), `enable_sensor`: identical output, errors, status, system calls; the vendor app: same bindings of all its imports at run time (an `LD_PRELOAD` probe inside the app's own process), same log, same main-thread system calls up to the stop. **Coverage**: the three test programs run once more under `qemu -d exec`, the log limited to the allow-listed regions: 126 of the 127 run (all but the banner function) | (B) shifted FILE; (C) renamed export: the app stops at load time, `symbol '__fgetc_unlocked': can't resolve symbol`; M1b libc: `libc_abi_test` dies in its malloc section (SIGSEGV); M3 libgcc_s: `libc_abi_test` and `unwind_test` change |
| E the shim at run time | `shim_test` (GCC 12, `<iostream>`, static objects, `new[]`/`delete[]`; its libstdc++ imports = the app's six) gives the same output and status as with the stock libstdc++; `new int[n]` with n too large or negative and `operator new[](SIZE_MAX)` end with SIGABRT in both; the app makes the same main-thread system calls (memory mappings and futex calls excluded: the real `std::ios_base::Init` does 2 futex wakes and its own allocations) | a shim without `_Znaj`: `shim_test` and the app do not start (`symbol '_Znaj': can't resolve symbol`); a shim with swapped `__aeabi_atexit` arguments changes `shim_test` |
| G step 2 #4 layout | the proposal of section 8 at run time: new rootfs (links only) + new app partition, and old rootfs + new app partition, run the app; new rootfs + old app partition cannot start it | (it is itself the "wrong order" case) |
| F (`--images`) | the integrator's rootfs.sq/app.sq/data.sq built with the diffs of section 5: the right files are inside; the app starts from them with the S99camera environment and makes the same system calls as the same images with the stock runtime put back | |
| H the checklist | the commands of section 6 as written in this file (read as plain text, as the main session reads it): section 6 has no tables and no backslash-escaped pipe characters; every `sh` block of section 6 passes `sh -n` of the image's BusyBox; the marked check blocks (app log, kernel log, mappings, network log), run by that BusyBox under qemu on sample files, print their "bad" lines and `rc=0` when such lines are there, and only `rc=1` on a clean file | the app-log check in its old form (inside a table, alternatives as backslash-escaped pipes): it misses the bad lines |

What the code comparison does not see: a changed constant inside a literal pool that happens to be
explained as "the same address" (it would have to land exactly on the same RW offset or on equal `.rodata`
contents); `.rodata` bytes that neither the code, nor the RW pointers, nor an object symbol reach (69 of
libc's 149,186: alignment fill and table neighbours). Differences inside the 127 allow-listed regions are
pinned (their bytes), not explained instruction by instruction, except for the `wrapper-store` group; the
run-time tests and the coverage run are the evidence for those.

Notes on what the tests found along the way:
- uClibc's ld.so **does not check symbol versions** (it has no verneed/verdef code outside its vDSO
  parser): a shim without version nodes still runs (section E). The audit's "a version-tag mismatch stops the
  app at load time" does not hold for this loader; the versions are kept exact anyway (fidelity, and
  `abi_compare.py` checks them).
- uClibc-ng's ARM libc **exports its own `__aeabi_atexit`** (same code as libstdc++'s). A shim without it would
  still run; the shim keeps it so that the app's import binds to `libstdc++.so.6` as before.
- uClibc's loader message is `<program>: symbol '<name>': can't resolve symbol` (with `LD_BIND_NOW=1` at load
  time; without it, at the first call).
- The app imports `dlopen`/`dlsym`/`dlclose` and names about 30 optional audio plugins
  (`libxmedia_audio_*.so`). None of them exists in the stock rootfs, app or data partition (the only other
  shared library there, the data partition's `libagora-rtc-sdk.so`, is not named by the app and is removed by
  `build_parts.sh`), so those `dlopen()` calls fail with the stock set as well, and no further library has to
  bind against the new libc. Not checked: whether the app `dlopen()`s anything later than the point where it
  stops under qemu (only the names in its binary were checked).

## 4. Known differences from the stock files

1. **Code: GCC 12.4.0 instead of 12.2.0** (the only version Buildroot 2024.05 has in the 12 series). The
   complete list is `tests/code_allowlist.txt` (127 regions, each with the SHA-256 of its bytes and a
   group); everything else is identical to stock code (section 1). Same uClibc-ng 1.0.48 source; whether
   the libgcc sources of the differing functions changed between GCC 12.2.0 and 12.4.0 was **not** checked
   (no 12.2.0 source here); the differences look like code generation (register allocation, block order,
   compare operands), and each group is run by the tests with the stock and the new set:
   - libc `wrapper-store` (7): `select`, `lseek64`, `mq_timedsend`, `mq_timedreceive` store one stack
     argument, `pselect`, `recvfrom`, `sendto` two (5th and 6th), back to the slot they were loaded from at
     entry, unchanged, before the tail call of the single-threaded path: redundant stores of the same value.
     `code_compare.py` checks exactly this for each of the 7 (stock code plus such stores, nothing else).
     The app imports `select`, `sendto`, `recvfrom`; the stock `wpa_supplicant` (single-threaded: this path)
     uses them as well. Run: single-threaded and with threads (`wrap1_*`, `wrapN_*` in `libc_abi_test`).
   - libc `regex` (4): `peek_token`, `re_compile_internal`, `update_cur_sifted_state`, `re_search_internal`:
     compare operands swapped with the mirrored condition, register allocation, scheduling. Reached only
     through `regcomp`/`regexec`/`re_*`, which none of the camera's uClibc programs imports (swann_2505ac,
     enable_sensor, wpa_supplicant, iwconfig, fw_printenv, bindlocal.so: checked). Run: 29 patterns.
   - libc `malloc` (1): `__malloc_consolidate` (with `malloc_init_state` inlined): one `cmp r3, r2` became
     `cmp r2, r3` before a `bne` (same result). Run: the malloc section of `libc_abi_test`.
   - libc `banner` (1): `__libc_print_version`; its string says "Compiled by GNU CC version 12.4.0" (stock:
     12.2.0), the code is otherwise identical; no program calls it (static check only).
   - libgcc_s `divdi` (6: `__divdi3`, `__moddi3`, `__udivdi3`, `__umoddi3`, `__divmoddi4`, `__udivmoddi4`),
     `fixed-point` (99 exported `__gnu_satfract*`/`__gnu_ssneg*`) and `fixed-helper` (4 local:
     `__gnu_mulhelperuda`, `__gnu_divhelperdq`, `__gnu_saturate2dq`/`da`): other instruction sequences;
     identical results for 4,000 operands plus edge values (`libgcc_test`; the local helpers through the
     196 `__gnu_[ss|us]{add,sub,mul,div,ashl,...}` operations that call them). The vendor app links its own
     division helpers statically and imports only `__aeabi_unwind_cpp_pr0/pr1` from libgcc_s.
   - libgcc_s `unwinder` (5): `_Unwind_VRS_Pop`, `unwind_phase2_forced`, `__gnu_unwind_pr_common`,
     `__gnu_unwind_execute`, `base_of_encoded_value`: register allocation and block order. This is the
     forced unwinding that uClibc's `pthread_cancel`/`pthread_exit` use (the app has 4 `pthread_cancel` and
     2 `pthread_exit` call sites). Run: cancellation through 7 and `pthread_exit` through 6 VFP-saving
     frames (`libc_abi_test`), the same through `-fexceptions` frames with LSDA cleanups and
     `_Unwind_Backtrace` (`unwind_test`). The review's mutant M3 (`unwind_phase2_forced` failing) changes
     both outputs.
2. **Layout** (not code): binutils 2.41 links ARM shared libraries with a 4 KiB maximum page size
   (`ELF_MAXPAGESIZE 0x1000` in its `elf32-arm.c`), the vendor's linker used 64 KiB, and the object order
   differs. In detail: every `LOAD` segment has `p_align` 0x1000 instead of 0x10000; the RW segment starts
   0xF000 lower in memory (same file offset, same internal layout of `.tdata`, `.data.rel.ro`, `.dynamic`,
   `.got`, `.data`), so every data/GOT address and most function addresses moved; `.text` and `.rodata` are
   in another order (libc `.text` +56 bytes, `.rodata` -12; libgcc_s `.text` -884; ld.so `.text` +8, fill);
   39 of libc's `.bss` objects that the code references sit at other offsets of a `.bss` of the same size
   (a consistent one-to-one map, checked); `e_entry` is 0 instead of the start of `.text` for libc and
   libgcc_s (ld.so's entry point is unchanged, 0x11e8); `.ARM.exidx` has 147 entries instead of 153 in libc
   (the linker merged adjacent identical entries: the entry that covers each instruction is unchanged,
   checked) and libc's 7 `.ARM.extab` entries are in another order; the three files have exactly the stock
   sizes only because the RW segment is page-aligned at the same file offset. Why this is harmless: ARM Linux
   has 4 KiB pages (`PAGE_SHIFT 12`); Linux 5.10 (5.10.223 source; the camera runs 5.10.130 of the same
   series, not checked) reads `p_align` only for a position-independent main program (`maximum_alignment()`
   in `load_elf_binary`), never in `load_elf_interp`, which maps ld.so page by page; uClibc's ld.so maps the
   libraries with `_dl_pagesize`; no loader uses a shared library's `e_entry`. All run-time tests run with
   this layout. The code comparison resolves every address it masks (section 1), so the identity claims do
   not rest on ignoring them.
3. **The shim instead of libstdc++** (the app can only reach these six functions):
   - `std::ios_base::Init` does nothing: libstdc++ would set up `std::cout` & co. (with a locale, two futex
     wakes) and flush them at exit; the app imports no stream object. libstdc++'s own start-up work is gone too
     (its emergency exception-allocation pool and locale objects: a few allocations through the app's malloc).
   - Allocation failure in `new[]` and an overflowing/negative array length: libstdc++ throws
     (`std::bad_alloc` / `std::bad_array_new_length`); the app cannot catch C++ exceptions (no personality
     routine, no `__cxa_begin_catch`; its unwind tables have no handlers), so both end in `std::terminate` ->
     SIGABRT. The shim writes `libstdc++ shim: ... aborting` to stderr (the app log) and calls `abort()`:
     the same end (tested), a different message.
   - libgcc_s's weak references to libstdc++'s `__cxa_begin_cleanup`, `__cxa_type_match` and
     `__cxa_call_unexpected` stay unresolved (0). libgcc calls them only for cleanup/catch/exception-spec
     descriptors in pr1/pr2 unwind entries while a C++ exception propagates; the app's entries have no
     descriptors (`tests/exidx_check.py`) and nothing in the process throws any more.
   - A future vendor app that imports more of libstdc++ would not start (the loader names the symbol): put
     the stock `libstdc++.so.6.0.30` back (rollback, section 7).
4. **No difference** in the locale data: `C`, `POSIX`, `en_US` (ISO-8859-1, C data as in stock) and
   `en_US.UTF-8` give the same `nl_langinfo`, `localeconv`, `strftime`, ctype and wide-character results
   (U+0000..U+2FFFF), and every locale function's code is identical.

## 5. Changes for the integrator (files I do not own)

The two parts are technically independent: under qemu the new rootfs runs the stock libstdc++ (root "new"),
the new app partition runs under the stock uClibc (root "shim"), and both together (root "both"). On the
camera, however, only one flash order passes exclusively through states that were RAM-tested: **rootfs
first, then the app partition** (section 6.4). Boot 1 of section 6 is exactly the state after the rootfs
flash (new rootfs, v0.7 app partition), Boot 2 the final state. The other order would pass through "v0.7
rootfs + new app partition", which only qemu has run: if it is wanted, RAM-test it first (Boot 2b, 6.3).

The diffs are also in `integration/` as patch files (`patch -p1 -d /mnt/c/cctv-1 < .../integration/step2-8-9.diff`);
they are against the files as they were on 2026-11-29 (`build.sh`, `build_parts.sh` unchanged since
2026-11-28 20:44; checked with `patch --dry-run`). **Other components' diffs** (checked on copies, with
theirs applied first): ours still applies after kmod's `integration/build.sh.diff` and enable_sensor's
`integration/B-build.sh.diff`. enable_sensor's
`C-build_parts.sh.diff` (enable_sensor out of the app partition) changes the same lines as our
`build_parts.sh` hunk: if it is applied first, use
`integration/step2-8-9.after-enable_sensor-C.build_parts.diff` for build_parts.sh instead (same change,
rebased; it applies on top of theirs, `bash -n` passes).

### 5.1 `sdimage/build.sh` (step 2 #9: the rebuilt runtime in `/lib`) and 5.2 `sdimage/build_parts.sh` (step 2 #8: the shim)

```diff
--- a/sdimage/build.sh
+++ b/sdimage/build.sh
@@ -121,6 +121,19 @@
     fi
 done
 
+echo "== C runtime of the vendor programs (byte-exact copy; rebuilt from source by libs/build_libs.sh)"
+# uClibc-ng 1.0.48 (libc + ld.so) and GCC 12.4.0's libgcc_s, built as one set (STOCK_AUDIT.md step 2
+# #9, libs/INTEGRATION.md): same file names, sonames and links as the stock files they replace
+( cd "$HERE/libs/lib" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: libs/lib does not match libs/lib/SHA256SUMS"; exit 1; }
+for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1; do
+    [ -f "$R/lib/$f" ] && [ ! -L "$R/lib/$f" ] || { echo "ERROR: /lib/$f is not a file in the stock rootfs"; exit 1; }
+    install -m 755 "$HERE/libs/lib/$f" "$R/lib/$f"
+done
+for l in ld-uClibc.so.0:ld-uClibc-1.0.48.so ld-uClibc.so.1:ld-uClibc-1.0.48.so libc.so.0:libuClibc-1.0.48.so; do
+    [ "$(readlink -f "$R/lib/${l%%:*}")" = "$(readlink -f "$R/lib/${l##*:}")" ] || { echo "ERROR: /lib/${l%%:*} does not lead to ${l##*:}"; exit 1; }
+done
+echo "   ~ /lib/libuClibc-1.0.48.so, /lib/ld-uClibc-1.0.48.so, /lib/libgcc_s.so.1 (libs/build-info.txt)"
+
 echo "== binaries (byte-exact copy)"
 install -m 755 "$HERE/onvif/build/onvifd" "$R/usr/sbin/onvifd" && echo "   + /usr/sbin/onvifd"
 install -m 755 "$HERE/onvif/build/bindlocal.so" "$R/lib/bindlocal.so" && echo "   + /lib/bindlocal.so"
--- a/sdimage/build_parts.sh
+++ b/sdimage/build_parts.sh
@@ -2,8 +2,9 @@
 # Build the vendor partitions app.sq and data.sq (run in WSL):
 #   bash /mnt/c/cctv-1/sdimage/build_parts.sh
 #   OUT=<dir> WORK=<dir> bash .../build_parts.sh      (other output / scratch directories)
-# app.sq  : only the video app (swann_2505ac), enable_sensor + its C++ runtime (moved out of the
-#           rootfs). Removed from stock: cmd_exe, remote_console, swann_clip_uploader (cloud upload),
+# app.sq  : only the video app (swann_2505ac), enable_sensor + its C++ runtime: the 6-symbol
+#           libstdc++.so.6 shim (libs/, STOCK_AUDIT.md step 2 #8) in place of GCC's 1.8 MB
+#           libstdc++. Removed from stock: cmd_exe, remote_console, swann_clip_uploader (cloud upload),
 #           npcnntdb, efuse.sh, main_app_monitor.sh, scripts/, program_name (read only by the
 #           removed main_app_monitor.sh).
 # data.sq : the stock media drivers, AI models and ISP tuning, minus the Agora cloud video SDK and
@@ -22,7 +23,7 @@
 #   OVERLAY default /mnt/c/cctv-1/sdimage/overlay: the rootfs overlay of the same integration state;
 #   its init scripts must find everything they use from /mnt/app and /mnt/data (programs, paths,
 #   the modules S97media loads; comments do not count) in the new images (assets/init_refs.py).
-# Files of ours (not byte-identical to stock): OURS (data) and OURS_APP (app, none yet) below; any
+# Files of ours (not byte-identical to stock): OURS (data) and OURS_APP (app: the shim) below; any
 # other file that differs from stock stops the build.
 set -euo pipefail
 HERE=/mnt/c/cctv-1/sdimage
@@ -57,11 +58,12 @@
 echo "== app"
 mkdir -p "$W/app/lib"
 for f in swann_2505ac enable_sensor; do cp -a "$W/app_stock/$f" "$W/app/"; done
-cp -a "$W/root_stock/lib/libstdc++.so.6.0.30" "$W/app/lib/"
-ln -s libstdc++.so.6.0.30 "$W/app/lib/libstdc++.so.6"
-ln -s libstdc++.so.6.0.30 "$W/app/lib/libstdc++.so"
+# the app imports 6 symbols from libstdc++: the shim exports exactly those (libs/INTEGRATION.md);
+# no libstdc++.so link (only a linker reads it)
+( cd "$HERE/libs/lib" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: libs/lib does not match libs/lib/SHA256SUMS"; exit 1; }
+install -m 755 "$HERE/libs/lib/libstdc++.so.6" "$W/app/lib/libstdc++.so.6"
 (cd "$W/app" && find . -mindepth 1 | LC_ALL=C sort | sed 's/^\./   /')
-OURS_APP=()                      # app files of ours (e.g. a C++ runtime shim): none yet
+OURS_APP=(lib/libstdc++.so.6)    # app files of ours: the libstdc++ shim (libs/)
 
 echo "== data: removed"
 REMOVE=(lib/libagora-rtc-sdk.so
```

With this, `MANIFEST.app` lists `lib/libstdc++.so.6` as source `test` (ours; no `libstdc++.so.6.0.30`, no
links), and `assets/make_test_rootfs.sh` carries the 4,876-byte shim in the parts RAM-test rootfs, so the app
partition can be RAM-tested without flashing (section 6.3).

### 5.3 Optional: README.md

In "Building / re-flashing" step 3: "C runtime of the vendor programs (only when changing it):
`wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/libs/build_libs.sh` (pinned Buildroot toolchain, ~25 min);
offline tests: `.../libs/tests/run_tests.sh`". Partition table, app row: "only `swann_2505ac`,
`enable_sensor`, `lib/libstdc++.so.6` (a 6-symbol shim)"; rootfs row: "+ uClibc-ng 1.0.48 and libgcc_s
rebuilt from source (libs/)".

## 6. On-camera RAM-test checklist

For v0.8, run `sdimage/V08_RAMTEST.md` instead: Boot A there is Boot 1 here, Boot B is Boot 2, and it carries
these checks with v0.8's values. This section stays the background and the checklist of this component alone.
Where the two differ, V08_RAMTEST.md is right (v0.8 has enable_sensor's C too: no vendor `enable_sensor` in the
app partition, so Boot 2's app view has 2 files; our wpa_supplicant 2.12, no iwconfig; its flash order is
rootfs, then data and app in one U-Boot session).

Commands for the serial console (the image's BusyBox `sh`) are in `sh` blocks: paste them as they are.
They are plain text without Markdown escapes; `tests/run_tests.sh` section H parses every block with the
image's BusyBox and runs the blocks marked `# check:` on sample files. "Expected" says what must come
back. Blocks marked `# PC` run in Git Bash on the PC in `C:\cctv-1`, with `CAM` set to the camera's address.

### 6.1 Before the camera (WSL)
1. Apply 5.1/5.2, build `rootfs.sq` (`build.sh`) and the parts (`OUT=<dir> build_parts.sh`).
2. `bash /mnt/c/cctv-1/sdimage/libs/tests/run_tests.sh --images <out>/rootfs.sq <dir>/app.sq <dir>/data.sq`
   must end with `0 failed`.
3. Parts RAM-test rootfs on the new rootfs (Boot 2):
   `bash /mnt/c/cctv-1/sdimage/assets/make_test_rootfs.sh <out>/rootfs.sq <dir> <dir>/rootfs-partstest.sq`.
4. Only if the app partition is to be flashed before the rootfs (not the prescribed order, 6.4): a second
   one on the flashed v0.7 rootfs (Boot 2b):
   `bash /mnt/c/cctv-1/sdimage/assets/make_test_rootfs.sh /mnt/c/cctv-1/sdimage/release/v0.7/rootfs.sq <dir> <dir>/rootfs-partstest-v07.sq`.

### 6.2 Boot 1: new rootfs, app/data from flash (step 2 #9 alone, with the stock libstdc++)
Stage `rootfs.sq`, `sd_boot.py testboot --from-sd`. This is also the state after step 1 of 6.4.

1. The runtime files and their links:
   ```sh
   sha256sum /lib/libuClibc-1.0.48.so /lib/ld-uClibc-1.0.48.so /lib/libgcc_s.so.1
   ls -l /lib/ld-uClibc.so.0 /lib/ld-uClibc.so.1 /lib/libc.so.0
   ```
   Expected: `b99a6c3c…`, `fe245708…`, `c12924f2…` (section 9); the links `-> ld-uClibc.so.1`,
   `-> ld-uClibc-1.0.48.so`, `-> libuClibc-1.0.48.so`.
2. The loader's view (its ldd mode: lists the libraries, runs nothing, exit 0; safe while the app runs):
   ```sh
   cd /mnt/app && LD_TRACE_LOADED_OBJECTS=1 LD_LIBRARY_PATH=/mnt/app/lib LD_PRELOAD=/lib/bindlocal.so ./swann_2505ac; cd /
   cd /mnt/app && LD_TRACE_LOADED_OBJECTS=1 ./enable_sensor; cd /
   ```
   Expected: `/lib/bindlocal.so => /lib/bindlocal.so`, `libstdc++.so.6 => /mnt/app/lib/libstdc++.so.6`,
   `libgcc_s.so.1 => /lib/libgcc_s.so.1`, `libc.so.0 => /lib/libc.so.0`, `ld-uClibc.so.1 => /lib/ld-uClibc.so.0`
   (the addresses differ; this output was taken from the built images under qemu); for enable_sensor
   `libc.so.0 => /lib/libc.so.0` and `ld-uClibc.so.1 => /lib/ld-uClibc.so.0`.
3. Boot messages: `enable_sensor: 0x0`, `[sd] main app started`, `gpio driver installed`, as on v0.7; no
   `can't resolve symbol`, no `can't load library`.
4. What the running app has mapped:
   ```sh
   # check: maps
   P=$(pidof swann_2505ac); grep -e /lib/ /proc/$P/maps | awk '{print $6}' | sort -u
   ```
   Expected: `/lib/bindlocal.so`, `/lib/ld-uClibc-1.0.48.so`, `/lib/libgcc_s.so.1`, `/lib/libuClibc-1.0.48.so`,
   `/mnt/app/lib/libstdc++.so.6.0.30`.
5. The app log:
   ```sh
   # check: applog
   grep -e "can't resolve" -e "terminate called" -e "libstdc++ shim" -e "Segmentation" -e "Aborted" /var/log/main/current; echo "rc=$?"
   ```
   Expected: only `rc=1` (no line found).
6. The kernel log:
   ```sh
   # check: dmesg
   dmesg | grep -i -e segfault -e unhandled -e alignment -e "undefined instruction"; echo "rc=$?"
   ```
   Expected: `rc=1`, or exactly the lines a v0.7 boot shows.
7. `cat /proc/cpu/alignment` (if present): the `User` counters as on v0.7 (the libraries keep the stock
   alignment behaviour).
8. `head -n 60 /var/log/main/current`: the same start-up lines as a v0.7 boot (keep one for comparison),
   then `EVENT - ...` lines when someone moves in front of the camera.
9. The Wi-Fi MAC (S04gpio sets it at boot from the dynamic `fw_printenv`, i.e. with the new libc) and the
   stock Wi-Fi tools:
   ```sh
   M=$(fw_printenv -n wlan_mac); echo "env: $M"; ifconfig wlan0 | grep -i -e "HWaddr $M"; echo "rc=$?"
   wpa_supplicant -v; iwconfig wlan0
   ```
   Expected: `env: <the MAC>`, the `HWaddr` line with the same MAC and `rc=0`, as on v0.7; `wpa_supplicant
   v2.11`; the link. (With no `wlan_mac` in the environment S04gpio prints `no wlan_mac in the U-Boot
   environment` at boot, and the MAC comparison does not apply.)
10. Video, audio, PTZ, and the app's stream set-up and tear-down: each stream opened and closed 20 times,
    then three pan/tilt moves:
    ```sh
    # PC
    for i in $(seq 20); do for s in profile.0 HD; do python -I tools/rtsp_probe.py "rtsp://$CAM:554/live/$s" --secs 2 2>&1 | grep -q "STREAM OK" || echo "run $i $s: no video"; done; done; echo "loop done"
    for p in "-0.5 0" "0.5 0.3" "0 0"; do python -I tools/ptz_move.py "http://$CAM" $p; done
    ```
    Expected: only `loop done` from the first loop; `AbsoluteMove: 200` and the new position from each
    move; then on the console no `[sd] main app exited` since boot. VLC: picture, sound, date and label.
    (Which of these paths reach the app's 4 `pthread_cancel` and 2 `pthread_exit` call sites is not known.)
11. App restart: toggle "Tracking" on the web page: the app restarts (~50 s gap) and video returns;
    `killall swann_2505ac`: `[sd] main app exited - restarting in 3 s`, video returns.
12. `/api/debug`: `processes.vendor_app` true, `"watchdog":"not armed (maintenance boot)"` (a testboot has
    `console=ttyAMA0` on the kernel command line, and onvifd then deliberately leaves the hardware watchdog
    off), note `mem_avail_kb`.
13. 30-60 min later: no `[sd] main app exited` on the console, `mem_avail_kb` stable, and no Wi-Fi restarts:
    ```sh
    # check: netlog
    grep -e "not associated" -e "Router stopped answering" -e "no reply from wpa_supplicant" -e "restarting" /tmp/net.log; echo "rc=$?"
    ```
    Expected: `rc=1`, or no more such lines than a v0.7 soak of the same length shows.

Not covered by this RAM test (no way to run them without changing the camera's settings): the setup
hotspot (`wpa_supplicant` with `mode=2`, only after a factory reset) and the scan for the setup page's
network list (section 7).

### 6.3 Boot 2: parts RAM-test rootfs (the shim, and both parts together)
Stage `rootfs-partstest.sq` (never flash it), `sd_boot.py testboot --from-sd`. This is the final state.

1. Boot messages: `[sd] app: RAM-TEST view of the new image mounted (3 files: 1 from the test rootfs, 2 from
   flash, all SHA-256 OK)`; in v0.8, with enable_sensor's C, `(2 files: 1 from the test rootfs, 1 from flash, all
   SHA-256 OK)` (V08_RAMTEST.md B1).
2. The shim:
   ```sh
   ls -l /mnt/app/lib; sha256sum /mnt/app/lib/libstdc++.so.6; grep -c 'libstdc++ shim' /var/log/main/current
   ```
   Expected: only `libstdc++.so.6`, 4876 bytes, `00bff116…`; `0` (the shim writes only when it aborts the
   app: a real allocation failure, followed by an app restart).
3. Steps 2-13 of 6.2; in step 4 `/mnt/app/lib/libstdc++.so.6` instead of `libstdc++.so.6.0.30`;
   `mem_avail_kb` equal or slightly higher (not verified).

Boot 2b (only for the app-first order, 6.1 step 4): stage `rootfs-partstest-v07.sq`, testboot: the boot
message of step 1, then steps 2 and 3 (under v0.7 the runtime in `/lib` is the stock one: step 1 of 6.2
shows the stock files there, as expected).

### 6.4 Flash (prescribed order: rootfs, then the app partition)
1. `sd_boot.py flash` (rootfs; stage the production `rootfs.sq` again first), then a normal (flash) boot:
   the state of Boot 1. The UART is silent on a flash boot, so the console steps of 6.2 cannot be repeated:
   check video, the web page and `/api/debug`: `vendor_app` true,
   `"watchdog":"armed, 60 s timeout, fed every 5 s"`, `firmware`.
2. `sd_boot.py flashpart --part app --name app.sq`, then a normal boot: the state of Boot 2; the same
   checks.

Rollback in the reverse order (app partition first, then the rootfs; section 7): it passes through the
Boot 1 state again. For the app-first order, Boot 2b must have passed first.

## 7. Risks and rollback

- **Run-time differences not visible under qemu**: qemu emulates the system calls on the WSL kernel, not the
  camera's 5.10.130 kernel and its drivers. Mitigation: every libc code region is identical to stock code
  except the 13 of `tests/code_allowlist.txt` - 7 system-call wrappers whose only change is storing
  unchanged stack arguments back to their slots (checked instruction by instruction), the regex engine
  (no camera program uses it), one compare with swapped operands in `__malloc_consolidate`, the version
  banner - so the same system calls with the same arguments reach the kernel; the RAM test (section 6)
  covers the hardware paths (video, audio, NPU, motors, Wi-Fi).
- **libgcc_s code from a newer GCC** (114 regions: 64-bit division, fixed point, the unwinder core): equal
  results at run time, and every one of them executed by the tests; the app uses only the unwinder
  (forced unwinding for `pthread_cancel`/`pthread_exit`). Whether GCC changed the libgcc sources of these
  functions between 12.2.0 and 12.4.0 was not checked.
- **Layout** (section 4: 4 KiB segment alignment, other addresses, `e_entry` 0 in the libraries, merged
  unwind entries): harmless for Linux 5.10's ELF loader and uClibc's ld.so (checked in the 5.10.223 and
  uClibc-ng 1.0.48 sources, not in the vendor's 5.10.130 kernel) and run by every test.
- **Not RAM-tested**: the stock `wpa_supplicant` also runs, with the new libc, the setup hotspot (`mode=2`,
  only after a factory reset) and the network scan for the setup page; the RAM test can only exercise station
  mode (clearing the Wi-Fi configuration would take the camera off the network). Offline only station-mode
  configuration parsing was compared. If the hotspot were broken, a camera that has been factory-reset could
  be set up again only over the serial console. Mitigation: these modes use the same libc functions as
  station mode (identical code; `select`/`sendto`/`recvfrom` with the checked redundant stores); the
  static `wpa_supplicant` of the wpa component replaces the stock one later.
- **Shim**: the app's C++ parts lose nothing they can use; a C++ allocation failure aborts the app as before
  (with another message), S99camera restarts it. A vendor app update that needs more libstdc++ symbols does
  not start: the loader names the symbol in `/var/log/main/current`.
- **Mixing**: ld.so and libc share private structures (`struct elf_resolve`, TLS): always ship the three
  files together (build.sh's diff checks `lib/SHA256SUMS`). The shim is independent of the runtime.
- **Build host**: the locale tables come from the pinned glibc 2.27 sources, compiled by the host's
  `localedef`; another Ubuntu release could compile them differently: the locale-table hash then stops the
  build (section 2).
- **Rollback**: in the reverse order of 6.4: the previous `app.sq` first (`sd_boot.py flashpart --part app`),
  then the previous `rootfs.sq` (v0.7, `sd_boot.py flash`): that passes only through RAM-tested states
  (Boot 1). (Under qemu every combination works; on the camera only these were RAM-tested.) Or the stock
  images from the SD card (README "Restore stock"). Nothing else on the flash changes.

## 8. Plan for step 2 #4: the runtime into the app partition

**Preconditions** (other components): the static `wpa_supplicant` (`wpa/`), the static `fw_printenv`
(`tools-c/`) and `iwconfig` dropped (`S99network` with `cctv-wpa`). (A scan of every ELF file in the rootfs
built with section 5: `/bin/busybox`, which is also `init` and `/bin/sh`, `dropbear` and `onvifd` are static;
only `fw_printenv`, `iwconfig` and `wpa_supplicant` use uClibc.) Then no rootfs program needs uClibc; only
the vendor programs in the app partition do (plus `/lib/bindlocal.so`, which they preload; it has no NEEDED
entries and works with whatever `libc.so.0` the process has). **`S04gpio` runs `fw_printenv` before
`S81mount_fs` mounts `/mnt/app`**: with a uClibc `fw_printenv` the Wi-Fi MAC step would fail, so the static
one is mandatory; the phase-B `build.sh` gate below refuses any rootfs program with the uClibc interpreter.

**Layout**
- App partition: `lib/uclibc/` = `ld-uClibc-1.0.48.so`, `libuClibc-1.0.48.so`, `libgcc_s.so.1`, the links
  `ld-uClibc.so.0 -> ld-uClibc.so.1 -> ld-uClibc-1.0.48.so`, `libc.so.0 -> libuClibc-1.0.48.so`, and `VERSION`
  (lines of `build-info.txt`). The shim stays `lib/libstdc++.so.6`.
- Rootfs `/lib`: only links: `ld-uClibc.so.0`, `ld-uClibc.so.1`, `libc.so.0`, `libgcc_s.so.1` ->
  `/mnt/app/lib/uclibc/<same name>`. `/lib/ld-uClibc.so.0` must stay because it is the interpreter path
  written into `swann_2505ac` and `enable_sensor`. No environment change: the loader looks for `libc.so.0`
  and `libgcc_s.so.1` in the interpreter's directory (taken from the interpreter path, i.e. `/lib`, not the
  link target) and in `/lib`, finds the links, and maps the files of the app partition; `NEEDED
  ld-uClibc.so.1` is matched to the running interpreter by name (never loaded a second time). ld.so and libc
  then always come from the same partition, so they always match.
- Why a subdirectory: an old rootfs starts the app with `LD_LIBRARY_PATH=/mnt/app/lib`. A `libc.so.0` directly
  in `/mnt/app/lib` would be loaded by the old rootfs's ld.so (mixing ld.so and libc of different builds,
  which share private structures). `lib/uclibc/` is never searched by an old rootfs.
- Why links and not `LD_LIBRARY_PATH=/mnt/app/lib/uclibc` in S97media/S99camera: with links every start path
  (S97media's `enable_sensor`, S99camera, anything the app starts) finds the runtime without an environment,
  and the interpreter link is needed anyway.

**Flash order** (each combination run in section G of the tests):

| Rootfs | App partition | Result |
|---|---|---|
| old (runtime in `/lib`) | old | today |
| old | new (`lib/uclibc`) | works: `lib/uclibc` is never opened (tested) |
| new (links) | new | works: same system calls as with the runtime in `/lib` (tested) |
| new | old | `swann_2505ac` and `enable_sensor` cannot start (no interpreter): no video. onvifd, Wi-Fi, SSH and the watchdog are static and keep running. S97media logs `[sd] media: ERROR: the vendor C runtime is missing ...`, S99camera does not restart in a loop (tested: neither program starts) |

So: **app partition first** (RAM-test it under the current rootfs with the assets parts view, then
`flashpart`), then RAM-test and flash the new rootfs. A `testboot` of the new rootfs always runs against the
flashed app partition, so the wrong order shows at once in the RAM test (the S97media error, no video) and
nothing has been written. **Rollback in reverse order**: rootfs first, then the app partition. The rootfs build
cannot know what is on the flash; the order is enforced by the procedure, the RAM test and the boot messages.
(This is the opposite of the order for steps #8/#9 in section 5/6.4: there the app partition does not
depend on the rootfs, here the new rootfs depends on the new app partition.) The proposal's `S97media`
hunk touches the same file as enable_sensor's and kmod's `S97media` diffs: rebase it when it is applied.

**Changes** (`integration/step2-4-proposal.diff`, against the files after section 5; apply only when the
preconditions hold): `build_parts.sh` adds `lib/uclibc/` (+ `OURS_APP`); `build.sh` replaces the section-5
block by the links and a gate that no rootfs ELF has the uClibc interpreter; `S97media` logs the runtime (or the
error) before `enable_sensor`; `S99camera` does not start the app loop without a runtime. (The two init
scripts pass `sh -n` of the camera's BusyBox.)

```diff
--- a/sdimage/build_parts.sh
+++ b/sdimage/build_parts.sh
@@ -63,7 +63,14 @@
 ( cd "$HERE/libs/lib" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: libs/lib does not match libs/lib/SHA256SUMS"; exit 1; }
 install -m 755 "$HERE/libs/lib/libstdc++.so.6" "$W/app/lib/libstdc++.so.6"
 (cd "$W/app" && find . -mindepth 1 | LC_ALL=C sort | sed 's/^\./   /')
-OURS_APP=(lib/libstdc++.so.6)    # app files of ours: the libstdc++ shim (libs/)
+# the C runtime of the vendor programs (STOCK_AUDIT.md step 2 #4, libs/INTEGRATION.md section 8): a
+# rootfs that keeps only links in /lib uses it; a rootfs with its own copy in /lib never looks here
+U="$W/app/lib/uclibc"; mkdir -p "$U"
+for f in ld-uClibc-1.0.48.so libuClibc-1.0.48.so libgcc_s.so.1; do install -m 755 "$HERE/libs/lib/$f" "$U/$f"; done
+ln -s ld-uClibc-1.0.48.so "$U/ld-uClibc.so.1"; ln -s ld-uClibc.so.1 "$U/ld-uClibc.so.0"; ln -s libuClibc-1.0.48.so "$U/libc.so.0"
+sed -n '1p;/^files:/,/libgcc_s/p' "$HERE/libs/build-info.txt" > "$U/VERSION"; chmod 644 "$U/VERSION"
+OURS_APP=(lib/libstdc++.so.6    # app files of ours: the libstdc++ shim and the C runtime (libs/)
+          lib/uclibc/ld-uClibc-1.0.48.so lib/uclibc/libuClibc-1.0.48.so lib/uclibc/libgcc_s.so.1 lib/uclibc/VERSION)
 
 echo "== data: removed"
 REMOVE=(lib/libagora-rtc-sdk.so
--- a/sdimage/build.sh
+++ b/sdimage/build.sh
@@ -121,18 +121,18 @@
     fi
 done
 
-echo "== C runtime of the vendor programs (byte-exact copy; rebuilt from source by libs/build_libs.sh)"
-# uClibc-ng 1.0.48 (libc + ld.so) and GCC 12.4.0's libgcc_s, built as one set (STOCK_AUDIT.md step 2
-# #9, libs/INTEGRATION.md): same file names, sonames and links as the stock files they replace
-( cd "$HERE/libs/lib" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: libs/lib does not match libs/lib/SHA256SUMS"; exit 1; }
-for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1; do
-    [ -f "$R/lib/$f" ] && [ ! -L "$R/lib/$f" ] || { echo "ERROR: /lib/$f is not a file in the stock rootfs"; exit 1; }
-    install -m 755 "$HERE/libs/lib/$f" "$R/lib/$f"
+echo "== C runtime of the vendor programs: links into the app partition (/mnt/app/lib/uclibc)"
+# STOCK_AUDIT.md step 2 #4 (libs/INTEGRATION.md section 8): the runtime lives in the app partition;
+# the vendor programs' fixed interpreter path /lib/ld-uClibc.so.0 and the libraries' default search
+# path /lib stay valid through links. NEEDS an app.sq with lib/uclibc (flash that first).
+for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1 ld-uClibc.so.0 ld-uClibc.so.1 libc.so.0; do
+    rm -f "$R/lib/$f"
 done
-for l in ld-uClibc.so.0:ld-uClibc-1.0.48.so ld-uClibc.so.1:ld-uClibc-1.0.48.so libc.so.0:libuClibc-1.0.48.so; do
-    [ "$(readlink -f "$R/lib/${l%%:*}")" = "$(readlink -f "$R/lib/${l##*:}")" ] || { echo "ERROR: /lib/${l%%:*} does not lead to ${l##*:}"; exit 1; }
-done
-echo "   ~ /lib/libuClibc-1.0.48.so, /lib/ld-uClibc-1.0.48.so, /lib/libgcc_s.so.1 (libs/build-info.txt)"
+for l in ld-uClibc.so.0 ld-uClibc.so.1 libc.so.0 libgcc_s.so.1; do ln -s "/mnt/app/lib/uclibc/$l" "$R/lib/$l"; done
+# no program of the rootfs may still need uClibc (wpa_supplicant, fw_printenv: static; iwconfig: gone)
+bad=$(find "$R" -type f -exec sh -c 'readelf -lW "$1" 2>/dev/null | grep -q "interpreter: /lib/ld-uClibc" && echo "/${1#$2/}"' _ {} "$R" \;)
+[ -z "$bad" ] || { echo "ERROR: these rootfs programs still need uClibc: $bad"; exit 1; }
+echo "   ~ /lib/{ld-uClibc.so.0,ld-uClibc.so.1,libc.so.0,libgcc_s.so.1} -> /mnt/app/lib/uclibc/ (no rootfs program needs them)"
 
 echo "== binaries (byte-exact copy)"
 install -m 755 "$HERE/onvif/build/onvifd" "$R/usr/sbin/onvifd" && echo "   + /usr/sbin/onvifd"
--- a/sdimage/overlay/etc/init.d/S97media
+++ b/sdimage/overlay/etc/init.d/S97media
@@ -36,6 +36,14 @@
     done
     insmod /mnt/data/modules/gpio_driver.ko
     insmod /mnt/data/modules/motor.ko
+    # since STOCK_AUDIT step 2 #4 /lib/ld-uClibc.so.0 and libc.so.0 link into the app partition
+    if [ ! -e /lib/ld-uClibc.so.0 ]; then
+      echo "[sd] media: ERROR: the vendor C runtime is missing (/mnt/app/lib/uclibc): flash the app.sq that matches this rootfs" > /dev/console
+    else
+      case "$(readlink /lib/libc.so.0)" in
+        /mnt/app/*) echo "[sd] media: C runtime from the app partition: $(sed -n 1p /mnt/app/lib/uclibc/VERSION 2>/dev/null)" ;;
+      esac
+    fi
     cd /mnt/app && ./enable_sensor
     ;;
 esac
--- a/sdimage/overlay/etc/init.d/S99camera
+++ b/sdimage/overlay/etc/init.d/S99camera
@@ -12,6 +12,8 @@
       # setup mode (no Wi-Fi configured, e.g. after a factory reset): the video app waits,
       # so it cannot scan or touch wlan0 while the setup hotspot runs
       while [ ! -s /mnt/persist/cctv/wpa.conf ]; do sleep 5; done
+      # no C runtime (rootfs newer than the app partition, see S97media): do not restart in a loop
+      [ -e /lib/ld-uClibc.so.0 ] || { echo "[sd] main app NOT started: vendor C runtime missing" > /dev/console; exit 0; }
       while true; do
         # overlay timezone: POSIX TZ rule from camera.conf (re-read on every restart)
         TZV=$(sed -n 's/^tz=//p' /mnt/persist/cctv/camera.conf 2>/dev/null | sed -n '$p')
```

**Gain**: about 282 KB packed leave the rootfs (the three files; `rootfs.sq` ~1.65 MB -> ~1.37 MB) and enter
the app partition (`app.sq` ~3.04 MB -> ~3.33 MB, about 720 KiB still free). Estimate from the packed sizes
of section 9, not built. Not tested on the camera: the RAM-test view of the assets component bind-mounts the
app files into a tmpfs; the interpreter link resolves through it the same way (inferred; check `pidof
swann_2505ac` in that RAM test).

## 9. Sizes and SHA-256

| File | Bytes | Packed alone (xz, 64 KiB) | Stock bytes | Stock packed | SHA-256 |
|---|---|---|---|---|---|
| `libuClibc-1.0.48.so` | 599,960 | 233,472 | 599,960 | 237,568 | `b99a6c3c547219d55bff501304a4db589e8c50604bb15b826952d37fd35a4ae6` |
| `ld-uClibc-1.0.48.so` | 29,504 | 16,384 | 29,504 | 16,384 | `fe245708aec9682675f50c18091271ac464fd687b791d4fa5378057247d6793c` |
| `libgcc_s.so.1` | 124,340 | 40,960 | 124,340 | 40,960 | `c12924f2274f2f9972cfe608b41be7f63f9361f58cb4bcd014e685fb087bcb25` |
| the three together | | 282,624 | | 286,720 | |
| `libstdc++.so.6` (shim) | 4,876 | 4,096 | 1,806,744 (`.so.6.0.30`) | 528,384 | `00bff1162c69f1f7e6874eabb504083fd29142c754aae11c5b745543dfbf0f95` |

Images built by the integrator's scripts with the diffs of section 5 (copies run into scratch directories,
integration state of 2026-11-28 21:54): `rootfs.sq` 1,654,784 -> 1,654,784 bytes (limit 2,097,152; the
image is padded to 4 KiB: the bytes used go from 1,652,602 to 1,651,550, and only the three libraries
differ, links, modes and sizes included); `app.sq` 3,571,712 -> **3,043,328** bytes (partition 4,063,232:
free 480 KiB -> 996 KiB); `data.sq` unchanged (3,284,992).

## 10. Licences

| Component | Licence (SPDX) | Shipped as | How the source obligation is met |
|---|---|---|---|
| uClibc-ng 1.0.48 (libc, ld.so) | LGPL-2.1-or-later (COPYING.LIB is the LGPL 2.1; Buildroot records `LGPL-2.1+`) | rootfs `/lib`, dynamic libraries | the exact upstream tarball (pinned SHA-256 + signature), `uclibc-ng-1.0.48.config`, Buildroot 2024.05.3's three uClibc patches (inside its tarball), the two `uclibc.mk` edits and the whole procedure in `build_libs.sh`; `build_libs.sh sources DIR` copies all of it (Buildroot + the 10 tarballs + this directory) for a source release. Dynamic linking: the libraries can be replaced (this component does exactly that) |
| uClibc's built-in locale tables | generated from glibc 2.27's localedata: the FSF "does not claim any copyright interest" in those files; `i18n_ctype` is generated from the Unicode Character Database 10.0.0 (Unicode-DFS-2016) | inside `libuClibc-1.0.48.so` | `glibc-2.27.tar.xz` (pinned) + the generation steps in `build_libs.sh` |
| libgcc_s.so.1 (GCC 12.4.0) | GPL-3.0-or-later WITH GCC-exception-3.1 | rootfs `/lib` | `gcc-12.4.0.tar.xz` (pinned + signature) + Buildroot's GCC 12.4.0 patches (in its tarball) + `build_libs.sh` (incl. the `gcc.mk` edit); `build_libs.sh sources DIR` |
| Linux 5.10.223 UAPI headers | GPL-2.0-only WITH Linux-syscall-note | constants compiled into uClibc | `linux-5.10.223.tar.xz` (pinned + signature) |
| libstdc++ shim | MIT (our code; the project has no licence file yet, change it if one is chosen) | app `/mnt/app/lib` | source in `stdcxx-shim/` |
| test programs and scripts (incl. `code_compare.py`, `mutate.py`, `unwind_test.c`, `code_allowlist.txt`) | MIT | not shipped | |
| `symbols/*.syms` | data derived from the build of the libraries above (symbol names, addresses, sizes) | not shipped (test input) | made by `build_libs.sh` |
| build tools (Buildroot GPL-2.0-or-later, GCC/binutils GPL-3.0-or-later, gmp/mpfr/mpc LGPL-3.0-or-later, m4 GPL-3.0-or-later, patchelf GPL-3.0-or-later) | | not shipped | |
| removed: stock `libstdc++.so.6.0.30` (GPL-3.0-or-later WITH GCC-exception-3.1) | | no longer shipped | |

The images are for this one camera. If they are ever given to others, ship (or offer in writing) the
`build_libs.sh sources` directory with them.

## 11. Files

| File | |
|---|---|
| `build_libs.sh` | the build (section 2); `sources DIR` collects the corresponding source |
| `buildroot.fragment` | Buildroot options |
| `uclibc-ng-1.0.48.config` | uClibc configuration, with the evidence for each option |
| `sources.sha256` | the exact source set (10 tarballs) |
| `keys/` | pinned GPG keys (Buildroot, uClibc-ng, GCC, binutils, Linux, glibc) |
| `stdcxx-shim/` | the shim: `stdcxx_shim.c`, `stdcxx_shim.map` |
| `lib/` | the built files + `SHA256SUMS` |
| `symbols/` | the symbols of the unstripped build, per library (input of `code_compare.py`; not shipped) |
| `build-info.txt` | versions, sizes, hashes, the code comparison of the last build |
| `integration/step2-8-9.diff` | section 5 as a patch |
| `integration/step2-8-9.after-enable_sensor-C.build_parts.diff` | its `build_parts.sh` part rebased onto enable_sensor's `C-build_parts.sh.diff` (section 5) |
| `integration/step2-4-proposal.diff` | section 8 as a patch (later, see the preconditions) |
| `tests/run_tests.sh` | all offline tests (section 3); `tests/last-run.log` the last result |
| `tests/abi_compare.py` | export / version / dynamic-section comparison; model of uClibc's ld.so binding |
| `tests/code_compare.py` | every code region vs stock (branch targets and literals resolved), unwind tables, RW segment, `.rodata`; symbol files; coverage from qemu exec traces |
| `tests/code_allowlist.txt` | the 127 regions that differ from stock, each with the SHA-256 of its bytes and a group (reasons in its header) |
| `tests/mutate.py` | negative controls for `code_compare.py` (one deliberate change of each kind) |
| `tests/file_layout.py` | FILE offsets of the app's inlined getc |
| `tests/exidx_check.py` | ARM unwind tables: personality routines and descriptors |
| `tests/trace_norm.py` | normalises and compares qemu system-call traces |
| `tests/checklist.py` | section 6 of this file as plain text: tables, escapes, the `sh` blocks for section H |
| `tests/libc_abi_test.c`, `libgcc_test.c`, `unwind_test.c`, `shim_test.cpp`, `resolve_probe.c` | test programs (built at test time, not shipped) |

## v0.8 integration (2026-11-29)

Integrated into cctv-sd v0.8: Phase A only. `step2-8-9.diff`'s build.sh hunk applied (before `== binaries`); for
build_parts.sh `step2-8-9.after-enable_sensor-C.build_parts.diff` (enable_sensor's C is in). The step 2 #4 proposal
(the runtime into the app partition) is **not** applied. `tests/run_tests.sh --images out/rootfs.sq out/app.sq
out/data.sq` (`LIBS_WORK=~/s12-libs/build3`): 124 passed, 0 failed. Section 6 expects the stock wpa_supplicant
2.11 and iwconfig (6.2.9); v0.8 has our wpa_supplicant 2.12 and no iwconfig, and the merged checklist
`sdimage/V08_RAMTEST.md` (A2, B2) has the v0.8 values. It leaves out 6.2.2's `LD_TRACE_LOADED_OBJECTS` run of the
vendor `enable_sensor`: should the list mode ever not apply, it would run the tool under the live ISP (and the
vendor tool leaves app.sq in v0.8).

After the v0.8 review (2026-11-29, documentation only): section 6 starts with a pointer to `sdimage/V08_RAMTEST.md`,
and 6.3's app view line names the v0.8 count. The rollback of Phase A on the v0.8 tree is the reverse of the two
applied pieces: the build.sh hunk of `step2-8-9.diff` (`patch -R` applies it at an offset, without fuzz) and
`step2-8-9.after-enable_sensor-C.build_parts.diff` (exact). The build_parts.sh hunks of `step2-8-9.diff` itself were
never applied (their base is the file before enable_sensor's C): do not reverse the whole file (one of those three
hunks would still apply in reverse, two would fail). A forward `patch` refuses its build.sh hunk as previously applied.
`tests/run_tests.sh --images` on the rebuilt v0.8 images after the review: 124 passed, 0 failed.
