/*
 * Harness for onvifd's SSH public-key parser (ssh_key_parse) and the authorized_keys listing
 * (ssh_keys_list): onvifd.c is compiled into this program with its main() renamed, so the very
 * same static functions run here (natively, under ASan + UBSan) as on the camera.
 *
 * stdin: one request per line, "<mode> <hex of the input>", mode S = strict (add_key / restore
 *        rules), L = lenient (what the listing shows), F = the whole input is an authorized_keys
 *        file: list it like GET /api/ssh does.
 * stdout, one line per request (tab-separated):
 *   S/L: OK <type> <fingerprint> <bits> <options 0|1> <hex of the normalized line>  |  ERR <message>
 *   F:   N <count> then one "K <type> <fingerprint> <bits> <options>" line per listed key (max 16)
 */
#define main onvifd_main
#include "../../onvifd.c"
#undef main

static int unhex(const char *s, char *out, size_t n) {
    size_t o = 0;
    for (; s[0] && s[1] && s[0] != '\n'; s += 2) {
        unsigned v;
        if (o + 1 >= n || sscanf(s, "%2x", &v) != 1) return -1;
        out[o++] = (char)v;
    }
    out[o] = 0;
    return (int)o;
}

int main(void) {
    static char req[70000], in[35000];
    setvbuf(stdout, NULL, _IOLBF, 0);
    while (fgets(req, sizeof req, stdin)) {
        char mode = req[0];
        int len = req[1] == ' ' ? unhex(req + 2, in, sizeof in) : -1;
        if (len < 0) { printf("ERR bad request\n"); continue; }
        if (mode == 'F') {                       /* NUL bytes included: the file is read byte for byte */
            struct ssh_key keys[16];
            int n = ssh_keys_list(in, (size_t)len, keys, 16);
            printf("N\t%d\n", n);
            for (int i = 0; i < n && i < 16; i++)
                printf("K\t%s\t%s\t%d\t%d\n", keys[i].type, keys[i].fp, keys[i].bits, keys[i].options);
            continue;
        }
        struct ssh_key k;
        char norm[SSH_LINE_MAX + 1] = "", err[300];
        if (ssh_key_parse(in, mode == 'S', &k, norm, sizeof norm, err, sizeof err) == 0) {
            printf("OK\t%s\t%s\t%d\t%d\t", k.type, k.fp, k.bits, k.options);
            for (const unsigned char *p = (const unsigned char *)norm; *p; p++) printf("%02x", *p);
            printf("\n");
        } else {
            printf("ERR\t%s\n", err);
        }
    }
    return 0;
}
