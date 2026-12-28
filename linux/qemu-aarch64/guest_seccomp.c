/* Minimal seccomp-bpf emulator for the linux-user aarch64 target.
 * The native arm64 runner (aemu64) installs a classic BPF filter and expects
 * SECCOMP_RET_TRAP syscalls to arrive in its SIGSYS handler; QEMU normally
 * rejects PR_SET_SECCOMP. Only the BPF instructions that occur in seccomp
 * filters are interpreted (loads from struct seccomp_data, jumps, ALU, RET).
 */
#include "qemu/osdep.h"
#include "qemu.h"
#include "user-internals.h"
#include "cpu.h"
#include "signal-common.h"
#include "guest_seccomp.h"

#ifdef TARGET_AARCH64

#define SECCOMP_MAX_INSNS 4096
#define SECCOMP_RET_KILL_PROCESS 0x80000000u
#define SECCOMP_RET_KILL_THREAD  0x00000000u
#define SECCOMP_RET_TRAP          0x00030000u
#define SECCOMP_RET_ERRNO         0x00050000u
#define SECCOMP_RET_TRACE         0x7ff00000u
#define SECCOMP_RET_LOG           0x7ffc0000u
#define SECCOMP_RET_ALLOW         0x7fff0000u
#define SECCOMP_RET_ACTION_FULL   0xffff0000u

#ifndef AUDIT_ARCH_AARCH64
#define AUDIT_ARCH_AARCH64 0xC00000B7u
#endif

struct sbpf {
    uint16_t code;
    uint8_t jt;
    uint8_t jf;
    uint32_t k;
};

struct seccomp_data {
    int32_t nr;
    uint32_t arch;
    uint64_t instruction_pointer;
    uint64_t args[6];
};

static struct sbpf g_filter[SECCOMP_MAX_INSNS];
static int g_ninsn;
static bool g_active;

bool guest_seccomp_active(void) { return g_active; }

int guest_seccomp_install(abi_ulong fprog_ptr)
{
    uint16_t len = 0;

    if (!fprog_ptr) return -TARGET_EFAULT;
    if (get_user_u16(len, fprog_ptr) != 0) return -TARGET_EFAULT;
    if (len == 0 || len > SECCOMP_MAX_INSNS) return -TARGET_EINVAL;
    abi_ulong fptr = 0;
    if (get_user_u64(fptr, fprog_ptr + 8) != 0) return -TARGET_EFAULT;
    if (!fptr) return -TARGET_EFAULT;
    size_t bytes = (size_t)len * sizeof(struct sbpf);
    void *p = lock_user(VERIFY_READ, fptr, bytes, 1);
    if (!p) return -TARGET_EFAULT;
    memcpy(g_filter, p, bytes);
    unlock_user(p, fptr, 0);
    g_ninsn = len;
    g_active = true;
    return 0;
}

static uint32_t load_word(const struct seccomp_data *d, uint32_t off)
{
    const uint8_t *b = (const uint8_t *)d;
    uint32_t v;
    if ((off & 3) || off > 60) return 0;
    memcpy(&v, b + off, 4);
    return v;
}

static uint32_t eval_bpf(const struct seccomp_data *d)
{
    uint32_t A = 0, X = 0;
    uint32_t mem[16];
    int pc = 0;
    memset(mem, 0, sizeof mem);

    for (int steps = 0; steps < SECCOMP_MAX_INSNS && pc < g_ninsn; steps++) {
        struct sbpf ins = g_filter[pc++];
        uint16_t cls = ins.code & 0x07;
        switch (cls) {
        case 0x00: /* LD */
            switch (ins.code) {
            case 0x20: A = load_word(d, ins.k); break;          /* LD W ABS */
            case 0x00: A = ins.k; break;                        /* LD W IMM */
            case 0x60: A = mem[(ins.k >> 2) & 15]; break;       /* LD W MEM */
            case 0x80: A = (uint32_t)(sizeof(struct seccomp_data)); break; /* LEN */
            default: return 0; /* unsupported: fail closed? allow is safer for boot */
            }
            break;
        case 0x01: /* LDX */
            switch (ins.code) {
            case 0x01: X = ins.k; break;                        /* LDX W IMM */
            case 0x61: X = mem[(ins.k >> 2) & 15]; break;       /* LDX W MEM */
            case 0x81: X = (uint32_t)(sizeof(struct seccomp_data)); break;
            default: return 0;
            }
            break;
        case 0x02: /* ST */ mem[(ins.k >> 2) & 15] = A; break;
        case 0x03: /* STX */ mem[(ins.k >> 2) & 15] = X; break;
        case 0x04: { /* ALU */
            uint32_t v = (ins.code & 0x08) ? X : ins.k;
            switch (ins.code & 0xf0) {
            case 0x00: A += v; break;
            case 0x10: A -= v; break;
            case 0x20: A *= v; break;
            case 0x30: A = v ? A / v : 0; break;
            case 0x40: A |= v; break;
            case 0x50: A &= v; break;
            case 0x60: A <<= (v & 31); break;
            case 0x70: A >>= (v & 31); break;
            case 0x80: A = (uint32_t)(-(int32_t)A); break;
            case 0x90: A = v ? A % v : A; break;
            case 0xa0: A ^= v; break;
            default: return 0;
            }
            break;
        }
        case 0x05: { /* JMP */
            bool take = false;
            uint32_t k = ins.k;
            if ((ins.code & 0xf0) == 0x00) { /* JA */
                pc += (int)ins.k;
                break;
            }
            uint32_t x = (ins.code & 0x08) ? X : k;
            switch (ins.code & 0xf0) {
            case 0x10: take = (A == x); break;
            case 0x20: take = (A > x); break;
            case 0x30: take = (A >= x); break;
            case 0x40: take = ((A & x) != 0); break;
            default: return 0;
            }
            pc += take ? ins.jt : ins.jf;
            break;
        }
        case 0x06: /* RET */
            return (ins.code & 0x18) ? A : ins.k;
        case 0x07: /* MISC */
            if (ins.code == 0x07) X = A;       /* TAX */
            else if (ins.code == 0x87) A = X;  /* TXA */
            else return 0;
            break;
        default: return 0;
        }
    }
    return 0;
}

int guest_seccomp_check(CPUArchState *env, int num, abi_long *args, int *err_out)
{
    if (!g_active) return 0;
    struct seccomp_data d;
    d.nr = num;
    d.arch = AUDIT_ARCH_AARCH64;
    d.instruction_pointer = (uint64_t)env->pc;
    for (int i = 0; i < 6; i++) d.args[i] = (uint64_t)args[i];
    uint32_t ret = eval_bpf(&d);
    uint32_t action = ret & SECCOMP_RET_ACTION_FULL;
    if (getenv("GUEST_SECCOMP_LOG") && action == SECCOMP_RET_TRAP) {
        static int dbg;
        if (dbg++ < 40)
            fprintf(stderr, "SECCOMP trap nr=%d pc=%llx x0=%llx x1=%llx x2=%llx x3=%llx\n",
                    num, (unsigned long long)env->pc,
                    (unsigned long long)env->xregs[0], (unsigned long long)env->xregs[1],
                    (unsigned long long)env->xregs[2], (unsigned long long)env->xregs[3]);
    }
    switch (action) {
    case SECCOMP_RET_ALLOW:
    case SECCOMP_RET_LOG:
        return 0;
    case SECCOMP_RET_TRAP:
        force_sig_fault(TARGET_SIGSYS, 1 /* SYS_SECCOMP */, env->pc);
        return 1;
    case SECCOMP_RET_ERRNO:
        *err_out = (int)(ret & 0xffff);
        return -1;
    case SECCOMP_RET_KILL_PROCESS:
    case SECCOMP_RET_KILL_THREAD:
        force_sig(TARGET_SIGKILL);
        return 1;
    default:
        /* TRACE/USER_NOTIF and unknown actions: kill or deny; deny is enough here */
        *err_out = TARGET_EPERM;
        return -1;
    }
}

#endif /* TARGET_AARCH64 */
