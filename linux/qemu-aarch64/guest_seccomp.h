#ifndef GUEST_SECCOMP_H
#define GUEST_SECCOMP_H
#include "qemu/osdep.h"
#include "qemu.h"

#ifdef TARGET_AARCH64
/* Install a classic-BPF seccomp filter for the emulated process. Returns 0 or -TARGET_errno. */
int guest_seccomp_install(abi_ulong fprog_ptr);
/* Evaluate the installed filter for one system call. Returns 0 to allow, 1 if a signal was queued,
   or a negative guest errno when the filter asks to fail the call with an errno. */
int guest_seccomp_check(CPUArchState *env, int num, abi_long *args, int *err_out);
bool guest_seccomp_active(void);
#else
static inline int guest_seccomp_install(abi_ulong p) { return -TARGET_EINVAL; }
static inline int guest_seccomp_check(CPUArchState *env, int num, abi_long *args, int *e) { return 0; }
static inline bool guest_seccomp_active(void) { return false; }
#endif
#endif
