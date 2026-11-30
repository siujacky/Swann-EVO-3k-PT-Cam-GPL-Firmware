/* SPDX-License-Identifier: MIT
 * LD_PRELOAD probe: at load time, for every symbol name listed in $PROBE_SYMS, ask the running
 * dynamic loader where it binds (dlsym(RTLD_DEFAULT): the main program's global scope, then dladdr)
 * and write "name module" lines to $PROBE_OUT, after a first line "program <argv[0]>". Then it
 * removes PROBE_SYMS / PROBE_OUT from the environment, so that children of the program (e.g. a
 * popen()ed shell, which inherits LD_PRELOAD) do not overwrite the result, and the program continues
 * normally. Exports nothing (built with -fvisibility=hidden). */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

__attribute__((constructor)) static void probe(void)
{
	const char *list = getenv("PROBE_SYMS"), *out = getenv("PROBE_OUT");
	char line[512];
	FILE *in, *o;

	if (!list || !out)
		return;
	in = fopen(list, "r");
	o = fopen(out, "w");
	unsetenv("PROBE_SYMS");
	unsetenv("PROBE_OUT");
	if (!in || !o) {
		if (in)
			fclose(in);
		if (o)
			fclose(o);
		return;
	}
	/* (program_invocation_name is set only later, by __uClibc_main) */
	char cmd[256] = "";
	FILE *c = fopen("/proc/self/cmdline", "r");
	if (c) {
		size_t k = fread(cmd, 1, sizeof cmd - 1, c);
		cmd[k] = 0;
		fclose(c);
	}
	fprintf(o, "program %s\n", cmd);
	while (fgets(line, sizeof line, in)) {
		void *p;
		Dl_info di;
		const char *mod = "(not found)";

		line[strcspn(line, "\r\n")] = 0;
		if (!line[0])
			continue;
		p = dlsym(RTLD_DEFAULT, line);
		if (p) {
			memset(&di, 0, sizeof di);
			mod = (dladdr(p, &di) && di.dli_fname && di.dli_fname[0]) ? di.dli_fname : "(no module)";
		}
		fprintf(o, "%s %s\n", line, mod);
	}
	fclose(in);
	fclose(o);
}
