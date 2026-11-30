#!/bin/bash
# SPDX-License-Identifier: MIT
# The vf settings as this web stack knows them, generated from the one place where they are defined: the VF_KEYS
# X-macro of sdimage/vf/include/vf_ctl.h (compiled, not parsed).
#     gen_vf_rules.sh h    > sdimage/onvif/vf_rules.h     (part of onvifd-nonvendor-api.diff)
#     gen_vf_rules.sh json > webapp/vf_schema.json        (PC companion gateway)
# build_and_test.sh compares both with what it generates and says so when vf_ctl.h has moved on.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
INC=${VF_INCLUDE:-$HERE/../../sdimage/vf/include}
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
cat > "$T/gen.c" <<'EOC'
#define _GNU_SOURCE
#include "vf_ctl.h"
static void js(const char *s) {
    putchar('"');
    for (; *s; s++) { if (*s == '"' || *s == '\\') putchar('\\'); putchar(*s); }
    putchar('"');
}
int main(int argc, char **argv) {
    int json = argc > 1 && !strcmp(argv[1], "json");
    if (json) printf("[\n");
    else printf("/* generated from sdimage/vf/include/vf_ctl.h (VF_KEYS) by webapp/on_camera/gen_vf_rules.sh - do not edit */\n"
                "#pragma once\n"
                "/* type: i(nt) b(ool) e(num) s(tring of [A-Za-z0-9 ._:#()-]); lo..hi: range, for s its length; expert: 1 = VF_KF_EXPERT */\n"
                "struct vf_rule { const char *key; char type; long lo, hi; const char *def, *choices; unsigned char expert; };\n"
                "static const struct vf_rule VF_RULES[] = {\n");
    for (int i = 0; i < VF_NKEYS; i++) {
        const struct vf_key *k = &vf_keys[i];
        char t = k->type == VF_KT_INT ? 'i' : k->type == VF_KT_BOOL ? 'b' : k->type == VF_KT_ENUM ? 'e' : 's';
        if (json) {
            printf(" {\"key\":\"%s\",\"owner\":\"%s\",\"type\":\"%s\",\"min\":%ld,\"max\":%ld,\"default\":", k->name, k->owner,
                   t == 'i' ? "int" : t == 'b' ? "bool" : t == 'e' ? "enum" : "str", k->min, k->max);
            js(k->def);
            printf(",\"live\":%s,\"expert\":%s,\"later\":%s,\"choices\":", k->flags & VF_KF_LIVE ? "true" : "false",
                   k->flags & VF_KF_EXPERT ? "true" : "false", k->flags & VF_KF_LATER ? "true" : "false");
            if (!k->choices) printf("[]");
            else {
                printf("[\"");
                for (const char *c = k->choices; *c; c++) { if (*c == '|') printf("\",\""); else putchar(*c); }
                printf("\"]");
            }
            printf(",\"help\":");
            js(k->help);
            printf("}%s\n", i + 1 < VF_NKEYS ? "," : "");
        } else {
            printf("    { \"%s\", '%c', %ld, %ld, \"%s\", ", k->name, t, k->min, k->max, k->def);
            if (k->choices) printf("\"%s\", %d },\n", k->choices, (k->flags & VF_KF_EXPERT) ? 1 : 0);
            else printf("NULL, %d },\n", (k->flags & VF_KF_EXPERT) ? 1 : 0);
        }
    }
    printf(json ? "]\n" : "};\n");
    return 0;
}
EOC
gcc -std=gnu11 -O0 -w -I"$INC" -o "$T/gen" "$T/gen.c"
"$T/gen" "${1:-h}"
