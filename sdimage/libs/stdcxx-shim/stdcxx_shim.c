/*
 * SPDX-License-Identifier: MIT
 *
 * libstdc++.so.6 replacement ("shim") for the vendor camera app /mnt/app/swann_2505ac.
 *
 * The app is mostly C. From the C++ runtime it imports exactly these six symbols
 * (readelf --dyn-syms / -V on the stock binary; tests/abi_compare.py re-checks it):
 *
 *   _ZNSt8ios_base4InitC1Ev            std::ios_base::Init::Init()      GLIBCXX_3.4
 *   _ZNSt8ios_base4InitD1Ev            std::ios_base::Init::~Init()     GLIBCXX_3.4
 *   _Znaj                              operator new[](unsigned int)     GLIBCXX_3.4
 *   _ZdaPv                             operator delete[](void*)         GLIBCXX_3.4
 *   __cxa_throw_bad_array_new_length                                    CXXABI_1.3.8
 *   __aeabi_atexit                                                      CXXABI_ARM_1.3.3
 *
 * The exports and their version nodes are fixed by stdcxx_shim.map. The only dependency is
 * the C library (libc.so.0, uClibc-ng): malloc, free, abort, write, __cxa_atexit.
 *
 * Behaviour compared with GCC 12's libstdc++:
 *  - Init()/~Init(): libstdc++ constructs (and at exit flushes) std::cout, std::cin & co.
 *    The app imports none of those stream objects, so nothing can use them: the shim does
 *    nothing. Like every constructor/destructor in the ARM C++ ABI they return `this`.
 *  - new[]: malloc(n), n == 0 -> 1. The app exports its own malloc (jemalloc); the dynamic
 *    loader binds the shim's malloc to it exactly as it binds libstdc++'s.
 *    Out of memory: libstdc++ would call the new-handler (the app cannot install one: it does
 *    not import std::set_new_handler) and then throw std::bad_alloc. The app has no C++
 *    exception support (no personality routine, no __cxa_begin_catch imported), so the throw
 *    ends in std::terminate() -> abort(). The shim writes one line to stderr and calls abort():
 *    the same end (SIGABRT), without the C++ unwinding.
 *  - delete[]: free(p) (free(NULL) is a no-op, as delete[] of a null pointer).
 *  - __cxa_throw_bad_array_new_length (called by `new T[n]` when n * sizeof(T) overflows):
 *    libstdc++ throws std::bad_array_new_length -> terminate -> abort; the shim: message + abort.
 *  - __aeabi_atexit(object, destructor, dso_handle) = __cxa_atexit(destructor, object,
 *    dso_handle): the same code as libstdc++ (ARM EABI argument order).
 *  - Not done at load time (libstdc++ does these in its own initialisers): the emergency pool for
 *    exception objects (a malloc through the app's allocator) and the locale/iostream set-up.
 */
#include <stddef.h>
#include <stdlib.h>
#include <unistd.h>

/* in uClibc-ng's libc.so.0 (UCLIBC_DYNAMIC_ATEXIT); declared in no public header */
extern int __cxa_atexit(void (*func)(void *), void *arg, void *dso_handle);

#define EXPORT __attribute__((visibility("default")))

static void __attribute__((noreturn)) die(const char *msg, size_t len)
{
	(void)!write(2, msg, len);
	abort();
}
#define DIE(s) die(s, sizeof(s) - 1)

/* std::ios_base::Init::Init() */
EXPORT void *_ZNSt8ios_base4InitC1Ev(void *self)
{
	return self;
}

/* std::ios_base::Init::~Init() */
EXPORT void *_ZNSt8ios_base4InitD1Ev(void *self)
{
	return self;
}

/* operator new[](unsigned int) */
EXPORT void *_Znaj(size_t size)
{
	void *p = malloc(size ? size : 1);
	if (!p)
		DIE("libstdc++ shim: operator new[] failed (std::bad_alloc), aborting\n");
	return p;
}

/* operator delete[](void*) */
EXPORT void _ZdaPv(void *p)
{
	free(p);
}

EXPORT void __attribute__((noreturn)) __cxa_throw_bad_array_new_length(void)
{
	DIE("libstdc++ shim: array new length overflow (std::bad_array_new_length), aborting\n");
}

EXPORT int __aeabi_atexit(void *object, void (*destructor)(void *), void *dso_handle)
{
	return __cxa_atexit(destructor, object, dso_handle);
}
