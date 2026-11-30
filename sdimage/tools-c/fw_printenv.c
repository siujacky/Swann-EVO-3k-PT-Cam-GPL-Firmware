// SPDX-License-Identifier: MIT
/*
 * fw_printenv - read-only reader of the U-Boot environment, for cctv-sd.
 *
 * Replaces the stock /bin/fw_printenv (U-Boot 2020.01 tools/env, dynamically linked against
 * the vendor uClibc). Written from scratch; for every valid way of calling it, it prints the
 * same bytes on stdout and stderr and exits with the same status as that tool (checked by
 * tests/test_fw_printenv.sh, which runs both side by side):
 *
 *   fw_printenv               every entry ("name=value") in stored order, one per line
 *   fw_printenv NAME...       "NAME=value" for each NAME; for a missing one
 *                               ## Error: "NAME" not defined
 *                             on stderr, the others are still printed, exit status 1
 *   fw_printenv -n NAME       the value only (-n / --noheader needs exactly one NAME)
 *
 * As there: options may come after names (getopt_long permutation), "--" ends them, long
 * options may be abbreviated (--no), and a NAME containing '=' matches the variable named by
 * its part before the '=' (printed as "NAME=value", the whole NAME). stdout is buffered like
 * the vendor uClibc's stdio (4096 bytes, the same flush points; line by line on a terminal),
 * stderr is not, so even both streams into one pipe come out in the same order.
 *
 * Where the environment is: like U-Boot, the first line of /etc/fw_env.config that does not
 * start with '#' and has at least 3 fields "device offset size [erase-size [sectors]]"
 * (offset: C integer; the sizes: hex). The camera's file: /dev/mtd1 0x0 0x10000 0x10000.
 * The area holds one copy: CRC-32 (zlib polynomial, little-endian) of the rest, then
 * NUL-terminated "name=value" strings up to an empty one.
 *
 * Different from U-Boot's tool, on purpose:
 *  - read-only: opens nothing for writing (U-Boot's tool creates and flock()s
 *    /var/lock/fw_printenv.lock even to read) and has no fw_setenv mode;
 *  - bad CRC: U-Boot's tool warns "Warning: Bad CRC, using default environment" and prints
 *    the default environment compiled into it (exit 0). This one prints an error and no
 *    variable, exit 1: a value only ever comes from a CRC-valid environment;
 *  - two lines in the config file (a redundant environment): refused, exit 1;
 *  - an entry that reaches the end of the area without a NUL: "## Error: environment not
 *    terminated", exit 1 (what U-Boot's code means to do; it reads past its buffer instead);
 *  - options: -n/--noheader, -h/--help, -v/--version only. U-Boot's -c, -l, -a and -s are
 *    refused (exit 1); -h needs no argument here (U-Boot 2020.01's -h wants one: a bug);
 *  - a short read says how many bytes were read (U-Boot prints a stale errno: "Success");
 *  - an MTD is read in one piece: no bad-block skipping on NAND (a bad block in the area
 *    gives a bad CRC, never wrong data; the camera's flash is NOR), and no UBI volumes
 *    (/dev/ubiX_Y: "Cannot get MTD information"; U-Boot's tool has a UBI mode).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <linux/fs.h>                   /* BLKGETSIZE64 */
#include <mtd/mtd-abi.h>                /* MEMGETINFO (read-only: it fills in a struct) */

#ifndef FW_ENV_CONFIG
#define FW_ENV_CONFIG "/etc/fw_env.config"   /* tests build a native copy with their own path */
#endif
#define CONFIG_MAX (64u << 10)          /* a larger config file is refused */
#define ENV_MAX    (1u << 20)           /* largest environment read (the camera's: 64 KiB) */
#define STDIO_BUF  4096                 /* uClibc's stdio buffer size */

static const char *prog = "fw_printenv";

/* ================================================================== output */
static char obuf[STDIO_BUF];
static size_t olen;
static int line_buffered;               /* stdout is a terminal */

static void write_all(int fd, const char *p, size_t n) {
    while (n) {
        ssize_t w = write(fd, p, n);
        if (w < 0) {
            if (errno == EINTR) continue;
            return;                     /* output gone: dropped, as stdio does */
        }
        p += w;
        n -= (size_t)w;
    }
}

static void out_flush(void) {
    write_all(1, obuf, olen);
    olen = 0;
}

/* One piece of a printf() call (a %s argument or a literal) or of fputs(), the way uClibc
 * 1.0.48's __stdio_fwrite() writes it: into the buffer if it fits; if not, the buffer is
 * written out and then the piece itself, unbuffered. On a terminal a newline flushes. */
static void out(const char *p, size_t n) {
    if (!n) return;
    if (n <= sizeof obuf - olen) {
        memcpy(obuf + olen, p, n);
        olen += n;
        if (line_buffered && memchr(p, '\n', n)) out_flush();
        return;
    }
    out_flush();
    write_all(1, p, n);
}

/* putc(c, stdout) as uClibc's __fputc_unlocked(): a full buffer is written out, c is buffered */
static void out_char(char c) {
    if (olen == sizeof obuf) out_flush();
    obuf[olen++] = c;
    if (line_buffered && c == '\n') out_flush();
}

static void outs(const char *s) { out(s, strlen(s)); }

/* stderr: unbuffered, every piece written at once (keeps the order against stdout) */
static void err(const char *s, ...) {
    va_list ap;
    va_start(ap, s);
    for (; s; s = va_arg(ap, const char *)) write_all(2, s, strlen(s));
    va_end(ap);
}

static char *num(unsigned long long v, char *end) {     /* decimal, ending at end[-1] */
    *--end = 0;
    do *--end = (char)('0' + v % 10); while (v /= 10);
    return end;
}

static void usage(void) {
    err("Usage: ", prog, " [-n] [VARIABLE]...\n"
        "Print variables from the U-Boot environment (cctv-sd: read-only)\n"
        "\n"
        " -h, --help           print this help.\n"
        " -v, --version        display version\n"
        " -n, --noheader       do not repeat variable name in output (exactly one VARIABLE)\n"
        "\n"
        "Reads the environment that " FW_ENV_CONFIG " describes; never writes anything.\n",
        NULL);
}

/* ================================================================== options */
static void opt_fail(const char *a, const char *b, const char *c) {
    err(prog, a, b, c, "\n", NULL);
    usage();
    exit(1);
}

static void unsupported(const char *opt) {
    opt_fail(": option ", opt, " is not supported by this read-only fw_printenv");
}

static void version(void) {
    err("fw_printenv (cctv-sd, read-only; output as U-Boot 2020.01's fw_printenv)\n", NULL);
    exit(0);
}

/* U-Boot's long options, any unambiguous abbreviation (getopt_long). Returns 1 for
 * --noheader, exits for the others. */
static int long_opt(const char *s) {
    static const char *const names[] = { "config", "help", "script", "noheader", "lock", "version" };
    const char *eq = strchr(s, '=');
    size_t n = eq ? (size_t)(eq - s) : strlen(s);
    int hit = -1, hits = 0;
    for (int k = 0; n && k < (int)(sizeof names / sizeof *names); k++) {
        if (strncmp(names[k], s, n)) continue;
        if (strlen(names[k]) == n) {    /* exact name */
            hit = k;
            hits = 1;
            break;
        }
        hit = k;
        hits++;
    }
    if (hits != 1) {                    /* the names differ in their first letter: never > 1 */
        char o[64] = "--";
        size_t l = strlen(s) < sizeof o - 3 ? strlen(s) : sizeof o - 3;
        memcpy(o + 2, s, l);
        o[2 + l] = 0;
        opt_fail(": unrecognized option `", o, "'");
    }
    const char *name = names[hit];
    if (!strcmp(name, "config") || !strcmp(name, "script") || !strcmp(name, "lock")) {
        char o[16] = "--";
        strcpy(o + 2, name);
        unsupported(o);
    }
    if (eq) opt_fail(": option `--", name, "' doesn't allow an argument");
    if (!strcmp(name, "help")) {
        usage();
        exit(0);
    }
    if (!strcmp(name, "version")) version();
    return 1;                           /* noheader */
}

/* ================================================================== config file */
struct envdev {
    const char *name;
    long long off;
    unsigned long long size, esize, sectors;
};

static int is_space(int c) { return c == ' ' || (c >= '\t' && c <= '\r'); }

/* The fields of one line as sscanf(line, "%ms %lli %lx %lx %lx") converts them; returns
 * how many it converted. Unconverted fields stay 0. The line is modified (NUL after the
 * device name). */
static int parse_line(char *s, struct envdev *d) {
    char *e;
    memset(d, 0, sizeof *d);
    while (is_space((unsigned char)*s)) s++;
    if (!*s) return 0;
    d->name = s;
    while (*s && !is_space((unsigned char)*s)) s++;
    if (!*s) return 1;
    *s++ = 0;
    d->off = strtoll(s, &e, 0);
    if (e == s) return 1;
    s = e;
    unsigned long long *f[] = { &d->size, &d->esize, &d->sectors };
    for (int k = 0; k < 3; k++) {
        *f[k] = strtoull(s, &e, 16);
        if (e == s) return 2 + k;
        s = e;
    }
    return 5;
}

/* the environment's place, as U-Boot's get_config() finds it */
static int read_config(struct envdev *d) {
    static char buf[CONFIG_MAX + 1];
    const char *path = FW_ENV_CONFIG;
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        err("Cannot parse config file '", path, "': ", strerror(errno), "\n", NULL);
        return -1;
    }
    size_t len = 0;
    for (;;) {
        ssize_t r = read(fd, buf + len, sizeof buf - 1 - len);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) break;              /* EOF or an error (a directory): parse what was read */
        len += (size_t)r;
        if (len == sizeof buf - 1) {
            close(fd);
            err("Cannot parse config file '", path, "': ", strerror(EFBIG), "\n", NULL);
            return -1;
        }
    }
    close(fd);
    buf[len] = 0;
    int found = 0;
    for (char *line = buf; line < buf + len;) {
        char *nl = memchr(line, '\n', (size_t)(buf + len - line));
        char *next = nl ? nl + 1 : buf + len;
        if (nl) *nl = 0;
        struct envdev t;
        if (line[0] != '#' && parse_line(line, &t) >= 3) {
            if (found) {
                err("Cannot use config file '", path, "': redundant environments (two device "
                    "lines) are not supported by this fw_printenv\n", NULL);
                return -1;
            }
            *d = t;
            found = 1;
        }
        line = next;
    }
    if (!found) {
        err("Cannot parse config file '", path, "': ", strerror(EINVAL), "\n", NULL);
        return -1;
    }
    return 0;
}

/* ================================================================== the environment */
static const char *data;                /* NUL-terminated "name=value" strings */
static size_t data_len;                 /* bytes after the CRC */

static uint32_t crc32(const unsigned char *p, size_t n) {
    uint32_t c = 0xffffffffu;
    while (n--) {
        c ^= *p++;
        for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xedb88320u & (0u - (c & 1)));
    }
    return ~c;
}

/* Opens the device and makes the checks of U-Boot's check_device_config(), with its
 * defaults: erase size = the environment size on an MTD (character) device, 512 bytes
 * otherwise; sectors: as many as the environment needs. A character device must be an MTD
 * of a flash type U-Boot's tool accepts (MEMGETINFO; same messages). Returns the fd, or -1
 * after a message. */
static int open_device(struct envdev *d) {
    int fd = open(d->name, O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        err("Cannot open ", d->name, ": ", strerror(errno), "\n", NULL);
        return -1;
    }
    struct stat st;
    if (fstat(fd, &st) < 0) {
        err("Cannot stat the file ", d->name, "\n", NULL);
        close(fd);
        return -1;
    }
    if (S_ISCHR(st.st_mode)) {          /* MTD */
        struct mtd_info_user mi;
        char t[24];
        if (ioctl(fd, MEMGETINFO, &mi) < 0) {           /* /dev/zero, a tty, ... */
            err("Cannot get MTD information for ", d->name, "\n", NULL);
            close(fd);
            return -1;
        }
        /* U-Boot's list. NAND is read here without its bad-block skipping: a bad block in
         * the area shows up as a bad CRC, never as wrong data (the camera's flash is NOR) */
        if (mi.type != MTD_NORFLASH && mi.type != MTD_NANDFLASH && mi.type != MTD_DATAFLASH &&
            mi.type != MTD_UBIVOLUME) {
            err("Unsupported flash type ", num(mi.type, t + sizeof t), " on ", d->name, "\n", NULL);
            close(fd);
            return -1;
        }
        if (!d->esize) d->esize = d->size;
        if (d->off < 0) {
            err("Cannot use a negative offset on ", d->name, "\n", NULL);
            close(fd);
            return -1;
        }
    } else {
        if (!d->esize) d->esize = 0x200;
        if (d->off < 0) {               /* counted back from the end of a block device */
            uint64_t sz;
            if (ioctl(fd, BLKGETSIZE64, &sz) < 0 || (long long)sz + d->off < 0) {
                err("Could not get block device size on ", d->name, "\n", NULL);
                close(fd);
                return -1;
            }
            d->off += (long long)sz;
        }
    }
    unsigned long long need = (d->size + d->esize - 1) / d->esize;     /* erase blocks */
    if (!d->sectors) d->sectors = need;
    if ((unsigned long long)d->off % d->esize) {
        err("Environment does not start on (erase) block boundary\n", NULL);
    } else if (need > d->sectors) {
        err("Environment does not fit into available sectors\n", NULL);
    } else {
        return fd;
    }
    close(fd);
    return -1;
}

/* reads d->size bytes at d->off into img; 0, or -1 after a message */
static int read_area(int fd, const struct envdev *d, unsigned char *img) {
    char a[24], b[24];
    if (lseek(fd, (off_t)d->off, SEEK_SET) == (off_t)-1) {
        err("Read error on ", d->name, ": ", strerror(errno), "\n", NULL);
        return -1;
    }
    for (size_t got = 0; got < d->size;) {
        ssize_t r = read(fd, img + got, (size_t)d->size - got);
        if (r < 0 && errno == EINTR) continue;
        if (r < 0) {
            err("Read error on ", d->name, ": ", strerror(errno), "\n", NULL);
            return -1;
        }
        if (r == 0) {
            err("Read error on ", d->name, ": short read (", num(got, a + sizeof a), " of ",
                num(d->size, b + sizeof b), " bytes)\n", NULL);
            return -1;
        }
        got += (size_t)r;
    }
    return 0;
}

/* the environment area -> data/data_len, if its CRC is right; 0, or -1 after a message */
static int read_env(void) {
    struct envdev d = { 0 };
    char a[24], b[24];
    if (read_config(&d) < 0) return -1;
    if (d.size <= 4 || d.size > ENV_MAX) {
        err("Environment size ", num(d.size, a + sizeof a), " in " FW_ENV_CONFIG
            " is not supported (5 to ", num(ENV_MAX, b + sizeof b), " bytes)\n", NULL);
        return -1;
    }
    int fd = open_device(&d);
    if (fd < 0) return -1;
    unsigned char *img = malloc((size_t)d.size);
    if (!img) {
        err("Not enough memory for environment (", num(d.size, a + sizeof a), " bytes)\n", NULL);
        close(fd);
        return -1;
    }
    int r = read_area(fd, &d, img);
    close(fd);
    if (r < 0) {
        free(img);
        return -1;
    }
    uint32_t stored = (uint32_t)img[0] | (uint32_t)img[1] << 8 | (uint32_t)img[2] << 16 |
                      (uint32_t)img[3] << 24;
    if (crc32(img + 4, (size_t)d.size - 4) != stored) {
        err("## Error: bad CRC in the U-Boot environment on ", d.name, " - not printed "
            "(U-Boot itself boots with its built-in default environment then)\n", NULL);
        free(img);
        return -1;
    }
    data = (const char *)img + 4;
    data_len = (size_t)d.size - 4;
    return 0;
}

/* Length of the entry at data[pos]: -1 at the end of the environment (an empty entry, or
 * the end of the area), -2 if it has no NUL before the end of the area. */
static long entry_len(size_t pos) {
    if (pos >= data_len || !data[pos]) return -1;
    const char *z = memchr(data + pos, 0, data_len - pos);
    return z ? (long)(z - (data + pos)) : -2;
}

/* The value of entry if its name is name. A name with '=' is compared up to and including
 * its first '=' (U-Boot's envmatch() does the same). */
static const char *match(const char *name, const char *entry) {
    const char *eq = strchr(name, '=');
    size_t n = eq ? (size_t)(eq - name) + 1 : strlen(name);
    if (strncmp(name, entry, n)) return NULL;
    if (eq) return entry + n;
    return entry[n] == '=' ? entry + n + 1 : NULL;
}

static void not_terminated(void) { err("## Error: environment not terminated\n", NULL); }

static const char *lookup(const char *name) {
    long len;
    for (size_t pos = 0; (len = entry_len(pos)) != -1; pos += (size_t)len + 1) {
        if (len == -2) {
            not_terminated();
            return NULL;
        }
        const char *v = match(name, data + pos);
        if (v) return v;
    }
    return NULL;
}

static int print_all(void) {
    long len;
    for (size_t pos = 0; (len = entry_len(pos)) != -1; pos += (size_t)len + 1) {
        if (len == -2) {
            not_terminated();
            return -1;
        }
        out(data + pos, (size_t)len);   /* printf("%s\n", entry) */
        out("\n", 1);
    }
    return 0;
}

/* ================================================================== main */
int main(int argc, char **argv) {
    int noheader = 0, nnames = 0, options = 1, rc = 0;
    if (argc > 0 && argv[0] && argv[0][0]) prog = argv[0];
    line_buffered = isatty(1);
    char **names = argv;                /* the non-options, compacted in place (permutation) */
    for (int i = 1; i < argc; i++) {
        char *a = argv[i];
        if (!options || a[0] != '-' || !a[1]) {
            names[nnames++] = a;
            continue;
        }
        if (a[1] == '-') {
            if (!a[2]) options = 0;     /* "--" */
            else noheader |= long_opt(a + 2);
            continue;
        }
        for (const char *c = a + 1; *c; c++) {
            char o[3] = { '-', *c, 0 };
            switch (*c) {
            case 'n': noheader = 1; break;
            case 'h': usage(); exit(0);
            case 'v': version(); break;
            case 'a': case 'c': case 'l': case 's': unsupported(o); break;
            default: opt_fail(": invalid option -- ", o + 1, "");
            }
        }
    }
    if (noheader && nnames != 1) {
        err("## Error: `-n'/`--noheader' option requires exactly one argument\n", NULL);
        return 1;
    }
    if (read_env() < 0) return 1;
    if (!nnames) rc = print_all();
    for (int i = 0; i < nnames; i++) {
        const char *v = lookup(names[i]);
        if (!v) {
            err("## Error: \"", names[i], "\" not defined\n", NULL);
            rc = -1;
            continue;
        }
        if (noheader) {                 /* puts(value): fputs() + putc('\n') */
            outs(v);
            out_char('\n');
            break;
        }
        outs(names[i]);                 /* printf("%s=%s\n", name, value) */
        out("=", 1);
        outs(v);
        out("\n", 1);
    }
    out_flush();
    return rc ? 1 : 0;
}
