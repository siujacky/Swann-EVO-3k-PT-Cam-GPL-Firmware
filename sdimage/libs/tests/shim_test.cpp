// SPDX-License-Identifier: MIT
// Behaviour test for the libstdc++.so.6 shim. Compiled with the toolchain's g++ like the vendor
// app's C++ parts: exceptions on (so `new T[n]` checks n and calls __cxa_throw_bad_array_new_length),
// no sized deallocation (-fno-sized-deallocation), and no landing pads (destructors call nothing that
// may throw; output is printed by a C-style destructor function). GCC 12's <iostream> still puts a
// static std::ios_base::Init object into this file. Its libstdc++ imports are then the same six
// symbols with the same versions as the vendor app's; run_tests.sh checks that with readelf.
// Run against the stock libstdc++ and against the shim, output and exit status must be identical:
//   shim_test            static init/destructors (__aeabi_atexit order), new[]/delete[]
//   shim_test overflow   new int[n] with n * sizeof(int) too large -> __cxa_throw_bad_array_new_length -> SIGABRT
//   shim_test negative   new int[n] with n < 0 -> __cxa_throw_bad_array_new_length -> SIGABRT
//   shim_test oom        operator new[](SIZE_MAX) -> allocation failure -> SIGABRT
#include <iostream>   // the static std::ios_base::Init object (constructor + __aeabi_atexit)
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <new>

static int order[8], norder;
static int sums[8];

struct Tracer {
    int id;
    int *arr;
    explicit Tracer(int i) : id(i), arr(new int[16]) {
        for (int k = 0; k < 16; k++) arr[k] = k * k * i;
        std::printf("ctor %d\n", id);
    }
    ~Tracer() {                       // noexcept: no calls that may throw
        int s = 0;
        for (int k = 0; k < 16; k++) s += arr[k];
        delete[] arr;
        if (norder < 8) { sums[norder] = s; order[norder++] = id; }
    }
};

// static objects with destructors: registered with __aeabi_atexit, run in reverse order at exit
static Tracer first(1);
static Tracer second(2);

// runs after exit() has run the __cxa_atexit list (static destructors)
__attribute__((destructor)) static void report(void) {
    std::printf("destructors ran: %d:", norder);
    for (int k = 0; k < norder; k++) std::printf(" %d(sum %d)", order[k], sums[k]);
    std::printf("\n");
    std::fflush(stdout);
}

struct Cookie {        // non-trivial destructor: new[] stores the element count in front of the array
    int v;
    Cookie() : v(7) {}
    ~Cookie() { v = 0; }
};

static volatile int count;

int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "normal";
    std::setvbuf(stdout, nullptr, _IOLBF, 0);
    if (!std::strcmp(mode, "overflow") || !std::strcmp(mode, "negative")) {
        count = mode[0] == 'o' ? 0x7fffffff : -5;
        std::printf("%s: new int[%d]\n", mode, count);
        // GCC checks n for element types without a destructor (as at the app's 10 call sites) and
        // calls __cxa_throw_bad_array_new_length when n < 0 or n * sizeof(T) does not fit
        int *p = new int[count];
        std::printf("not reached %d\n", p[0]);
        return 1;
    }
    if (!std::strcmp(mode, "oom")) {
        std::printf("oom: operator new[](SIZE_MAX)\n");
        void *p = operator new[]((size_t)SIZE_MAX);
        std::printf("not reached %d\n", p != nullptr);
        return 1;
    }
    unsigned h = 2166136261u;
    for (int round = 1; round <= 200; round++) {
        count = round;
        size_t n = (size_t)round * 13;
        unsigned char *b = new unsigned char[n];
        std::memset(b, round & 0xff, n);
        h = (h ^ b[n - 1]) * 16777619u;
        delete[] b;
        Cookie *c = new Cookie[count];
        h = (h ^ (unsigned)c[count - 1].v) * 16777619u;
        delete[] c;
    }
    unsigned char *z = new unsigned char[0];   // zero-length array: a unique non-null pointer
    std::printf("new[]/delete[] rounds hash %08x zero-length %d\n", h, z != nullptr);
    delete[] z;
    delete[] static_cast<int *>(nullptr);   // no-op
    std::printf("main done\n");
    return 0;
}
