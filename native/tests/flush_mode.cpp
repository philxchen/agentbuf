// Fault injection for test_agentbuf_native.py. Only load in a disposable subprocess.
#include <cstdint>

#if defined(__x86_64__)
#include <xmmintrin.h>
#endif

extern "C" int enable_flush(int input) {
#if defined(__aarch64__)
    // ARM64's FZ bit covers both input and output with default IEEE handling.
    (void)input;
    std::uint64_t control;
    asm volatile("mrs %0, fpcr" : "=r"(control));
    control |= 1ull << 24;
    asm volatile("msr fpcr, %0\nisb" : : "r"(control));
    asm volatile("mrs %0, fpcr" : "=r"(control));
    return (control >> 24) & 1;
#elif defined(__x86_64__)
    // Test DAZ and FTZ independently.
    const unsigned mask = input ? (1u << 6) : (1u << 15);
    _mm_setcsr(_mm_getcsr() | mask);
    return (_mm_getcsr() & mask) != 0;
#else
#error "No flush-mode test for this architecture"
#endif
}
