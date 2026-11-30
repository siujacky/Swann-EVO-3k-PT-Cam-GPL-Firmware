/*
 * In-process tests of dhcpd_min internals (built with ASan/UBSan): configuration checks,
 * socket options, reply routing on the target (unicast vs broadcast), the private clock
 * (wrap-around, stale readings, a 40-day session), leases JSON bounds, the option parser,
 * and a mutation fuzzer that feeds exact-size heap copies (so any over-read is caught)
 * and checks every reply and the lease table. run.sh also builds it for armhf and runs
 * it under qemu: long is 32 bits there, as on the camera.
 * Usage: unit_dhcpd_min [fuzz_iterations]        UNIT_VERBOSE=1 prints the module's log,
 *        UNIT_QEMU=1 (set by run.sh) tolerates what qemu-user cannot emulate
 */
#include "../../dhcpd_min.c"

#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <stdarg.h>
#include <stdlib.h>
#include <sys/uio.h>
#include <time.h>

static int passed, failed;
static long nlogs;
static char last_log[256];

void cctv_log(const char *fmt, ...)
{
    va_list ap;
    nlogs++;
    va_start(ap, fmt);
    vsnprintf(last_log, sizeof last_log, fmt, ap);
    va_end(ap);
    if (getenv("UNIT_VERBOSE")) fprintf(stderr, "%s\n", last_log);
}

#define CHECK(c) do { if (c) passed++; else { failed++; \
        fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); } } while (0)

#define IP(a, b, c, d) ((uint32_t)(a) << 24 | (uint32_t)(b) << 16 | (uint32_t)(c) << 8 | (d))
#define SRV  IP(192, 168, 4, 1)
#define POOL IP(192, 168, 4, 2)

static unsigned char *last;                           /* reply buffer: REPLY_MAX on the heap */
static uint32_t last_uc;

/* the caller's clock as on the camera: long milliseconds that wrap */
static long add_ms(long t, unsigned long d) { return (long)((unsigned long)t + d); }
static long sub_ms(long t, unsigned long d) { return (long)((unsigned long)t - d); }
#define DAY_MS (24UL * 3600 * 1000)

static struct dhcpd_cfg cfg(int test_mode, int pool)
{
    struct dhcpd_cfg c;
    memset(&c, 0, sizeof c);
    snprintf(c.ifname, sizeof c.ifname, "wlan0");
    c.server_ip.s_addr = htonl(SRV);
    c.netmask.s_addr = htonl(IP(255, 255, 255, 0));
    c.pool_first.s_addr = htonl(POOL);
    c.pool_size = pool;
    c.lease_secs = 3600;
    snprintf(c.captive_url, sizeof c.captive_url, "http://192.168.4.1/setup");
    snprintf(c.domain, sizeof c.domain, "cam.setup");
    c.server_port = 67;
    c.client_port = 68;
    c.test_mode = test_mode;
    return c;
}

/* ------------------------------------------------------------ request builder */
struct pkt { unsigned char b[REQ_MAX]; size_t n; };

static void opt(struct pkt *p, unsigned code, size_t len, const void *v)
{
    if (p->n + 2 + len > sizeof p->b) return;
    p->b[p->n++] = (unsigned char)code;
    p->b[p->n++] = (unsigned char)len;
    if (len) memcpy(p->b + p->n, v, len);
    p->n += len;
}

static void opt32(struct pkt *p, unsigned code, uint32_t v)
{
    unsigned char b[4];
    put32(b, v);
    opt(p, code, 4, b);
}

/* type < 0: no option 53; client id -> MAC 02:00:5e:00:hi:lo */
static void req(struct pkt *p, int type, unsigned id, uint32_t xid, uint32_t ciaddr)
{
    const unsigned char mac[6] = { 0x02, 0, 0x5e, 0, (unsigned char)(id >> 8), (unsigned char)id };
    unsigned char t = (unsigned char)type;
    memset(p, 0, sizeof *p);
    p->b[0] = 1;
    p->b[1] = 1;
    p->b[2] = 6;
    put32(p->b + 4, xid);
    put32(p->b + 12, ciaddr);
    memcpy(p->b + 28, mac, 6);
    put32(p->b + 236, DHCP_MAGIC);
    p->n = DHCP_OPTS;
    if (type >= 0) opt(p, 53, 1, &t);
}

static void end(struct pkt *p) { if (p->n < sizeof p->b) p->b[p->n++] = 255; }

/* the request as an exact-size heap copy, so ASan sees any read past its end */
static size_t run_n(const struct pkt *p, size_t n, long now)
{
    unsigned char *in = malloc(n ? n : 1);
    if (!in) abort();
    memcpy(in, p->b, n);
    size_t len = handle_packet(in, n, clock_ms(now), last, &last_uc);   /* as dhcpd_handle */
    free(in);
    return len;
}

static size_t run(const struct pkt *p, long now) { return run_n(p, p->n, now); }

/* strict check of a reply to request q: returns its message type, 0 = malformed */
static int reply_ok(const unsigned char *o, size_t n, const struct pkt *q)
{
    int seen[256] = { 0 }, count = 0, type = 0;
    if (n < REPLY_MIN || n > REPLY_MAX || o[0] != 2 || o[1] != 1 || o[2] != 6 || o[3] ||
        memcmp(o + 4, q->b + 4, 4) || memcmp(o + 10, q->b + 10, 2) ||
        memcmp(o + 28, q->b + 28, 16) || get32(o + 20) || get32(o + 24) ||
        get32(o + 236) != DHCP_MAGIC)
        return 0;
    for (size_t k = 44; k < 236; k++)                 /* sname, file */
        if (o[k]) return 0;
    size_t i = DHCP_OPTS;
    for (;;) {
        if (i >= n) return 0;
        unsigned c = o[i++];
        if (c == 255) break;
        if (c == 0 || i >= n) return 0;
        size_t len = o[i++];
        if (len > n - i || seen[c]++) return 0;
        if (count == 0 && (c != 53 || len != 1)) return 0;
        if (count == 1 && (c != 54 || len != 4 || get32(o + i) != st.server)) return 0;
        if (c == 3 && !seen[1]) return 0;             /* mask before router (RFC 2132 3.3) */
        if (c == 53) type = o[i];
        count++;
        i += len;
    }
    for (; i < n; i++)
        if (o[i]) return 0;
    uint32_t yi = get32(o + 16);
    if (type == DHCPNAK) return count == 2 && !yi && !get32(o + 12) ? type : 0;
    if (!seen[1] || !seen[3] || !seen[6]) return 0;
    if (type == DHCPOFFER)
        return seen[51] && seen[58] && seen[59] && pool_slot(yi) && !get32(o + 12) ? type : 0;
    if (type == DHCPACK) return (seen[51] ? pool_slot(yi) != NULL : yi == 0) ? type : 0;
    return 0;
}

static const unsigned char *ropt(const unsigned char *o, size_t n, unsigned code, size_t *len)
{
    for (size_t i = DHCP_OPTS; i + 1 < n && o[i] != 255; i += 2 + (size_t)o[i + 1])
        if (o[i] == code) {
            *len = o[i + 1];
            return o + i + 2;
        }
    return NULL;
}

/* one MAC per live slot, no MAC on free/declined slots, nothing beyond pool_size */
static int table_ok(void)
{
    static const unsigned char zero[6];
    for (int i = 0; i < POOL_MAX; i++) {
        const struct slot *a = &st.pool[i];
        int live = a->state == S_OFFERED || a->state == S_BOUND;
        if (a->state > S_DECLINED || (i >= st.cfg.pool_size && a->state != S_FREE)) return 0;
        if (live != (memcmp(a->mac, zero, 6) != 0) || (a->mac[0] & 1)) return 0;
        for (int j = i + 1; live && j < st.cfg.pool_size; j++)
            if ((st.pool[j].state == S_OFFERED || st.pool[j].state == S_BOUND) &&
                !memcmp(a->mac, st.pool[j].mac, 6))
                return 0;
    }
    return 1;
}

static int lowest_free_fd(void)
{
    int fd = open("/dev/null", O_RDONLY);
    if (fd >= 0) close(fd);
    return fd;
}

/* ---------------------------------------------------------------------- tests */
static void test_config(void)
{
    struct dhcpd_cfg c = cfg(0, 8);
    CHECK(setup_cfg(&c) && st.lease_s == 3600 && st.cfg.pool_size == 8);
    c.pool_size = 0;
    CHECK(!setup_cfg(&c));
    c.pool_size = -1;
    CHECK(!setup_cfg(&c));
    c.pool_size = 33;
    CHECK(!setup_cfg(&c));
    c.pool_size = 32;                                 /* .2 .. .33 */
    CHECK(setup_cfg(&c));
    c = cfg(0, 2);                                    /* .254 + broadcast */
    c.pool_first.s_addr = htonl(IP(192, 168, 4, 254));
    CHECK(!setup_cfg(&c));
    c.pool_size = 1;
    CHECK(setup_cfg(&c));
    c = cfg(0, 8);                                    /* network address */
    c.pool_first.s_addr = htonl(IP(192, 168, 4, 0));
    CHECK(!setup_cfg(&c));
    c.pool_first.s_addr = htonl(SRV);                 /* starts at the server */
    CHECK(!setup_cfg(&c));
    c = cfg(0, 8);                                    /* server inside / right after the pool */
    c.server_ip.s_addr = htonl(IP(192, 168, 4, 9));
    CHECK(!setup_cfg(&c));
    c.server_ip.s_addr = htonl(IP(192, 168, 4, 10));
    CHECK(setup_cfg(&c));
    c.server_ip.s_addr = htonl(IP(192, 168, 4, 255)); /* broadcast */
    CHECK(!setup_cfg(&c));
    c = cfg(0, 8);                                    /* other subnet */
    c.pool_first.s_addr = htonl(IP(192, 168, 5, 2));
    CHECK(!setup_cfg(&c));
    c = cfg(0, 8);                                    /* pool wrapping past 255.255.255.255 */
    c.server_ip.s_addr = htonl(IP(255, 255, 255, 1));
    c.netmask.s_addr = htonl(IP(255, 255, 255, 0));
    c.pool_first.s_addr = htonl(IP(255, 255, 255, 250));
    CHECK(!setup_cfg(&c));
    c = cfg(0, 8);
    c.netmask.s_addr = htonl(IP(255, 0, 255, 0));     /* not contiguous */
    CHECK(!setup_cfg(&c));
    c.netmask.s_addr = htonl(IP(255, 255, 255, 254)); /* /31 */
    CHECK(!setup_cfg(&c));
    c.netmask.s_addr = 0;
    CHECK(!setup_cfg(&c));
    c = cfg(0, 1);                                    /* /30: server .1, pool .2 */
    c.netmask.s_addr = htonl(IP(255, 255, 255, 252));
    CHECK(setup_cfg(&c));
    c = cfg(0, 8);
    c.ifname[0] = 0;                                  /* target mode needs the interface */
    CHECK(!setup_cfg(&c));
    c.test_mode = 1;
    CHECK(setup_cfg(&c));
    c = cfg(0, 8);
    c.client_port = 0;
    CHECK(!setup_cfg(&c));
    c = cfg(0, 8);
    c.lease_secs = 0;
    CHECK(setup_cfg(&c) && st.lease_s == 3600);
    c.lease_secs = 5;
    CHECK(setup_cfg(&c) && st.lease_s == 60);
    c.lease_secs = 4000000000u;
    CHECK(setup_cfg(&c) && st.lease_s == 7 * 86400);
    CHECK(!setup_cfg(NULL) && st.fd == -1 && st.cfg.pool_size == 0);

    /* unterminated strings are cut, and the longest possible reply still fits */
    struct pkt p;
    size_t l = 0;
    c = cfg(0, 8);
    memset(c.ifname, 'i', sizeof c.ifname);
    memset(c.captive_url, 'u', sizeof c.captive_url);
    memset(c.domain, 'd', sizeof c.domain);
    CHECK(setup_cfg(&c) && strlen(st.cfg.ifname) == 15 && strlen(st.cfg.captive_url) == 127 &&
          strlen(st.cfg.domain) == 31);
    req(&p, DHCPDISCOVER, 1, 1, 0);
    end(&p);
    size_t n = run(&p, 0);
    CHECK(n == 448 && reply_ok(last, n, &p) == DHCPOFFER);
    const unsigned char *u = ropt(last, n, 114, &l);
    CHECK(u && l == 127 && u[0] == 'u' && u[126] == 'u');
}

static void test_socket(void)
{
    struct dhcpd_cfg c = cfg(1, 8);
    struct sockaddr_in a, me = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    socklen_t al = sizeof a, vl;
    int v, free_fd = lowest_free_fd();
    c.server_port = 0;
    int fd = dhcpd_open(&c);
    CHECK(fd >= 0 && st.fd == fd);
    CHECK((fcntl(fd, F_GETFL) & O_NONBLOCK) && (fcntl(fd, F_GETFD) & FD_CLOEXEC));
    v = 0, vl = sizeof v;
    CHECK(getsockopt(fd, SOL_SOCKET, SO_BROADCAST, &v, &vl) == 0 && v);
    v = 0, vl = sizeof v;
    CHECK(getsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &v, &vl) == 0 && v);
    CHECK(getsockname(fd, (struct sockaddr *)&a, &al) == 0 &&
          a.sin_addr.s_addr == htonl(INADDR_LOOPBACK) && a.sin_port != 0);
    CHECK(dhcpd_open(&c) == -1 && st.fd == fd);       /* single instance */
    dhcpd_handle(fd + 100, 0);                        /* not ours: ignored */
    dhcpd_handle(fd, 0);                              /* empty queue: returns at once */
    dhcpd_close(fd + 100);
    CHECK(st.fd == fd);

    /* through the real socket: DISCOVER, zero-length datagram, DISCOVER - one
     * dhcpd_handle() call answers both requests to the sender */
    int cl = socket(AF_INET, SOCK_DGRAM, 0), got = 0, good = 0;
    struct pkt p, p2;
    unsigned char r[1024];
    CHECK(cl >= 0 && bind(cl, (struct sockaddr *)&me, sizeof me) == 0);
    req(&p, DHCPDISCOVER, 1, 0xabcd, 0);
    end(&p);
    req(&p2, DHCPDISCOVER, 2, 0xabce, 0);
    end(&p2);
    CHECK(sendto(cl, p.b, p.n, 0, (struct sockaddr *)&a, sizeof a) == (ssize_t)p.n);
    CHECK(sendto(cl, p.b, 0, 0, (struct sockaddr *)&a, sizeof a) == 0);
    CHECK(sendto(cl, p2.b, p2.n, 0, (struct sockaddr *)&a, sizeof a) == (ssize_t)p2.n);
    nanosleep(&(struct timespec){ 0, 200000000L }, NULL);   /* loopback may lag (WSL2) */
    dhcpd_handle(fd, 0);
    for (;;) {
        struct pollfd pc = { cl, POLLIN, 0 };
        if (poll(&pc, 1, got < 2 ? 2000 : 200) != 1) break;
        ssize_t rn = recv(cl, r, sizeof r, MSG_DONTWAIT);
        if (rn <= 0) break;
        got++;
        good += reply_ok(r, (size_t)rn, get32(r + 4) == 0xabcd ? &p : &p2) == DHCPOFFER;
    }
    CHECK(got == 2 && good == 2);
    close(cl);
    dhcpd_close(fd);
    char j[8];
    CHECK(st.fd == -1 && dhcpd_leases_json(j, sizeof j, 0) == 2 && !strcmp(j, "[]"));
    fd = dhcpd_open(&c);                              /* reopen after close */
    CHECK(fd >= 0);
    dhcpd_close(fd);
    c.pool_size = 0;
    CHECK(dhcpd_open(&c) == -1 && dhcpd_open(NULL) == -1 && st.fd == -1);

    /* target mode: an interface that does not exist fails cleanly (no fd leak) */
    c = cfg(0, 8);
    c.server_port = 0;
    snprintf(c.ifname, sizeof c.ifname, "nosuch0");
    CHECK(dhcpd_open(&c) == -1 && st.fd == -1);
    CHECK(lowest_free_fd() == free_fd);
    /* ... and "lo" binds INADDR_ANY + SO_BINDTODEVICE (unprivileged since Linux 5.7) */
    snprintf(c.ifname, sizeof c.ifname, "lo");
    fd = dhcpd_open(&c);
    if (fd >= 0) {
        char dev[16] = "";
        socklen_t dl = sizeof dev;
        al = sizeof a;
        int g = getsockopt(fd, SOL_SOCKET, SO_BINDTODEVICE, dev, &dl);
        if (g < 0 && getenv("UNIT_QEMU"))             /* qemu-user does not implement it */
            printf("unit: SO_BINDTODEVICE read-back unsupported under qemu (%s), not checked\n",
                   strerror(errno));
        else
            CHECK(g == 0 && !strcmp(dev, "lo"));
        CHECK(getsockname(fd, (struct sockaddr *)&a, &al) == 0 && a.sin_addr.s_addr == INADDR_ANY);
        dhcpd_close(fd);
    } else {
        printf("unit: SO_BINDTODEVICE not permitted here, target-mode open not checked\n");
    }
    CHECK(lowest_free_fd() == free_fd);
}

static void test_routing(void)
{
    struct dhcpd_cfg c = cfg(0, 8);
    struct sockaddr_in to, from = { .sin_family = AF_INET, .sin_port = htons(40000),
                                    .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    struct pkt p;
    CHECK(setup_cfg(&c));
    req(&p, DHCPDISCOVER, 1, 1, 0);
    end(&p);
    CHECK(reply_ok(last, run(&p, 0), &p) == DHCPOFFER && last_uc == 0);
    to = reply_to(&from, last_uc);
    CHECK(to.sin_addr.s_addr == htonl(INADDR_BROADCAST) && to.sin_port == htons(68));
    req(&p, DHCPREQUEST, 1, 2, 0);                    /* SELECTING: broadcast */
    opt32(&p, 54, SRV);
    opt32(&p, 50, POOL);
    end(&p);
    CHECK(reply_ok(last, run(&p, 0), &p) == DHCPACK && last_uc == 0);
    req(&p, DHCPREQUEST, 1, 3, POOL);                 /* RENEWING: unicast to ciaddr */
    end(&p);
    CHECK(reply_ok(last, run(&p, 1000), &p) == DHCPACK && last_uc == POOL &&
          get32(last + 12) == POOL && get32(last + 16) == POOL);
    to = reply_to(&from, last_uc);
    CHECK(to.sin_addr.s_addr == htonl(POOL) && to.sin_port == htons(68));
    req(&p, DHCPREQUEST, 1, 4, IP(192, 168, 4, 3));   /* wrong address: NAK, broadcast */
    end(&p);
    CHECK(reply_ok(last, run(&p, 2000), &p) == DHCPNAK && last_uc == 0);
    req(&p, DHCPINFORM, 2, 5, IP(192, 168, 4, 50));
    end(&p);
    CHECK(reply_ok(last, run(&p, 0), &p) == DHCPACK && last_uc == IP(192, 168, 4, 50) &&
          get32(last + 16) == 0 && get32(last + 12) == IP(192, 168, 4, 50));
    req(&p, DHCPINFORM, 2, 6, IP(10, 0, 0, 5));       /* not our subnet: broadcast */
    end(&p);
    CHECK(reply_ok(last, run(&p, 0), &p) == DHCPACK && last_uc == 0);
    req(&p, DHCPINFORM, 2, 7, IP(192, 168, 4, 255));
    end(&p);
    CHECK(reply_ok(last, run(&p, 0), &p) == DHCPACK && last_uc == 0);
    st.cfg.test_mode = 1;                             /* tests: always back to the sender */
    to = reply_to(&from, POOL);
    CHECK(to.sin_addr.s_addr == from.sin_addr.s_addr && to.sin_port == from.sin_port);
}

/* receive one datagram within wait_ms; *dst = the destination address it was sent to */
static ssize_t recv_dst(int s, unsigned char *b, size_t n, uint32_t *dst, int wait_ms)
{
    char cbuf[CMSG_SPACE(sizeof(struct in_pktinfo))];
    struct iovec iov = { b, n };
    struct msghdr m = { .msg_iov = &iov, .msg_iovlen = 1, .msg_control = cbuf,
                        .msg_controllen = sizeof cbuf };
    struct pollfd pc = { s, POLLIN, 0 };
    *dst = 0;
    if (poll(&pc, 1, wait_ms) != 1) return -1;
    ssize_t r = recvmsg(s, &m, MSG_DONTWAIT);
    for (struct cmsghdr *c = CMSG_FIRSTHDR(&m); r >= 0 && c; c = CMSG_NXTHDR(&m, c))
        if (c->cmsg_level == IPPROTO_IP && c->cmsg_type == IP_PKTINFO) {
            struct in_pktinfo pi;
            memcpy(&pi, CMSG_DATA(c), sizeof pi);
            *dst = ntohl(pi.ipi_addr.s_addr);
        }
    return r;
}

static ssize_t lo_exchange(int fd, int cl, const struct sockaddr_in *srv, const struct pkt *p,
                           unsigned char *r, size_t rn, uint32_t *dst)
{
    if (sendto(cl, p->b, p->n, 0, (const struct sockaddr *)srv, sizeof *srv) != (ssize_t)p->n)
        return -1;
    for (int i = 0; i < 40; i++) {
        struct pollfd ps = { fd, POLLIN, 0 };
        if (poll(&ps, 1, 50) == 1) dhcpd_handle(fd, 0);
        ssize_t got = recv_dst(cl, r, rn, dst, 50);
        if (got >= 0) return got;
    }
    return -1;
}

/* target mode on a real interface: "lo" + SO_BINDTODEVICE with a 127.0.0.0/24 pool.
 * Replies must be broadcast (SELECTING) or unicast to ciaddr (RENEWING); a 1500-byte
 * request is answered, a 2000-byte one is dropped whole (MSG_TRUNC) - parsed as cut at
 * 1500 it would look valid. 127.0.0.2: WSL2 sends UDP for 127.0.0.1 through Hyper-V. */
static void test_target_on_lo(void)
{
    int one = 1, cl = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in any = { .sin_family = AF_INET }, sa;
    socklen_t sl = sizeof sa;
    unsigned char r[1024], huge[2000];
    uint32_t dst;
    struct pkt p;
    CHECK(cl >= 0 && setsockopt(cl, IPPROTO_IP, IP_PKTINFO, &one, sizeof one) == 0 &&
          bind(cl, (struct sockaddr *)&any, sizeof any) == 0 &&
          getsockname(cl, (struct sockaddr *)&sa, &sl) == 0);
    struct dhcpd_cfg c = cfg(0, 4);
    snprintf(c.ifname, sizeof c.ifname, "lo");
    c.server_ip.s_addr = htonl(IP(127, 0, 0, 1));
    c.pool_first.s_addr = htonl(IP(127, 0, 0, 2));
    c.server_port = 0;
    c.client_port = ntohs(sa.sin_port);
    int fd = dhcpd_open(&c);
    if (fd < 0) {
        printf("unit: SO_BINDTODEVICE not permitted here, target mode on lo not checked\n");
        close(cl);
        return;
    }
    sl = sizeof sa;
    CHECK(getsockname(fd, (struct sockaddr *)&sa, &sl) == 0);
    sa.sin_addr.s_addr = htonl(IP(127, 0, 0, 2));

    req(&p, DHCPDISCOVER, 1, 0x100, 0);               /* client 1: 2000 bytes, no end option */
    memset(huge, 0, sizeof huge);
    memcpy(huge, p.b, p.n);
    req(&p, DHCPDISCOVER, 2, 0x200, 0);               /* client 2: exactly REQ_MAX bytes */
    p.n = REQ_MAX;
    p.b[REQ_MAX - 1] = 255;
    CHECK(sendto(cl, huge, sizeof huge, 0, (struct sockaddr *)&sa, sizeof sa) == (ssize_t)sizeof huge);
    ssize_t rn = lo_exchange(fd, cl, &sa, &p, r, sizeof r, &dst);
    CHECK(rn > 0 && reply_ok(r, (size_t)rn, &p) == DHCPOFFER && dst == INADDR_BROADCAST &&
          get32(r + 16) == IP(127, 0, 0, 2));
    dhcpd_handle(fd, 0);
    CHECK(recv_dst(cl, r, sizeof r, &dst, 300) < 0);  /* nothing for client 1 ... */
    CHECK(!find_mac(huge + 28) && st.pool[1].state == S_FREE);    /* ... and no state */

    req(&p, DHCPREQUEST, 2, 0x201, 0);                /* SELECTING: broadcast ACK */
    opt32(&p, 54, IP(127, 0, 0, 1));
    opt32(&p, 50, IP(127, 0, 0, 2));
    end(&p);
    rn = lo_exchange(fd, cl, &sa, &p, r, sizeof r, &dst);
    CHECK(rn > 0 && reply_ok(r, (size_t)rn, &p) == DHCPACK && dst == INADDR_BROADCAST);
    req(&p, DHCPREQUEST, 2, 0x202, IP(127, 0, 0, 2)); /* RENEWING: unicast to ciaddr */
    end(&p);
    rn = lo_exchange(fd, cl, &sa, &p, r, sizeof r, &dst);
    CHECK(rn > 0 && reply_ok(r, (size_t)rn, &p) == DHCPACK && dst == IP(127, 0, 0, 2));
    req(&p, DHCPREQUEST, 2, 0x203, IP(127, 0, 0, 3)); /* wrong address: NAK, broadcast */
    end(&p);
    rn = lo_exchange(fd, cl, &sa, &p, r, sizeof r, &dst);
    CHECK(rn > 0 && reply_ok(r, (size_t)rn, &p) == DHCPNAK && dst == INADDR_BROADCAST);
    dhcpd_close(fd);
    close(cl);
}

/* client id: DISCOVER (asking for want, if set) + REQUEST; the leased address, 0 = none */
static uint32_t lease_ip(unsigned id, uint32_t want, long now)
{
    struct pkt p;
    req(&p, DHCPDISCOVER, id, id, 0);
    if (want) opt32(&p, 50, want);
    end(&p);
    if (reply_ok(last, run(&p, now), &p) != DHCPOFFER) return 0;
    uint32_t yi = get32(last + 16);
    req(&p, DHCPREQUEST, id, id, 0);
    opt32(&p, 54, SRV);
    opt32(&p, 50, yi);
    end(&p);
    return reply_ok(last, run(&p, now), &p) == DHCPACK ? yi : 0;
}

static uint32_t lease(unsigned id, long now) { return lease_ip(id, 0, now); }

static void test_clock(void)
{
    struct dhcpd_cfg c = cfg(1, 1);
    struct pkt p;
    char j[512];
    /* the private clock: origin at the first reading, wrap-around, stale readings ignored
     * (not counted twice), a big step back restarts from there */
    CHECK(setup_cfg(&c) && clock_ms(5000) == 0 && clock_ms(6000) == 1000);
    CHECK(clock_ms(5500) == 1000 && clock_ms(6500) == 1500);
    CHECK(clock_ms(sub_ms(6500, STALE_MS - 1)) == 1500 && clock_ms(6600) == 1600);
    CHECK(clock_ms(sub_ms(6600, STALE_MS)) == 1600 && clock_ms(sub_ms(6700, STALE_MS)) == 1700);
    long w = sub_ms(LONG_MAX, 500);
    uint64_t base = clock_ms(w);
    CHECK(clock_ms(add_ms(w, 1000)) == base + 1000 && add_ms(w, 1000) < 0);

    /* a lease across the wrap of the caller's clock */
    long t0 = sub_ms(LONG_MAX, 1000), t1 = add_ms(t0, 2000), t2 = add_ms(t0, 3600 * 1000UL);
    CHECK(setup_cfg(&c) && t1 < 0 && sub_ms(t1, 2000) == t0);
    CHECK(lease(1, t0) == POOL);
    CHECK(dhcpd_leases_json(j, sizeof j, t1) > 2 && strstr(j, "\"expires_s\":3598}"));
    req(&p, DHCPDISCOVER, 2, 3, 0);
    end(&p);
    CHECK(run(&p, t1) == 0);                          /* the only address is leased */
    CHECK(dhcpd_leases_json(j, sizeof j, sub_ms(t2, 1)) > 2);     /* 1 ms left */
    CHECK(dhcpd_leases_json(j, sizeof j, t2) == 2);   /* ended, across the wrap */
    CHECK(reply_ok(last, run(&p, t2), &p) == DHCPOFFER && get32(last + 16) == POOL);

    /* 40 days of setup mode with hourly traffic, the caller's clock wrapping on day 10: an
     * address declined on day 0 stays usable and a lease that ended stays ended. (Comparing
     * raw readings, both came back after 24.8 days where long is 32 bits.) */
    c = cfg(1, 4);
    long now = sub_ms(LONG_MAX, 10 * DAY_MS);
    int bad = 0;
    CHECK(setup_cfg(&c) && lease(1, now) == POOL && lease(2, now) == POOL + 1);
    req(&p, DHCPDECLINE, 1, 9, 0);
    opt32(&p, 50, POOL);
    opt32(&p, 54, SRV);
    end(&p);
    CHECK(run(&p, now) == 0 && st.pool[0].state == S_DECLINED);
    for (int hour = 1; hour <= 40 * 24; hour++) {
        now = add_ms(now, 3600 * 1000UL);
        if (hour == 1) {                              /* client 3 (not on the declined .2) */
            bad += lease_ip(3, POOL + 2, now) != POOL + 2;
        } else {                                      /* ... renews every hour */
            req(&p, DHCPREQUEST, 3, (uint32_t)hour, POOL + 2);
            end(&p);
            bad += reply_ok(last, run(&p, now), &p) != DHCPACK;
        }
        bad += dhcpd_leases_json(j, sizeof j, now) < 2 || strstr(j, "00:00:02") != NULL ||
               !strstr(j, "\"ip\":\"192.168.4.4\",\"expires_s\":3600}");
        bad += !slot_free(&st.pool[0], clock_ms(now)) || st.pool[0].state != S_DECLINED;
    }
    CHECK(bad == 0);

    /* 30 days without a single call: exact where long is 64 bits; on the camera the step
     * looks like one back and counts as no time. Either way the clock runs on after it and
     * the lease ends within its own length. */
    c = cfg(1, 1);
    now = 1000;
    CHECK(setup_cfg(&c) && lease(1, now) == POOL);
    now = add_ms(now, 30 * DAY_MS);
    CHECK(dhcpd_leases_json(j, sizeof j, now) >= 2);
    for (int k = 0; k < 60; k++) dhcpd_leases_json(j, sizeof j, now = add_ms(now, 60000));
    CHECK(dhcpd_leases_json(j, sizeof j, now) == 2 && !strcmp(j, "[]"));
    CHECK(lease(2, now) == POOL);
}

/* 32 new leases at one instant: only a burst of log lines, then one per 6 s, and the
 * next line that gets through says how many were dropped */
static void test_log_limit(void)
{
    struct dhcpd_cfg c = cfg(1, 32);
    struct pkt p;
    CHECK(setup_cfg(&c));
    long before = nlogs;
    for (unsigned i = 1; i <= 32; i++) {
        req(&p, DHCPDISCOVER, i, i, 0);
        end(&p);
        CHECK(reply_ok(last, run(&p, 1000), &p) == DHCPOFFER);
        req(&p, DHCPREQUEST, i, i, 0);
        opt32(&p, 54, SRV);
        opt32(&p, 50, POOL + i - 1);
        end(&p);
        CHECK(reply_ok(last, run(&p, 1000), &p) == DHCPACK);
    }
    CHECK(nlogs - before == LOG_BURST);
    req(&p, DHCPRELEASE, 1, 1, POOL);                 /* 5.999 s later: still dropped */
    opt32(&p, 54, SRV);
    end(&p);
    CHECK(run(&p, 1000 + LOG_EVERY_MS - 1) == 0 && nlogs - before == LOG_BURST);
    req(&p, DHCPRELEASE, 2, 2, POOL + 1);             /* 6 s: one line, with the count */
    opt32(&p, 54, SRV);
    end(&p);
    CHECK(run(&p, 1000 + LOG_EVERY_MS) == 0 && nlogs - before == LOG_BURST + 1);
    CHECK(strstr(last_log, "released by 02:00:5e:00:00:02 (23 lines dropped)") != NULL);
    req(&p, DHCPRELEASE, 3, 3, POOL + 2);             /* idle for long: a full burst again */
    opt32(&p, 54, SRV);
    end(&p);
    CHECK(run(&p, 1000 + 3600000L) == 0 && nlogs - before == LOG_BURST + 2 &&
          !strstr(last_log, "dropped"));
}

static int count_char(const char *s, char c)
{
    int k = 0;
    for (; *s; s++) k += *s == c;
    return k;
}

static void test_json(void)
{
    struct dhcpd_cfg c = cfg(1, 32);
    struct pkt p;
    char full[4096];
    CHECK(setup_cfg(&c) && dhcpd_leases_json(full, sizeof full, 0) == 2 && !strcmp(full, "[]"));
    for (unsigned i = 1; i <= 32; i++) {              /* fill the pool */
        req(&p, DHCPDISCOVER, i, i, 0);
        end(&p);
        CHECK(reply_ok(last, run(&p, 0), &p) == DHCPOFFER);
        uint32_t yi = get32(last + 16);
        req(&p, DHCPREQUEST, i, i, 0);
        opt32(&p, 54, SRV);
        opt32(&p, 50, yi);
        end(&p);
        CHECK(reply_ok(last, run(&p, 0), &p) == DHCPACK);
        if (i == 1)
            CHECK(dhcpd_leases_json(full, sizeof full, 1500) > 0 && !strcmp(full,
                  "[{\"mac\":\"02:00:5e:00:00:01\",\"ip\":\"192.168.4.2\",\"expires_s\":3598}]"));
    }
    req(&p, DHCPDISCOVER, 33, 33, 0);                 /* 33rd client: pool exhausted */
    end(&p);
    CHECK(run(&p, 0) == 0);
    int len = dhcpd_leases_json(full, sizeof full, 0);
    CHECK(len > 0 && (size_t)len == strlen(full) && count_char(full, '{') == 32 &&
          strstr(full, "\"ip\":\"192.168.4.33\""));
    /* every buffer size, as an exact-size heap block: valid JSON holding as many whole
     * entries as fit (a prefix of the full list) */
    int bad = 0;
    for (size_t n = 0; n <= (size_t)len + 1; n++) {
        char *b = malloc(n ? n : 1);
        if (!b) abort();
        int r = dhcpd_leases_json(b, n, 0);
        if (n < 3) {
            bad += r != -1 || (n > 0 && b[0] != 0);
        } else if (r < 2 || (size_t)r >= n || b[r] != 0 || b[r - 1] != ']' ||
                   strncmp(b, full, (size_t)r - 1) || (r != len && r != 2 && full[r - 1] != ',')) {
            bad++;
        } else if (r != len) {                        /* the next entry must not have fitted */
            const char *nx = strchr(full + r - 1, '}');
            size_t e = nx ? (size_t)(nx - (full + r - 1)) + 1 : 0;
            bad += !nx || (size_t)r + e + 1 <= n;
        }
        free(b);
    }
    CHECK(bad == 0);
    CHECK(dhcpd_leases_json(NULL, 100, 0) == -1);
}

static void test_parser(void)
{
    struct req r;
    struct pkt p;
    req(&p, DHCPDISCOVER, 1, 1, 0);                   /* ends exactly at the datagram end */
    CHECK(parse_options(p.b, p.n, &r) && r.type == DHCPDISCOVER && !r.prl);
    opt(&p, 55, 3, "\x01\x03\x06");
    CHECK(parse_options(p.b, p.n, &r) && r.prl == p.b + p.n - 3 && r.prl_len == 3);
    CHECK(!parse_options(p.b, p.n - 1, &r));          /* last option cut short */
    p.b[p.n++] = 12;                                  /* a code without its length */
    CHECK(!parse_options(p.b, p.n, &r));
    req(&p, -1, 1, 1, 0);                             /* pads only: no message type */
    p.n += 100;
    CHECK(!parse_options(p.b, p.n, &r));
    req(&p, -1, 1, 1, 0);
    opt(&p, 53, 2, "\x01\x01");
    CHECK(!parse_options(p.b, p.n, &r));
    req(&p, 0, 1, 1, 0);                              /* type 0 */
    CHECK(!parse_options(p.b, p.n, &r));
    req(&p, DHCPDISCOVER, 1, 1, 0);
    opt(&p, 50, 3, "abc");
    CHECK(!parse_options(p.b, p.n, &r));
    req(&p, DHCPDISCOVER, 1, 1, 0);
    opt(&p, 54, 5, "abcde");
    CHECK(!parse_options(p.b, p.n, &r));
    req(&p, DHCPREQUEST, 1, 1, 0);                    /* repeated options: the first counts */
    opt(&p, 53, 1, "\x07");
    opt32(&p, 50, POOL);
    opt32(&p, 50, 0x01020304);
    opt32(&p, 54, SRV);
    opt(&p, 54, 2, "xx");                             /* even a malformed repeat */
    CHECK(parse_options(p.b, p.n, &r) && r.type == DHCPREQUEST && r.ip == POOL && r.sid == SRV);
    req(&p, DHCPDISCOVER, 1, 1, 0);
    opt(&p, 55, 0, "");
    opt(&p, 55, 2, "\x01\x03");
    CHECK(parse_options(p.b, p.n, &r) && r.prl && r.prl_len == 0);
    req(&p, -1, 1, 1, 0);                             /* after the end option: ignored */
    end(&p);
    opt(&p, 53, 1, "\x01");
    CHECK(!parse_options(p.b, p.n, &r));
    req(&p, DHCPDISCOVER, 1, 1, 0);                   /* overload: sname/file not parsed */
    opt(&p, 52, 1, "\x03");
    memcpy(p.b + 108, "\x35\x01\x03\xff", 4);
    end(&p);
    CHECK(parse_options(p.b, p.n, &r) && r.type == DHCPDISCOVER);

    /* every truncation of a full request, as exact-size copies */
    int bad = 0;
    struct dhcpd_cfg c = cfg(1, 8);
    CHECK(setup_cfg(&c));
    req(&p, DHCPDISCOVER, 1, 1, 0);
    opt32(&p, 50, POOL);
    opt(&p, 55, 5, "\x01\x03\x06\x0f\x72");
    opt(&p, 12, 5, "phone");
    end(&p);
    for (size_t n = 0; n <= p.n; n++) {
        size_t len = run_n(&p, n, 0);
        /* answered only once the whole of option 53 is there, and then well-formed */
        bad += n < DHCP_OPTS + 3 ? len != 0 : (len && reply_ok(last, len, &p) != DHCPOFFER);
    }
    CHECK(bad == 0);
}

/* xorshift32: deterministic, seedable */
static uint32_t rs = 0x2545f491;
static uint32_t rnd(void)
{
    rs ^= rs << 13;
    rs ^= rs >> 17;
    rs ^= rs << 5;
    return rs;
}

static void fuzz(long iters)
{
    static const int types[16] = { 1, 1, 1, 3, 3, 3, 3, 4, 7, 8, 2, 5, 6, 0, 99, -1 };
    struct dhcpd_cfg c = cfg(0, 6);
    long now = sub_ms(LONG_MAX, 40UL * 3600 * 1000);  /* the clock wraps during the run */
    long replies = 0, bad_reply = 0, bad_table = 0, bad_json = 0, seen[9] = { 0 };
    CHECK(setup_cfg(&c));
    for (long it = 0; it < iters; it++) {
        struct pkt p;
        uint32_t some_ip = rnd() % 5 ? POOL + rnd() % 8 : rnd();
        req(&p, types[rnd() % 16], rnd() % 12 + 1, rnd(), rnd() % 3 ? 0 : some_ip);
        if (rnd() % 2) opt32(&p, 50, rnd() % 5 ? POOL + rnd() % 8 : rnd());
        if (rnd() % 2) opt32(&p, 54, rnd() % 5 ? SRV : rnd());
        if (rnd() % 2) {
            unsigned char l[40];
            size_t k = rnd() % sizeof l;
            for (size_t j = 0; j < k; j++) l[j] = (unsigned char)(rnd() % 4 ? rnd() % 130 : rnd());
            opt(&p, 55, k, l);
        }
        if (rnd() % 4 == 0) {                         /* any option, any content */
            unsigned char v[24];
            size_t k = rnd() % sizeof v;
            for (size_t j = 0; j < k; j++) v[j] = (unsigned char)rnd();
            opt(&p, rnd() % 254 + 1, k, v);
        }
        if (rnd() % 8) end(&p);
        int muts = rnd() % 3 ? 0 : (int)(rnd() % 8) + 1;
        for (int k = 0; k < muts; k++) {
            switch (rnd() % 7) {
            case 0: if (p.n) p.b[rnd() % p.n] ^= (unsigned char)(1u << (rnd() % 8)); break;
            case 1: if (p.n > DHCP_OPTS) p.b[DHCP_OPTS + rnd() % (p.n - DHCP_OPTS)] = (unsigned char)rnd(); break;
            case 2: p.n = rnd() % (p.n + 1); break;
            case 3: for (size_t add = rnd() % 64; add-- && p.n < sizeof p.b;) p.b[p.n++] = (unsigned char)rnd(); break;
            case 4: p.b[rnd() % 4] = (unsigned char)rnd(); break;
            case 5:
                p.n = rnd() % (sizeof p.b + 1);
                for (size_t j = 0; j < p.n; j++) p.b[j] = (unsigned char)rnd();
                break;
            case 6:
                if (p.n > DHCP_OPTS + 1)
                    p.b[DHCP_OPTS + 1 + rnd() % (p.n - DHCP_OPTS - 1)] = (unsigned char)(rnd() % 2 ? 255 : rnd() % 8);
                break;
            }
        }
        size_t n = run(&p, now);
        if (n) {
            int t = reply_ok(last, n, &p);
            replies++;
            if (t) seen[t]++;
            else bad_reply++;
        }
        bad_table += !table_ok();
        if (it % 997 == 0) {                          /* JSON with whatever the table holds */
            size_t sz = rnd() % 300;
            char *b = malloc(sz ? sz : 1);
            if (!b) abort();
            int r = dhcpd_leases_json(b, sz, now);
            bad_json += sz < 3 ? r != -1 : (r < 2 || (size_t)r >= sz || b[0] != '[' ||
                                            b[r - 1] != ']' || b[r] != 0);
            free(b);
        }
        now = add_ms(now, rnd() % 64 ? rnd() % 3000 : rnd() % 4000000);
    }
    CHECK(bad_reply == 0);
    CHECK(bad_table == 0);
    CHECK(bad_json == 0);
    CHECK(seen[DHCPOFFER] > 0 && seen[DHCPACK] > 0 && seen[DHCPNAK] > 0);
    printf("unit fuzz: %ld packets, %ld replies (%ld OFFER, %ld ACK, %ld NAK), %ld log lines\n",
           iters, replies, seen[DHCPOFFER], seen[DHCPACK], seen[DHCPNAK], nlogs);
}

int main(int argc, char **argv)
{
    long iters = argc > 1 ? atol(argv[1]) : 300000;
    last = malloc(REPLY_MAX);
    if (!last) return 2;
    test_config();
    test_socket();
    test_routing();
    test_target_on_lo();
    test_clock();
    test_json();
    test_log_limit();
    test_parser();
    fuzz(iters);
    free(last);
    printf("unit: %d passed, %d failed\n", passed, failed);
    return failed ? 1 : 0;
}
