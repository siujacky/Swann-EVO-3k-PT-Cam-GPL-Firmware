// SPDX-License-Identifier: MIT
/*
 * enable_sensor - cctv-sd's own replacement for the vendor helper /mnt/app/enable_sensor
 * (Swann SWIFI-SE3KPT: iPRO8500RV11AL SoC, MIS4001 image sensor on I2C bus 0).
 *
 * S97media runs it once, after the media kernel modules are loaded and before the vendor
 * camera app starts. It switches the sensor's master clock on (24 MHz) and pulses the
 * sensor's reset line, so that the app's sensor probe over I2C finds a running MIS4001.
 * It is installed off the PATH (/usr/libexec/cctv/enable_sensor): run by hand while the
 * app streams, it would switch the sensor clock off and reset the sensor under the ISP.
 *
 * It makes exactly the system calls of the vendor tool (stock sha256 d3b66328b7712e77...),
 * in the same order and with the same arguments, and prints the same lines. The vendor
 * sequence was recorded under emulation with fake devices; tests/run.sh records both
 * programs the same way and compares them byte for byte:
 *
 *   open("/dev/sys", O_RDWR)                     xm_common.ko's SYS device
 *   ioctl(fd, 0xC00C5915, {9,    0x3c, 0})       sensor clock off
 *   ioctl(fd, 0xC00C5915, {9,    0x3d, 24000000}) sensor clock = 24 MHz
 *   ioctl(fd, 0xC00C5915, {9,    0x3c, 1})       sensor clock on
 *   ioctl(fd, 0xC00C5915, {0x3f, 0x79, 1})       sensor reset asserted
 *   clock_nanosleep(CLOCK_REALTIME, 0, 200 us)
 *   ioctl(fd, 0xC00C5915, {0x3f, 0x79, 0})       sensor reset released
 *   open("/dev/i2c-0", O_RDWR)
 *   ioctl(fd2, I2C_SLAVE_FORCE, 0x30)            MIS4001 address (0x60 in 8-bit form);
 *                                                no bus transfer happens at all
 *   exit_group(0)                                the kernel closes both descriptors
 *
 * 0xC00C5915 is _IOWR('Y', 0x15, {u32 id, u32 op, u32 value}). xm_common.ko's sys_ioctl()
 * passes it to sys_mod_ctrl(), whose cases for these op codes call (module symbol names):
 * 0x3c sys_hal_sensor_clk_en(value), 0x3d sys_hal_sensor_clk_set(id, value),
 * 0x79 sys_hal_sensor_rst_en(id, value).
 *
 * Like the vendor tool it stops at the first failing call, prints the vendor SDK's error
 * code and still exits 0 (stock code: SYS wrapper 0x368E4, power-on routine 0x15FBC, I2C
 * helpers 0x32DF4/0x37E48, main 0x10D58):
 *  - 0x80010008: /dev/sys or /dev/i2c-0 could not be opened;
 *  - a SYS ioctl: ANY non-zero result is a failure and is printed as uClibc's ioctl() returns
 *    it: a kernel -errno (-4095..-1) as -1 = 0xffffffff, every other value unchanged (e.g.
 *    xm_common's own code 0x80010001, or a positive number);
 *  - I2C_SLAVE_FORCE: only a negative result is a failure; /dev/i2c-0 is closed, then
 *    0xffffffff is printed.
 *
 * Raw system calls on purpose: musl's open() would add O_LARGEFILE and its usleep() uses
 * nanosleep(); the vendor tool (uClibc) passes plain O_RDWR, mode 0, and sleeps with
 * clock_nanosleep() on a 32-bit timespec. No libc function other than the start-up code
 * is used.
 */
#include <stdint.h>

#if !defined(__arm__) || defined(__thumb__)
#error "build for 32-bit ARM in ARM state (-marm): the system call helper uses r7 directly"
#endif

/* ARM EABI system call numbers (the camera's 5.10 kernel; same as the vendor tool) */
#define NR_exit_group      248
#define NR_write           4
#define NR_open            5
#define NR_close           6
#define NR_ioctl           54
#define NR_clock_nanosleep 265       /* legacy 32-bit timespec variant */

#define O_RDWR_            02
#define CLOCK_REALTIME_    0

#define SYS_DEV            "/dev/sys"
#define SYS_MOD_CTRL       0xC00C5915u   /* _IOWR('Y', 0x15, struct sys_mod_ctrl) */
#define OP_SENSOR_CLK_EN   0x3c
#define OP_SENSOR_CLK_SET  0x3d
#define OP_SENSOR_RST_EN   0x79
#define SENSOR_CLK_ID      9
#define SENSOR_RST_ID      0x3f
#define SENSOR_MCLK_HZ     24000000u
#define RESET_PULSE_NS     200000        /* the vendor SDK's default reset hold, 200 us */

#define I2C_DEV            "/dev/i2c-0"
#define I2C_SLAVE_FORCE    0x0706
#define SENSOR_ADDR_8BIT   0x60

#define ERR_OPEN           0x80010008u   /* vendor SDK: device open failed */
#define ERR_IOCTL          0xffffffffu   /* vendor SDK: ioctl() returned -1 */
#define LIBC_ERRNO_MIN     0xfffff001ul  /* -4095: uClibc maps raw results -4095..-1 to -1 */

struct sys_mod_ctrl {
    uint32_t id;
    uint32_t op;
    uint32_t value;
};
_Static_assert(sizeof(struct sys_mod_ctrl) == 12, "SYS_MOD_CTRL carries 12 bytes");
_Static_assert(((SYS_MOD_CTRL >> 16) & 0x3fff) == sizeof(struct sys_mod_ctrl), "ioctl size");

struct timespec32 {
    int32_t tv_sec;
    int32_t tv_nsec;
};

/* One system call, arguments in r0-r3, number in r7; returns -errno on failure. */
static long sc4(long nr, long a, long b, long c, long d)
{
    register long r7 __asm__("r7") = nr;
    register long r0 __asm__("r0") = a;
    register long r1 __asm__("r1") = b;
    register long r2 __asm__("r2") = c;
    register long r3 __asm__("r3") = d;
    __asm__ __volatile__("svc 0"
                         : "+r"(r0)
                         : "r"(r7), "r"(r1), "r"(r2), "r"(r3)
                         : "memory");
    return r0;
}

static void say(const char *s)
{
    long n = 0;
    while (s[n])
        n++;
    sc4(NR_write, 1, (long)s, n, 0);
}

/* the vendor tool's last line: "enable_sensor: 0x%x\n" */
static int finish(uint32_t code)
{
    char buf[] = "enable_sensor: 0x00000000\n";
    char *p = buf + 17;                  /* first digit */
    int started = 0;
    for (int shift = 28; shift >= 0; shift -= 4) {
        unsigned d = (code >> shift) & 0xf;
        if (d || started || shift == 0) {
            *p++ = "0123456789abcdef"[d];
            started = 1;
        }
    }
    *p++ = '\n';
    *p = 0;
    say(buf);
    return 0;                            /* the vendor tool always exits 0 */
}

/* One module-control call, with the result the vendor SDK's wrapper hands up: 0 = success,
   anything else is the error code (see the header: uClibc's -4095..-1 -> -1 mapping). */
static uint32_t sys_ctrl(long fd, uint32_t id, uint32_t op, uint32_t value)
{
    struct sys_mod_ctrl c = { id, op, value };
    unsigned long r = (unsigned long)sc4(NR_ioctl, fd, (long)SYS_MOD_CTRL, (long)&c, 0);
    return r >= LIBC_ERRNO_MIN ? ERR_IOCTL : (uint32_t)r;
}

int main(void)
{
    static const struct timespec32 hold = { 0, RESET_PULSE_NS };
    uint32_t err;
    long fd = sc4(NR_open, (long)SYS_DEV, O_RDWR_, 0, 0);
    if (fd < 0)
        return finish(ERR_OPEN);

    /* sensor clock: off, 24 MHz, on - then a 200 us reset pulse. The first non-zero result
       stops the sequence and is printed. */
    if ((err = sys_ctrl(fd, SENSOR_CLK_ID, OP_SENSOR_CLK_EN, 0)) != 0 ||
        (err = sys_ctrl(fd, SENSOR_CLK_ID, OP_SENSOR_CLK_SET, SENSOR_MCLK_HZ)) != 0 ||
        (err = sys_ctrl(fd, SENSOR_CLK_ID, OP_SENSOR_CLK_EN, 1)) != 0 ||
        (err = sys_ctrl(fd, SENSOR_RST_ID, OP_SENSOR_RST_EN, 1)) != 0)
        return finish(err);
    sc4(NR_clock_nanosleep, CLOCK_REALTIME_, 0, (long)&hold, 0);
    if ((err = sys_ctrl(fd, SENSOR_RST_ID, OP_SENSOR_RST_EN, 0)) != 0)
        return finish(err);

    /* the vendor sensor driver's I2C set-up: open the bus, select the sensor's address.
       Nothing is sent: I2C_SLAVE_FORCE only stores the address in the open file. The vendor
       helpers treat only a negative result as a failure. */
    long i2c = sc4(NR_open, (long)I2C_DEV, O_RDWR_, 0, 0);
    if (i2c < 0)
        return finish(ERR_OPEN);
    if (sc4(NR_ioctl, i2c, I2C_SLAVE_FORCE, SENSOR_ADDR_8BIT >> 1, 0) < 0) {
        sc4(NR_close, i2c, 0, 0, 0);
        return finish(ERR_IOCTL);
    }
    say("[SENSOR]mis4001_set_slave_addr[470]: Sensor dev [0] set slave addr 0x60 success.\n");
    say("[SENSOR]mis4001_i2c_init[498]: ====== i2c[0] init success!=======\n");
    return finish(0);
}
