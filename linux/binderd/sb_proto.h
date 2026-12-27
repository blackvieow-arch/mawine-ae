/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Wire protocol between the guest binder front end (guest_binder.c in the
 * patched QEMU) and our own Linux binder daemon.
 *
 * Constants and structures follow the "sb00" protocol; definitions derived
 * from the QEMU binder_proto.h (GPL-2.0-or-later).
 */
#ifndef MAWINE_SB_PROTO_H
#define MAWINE_SB_PROTO_H

#include <stdint.h>

#define SB_MAGIC        0x73623030u   /* "sb00" */
#define SB_F_MAGIC      0x4d390000u
#define SB_F_MAGIC_MASK 0xffff0000u
#define SB_F_MORE       1u
#define SB_MAXFDS       253

enum sb_type {
    SB_HELLO = 1,
    SB_SET_CTX_MGR,
    SB_SET_MAX_THREADS,
    SB_TRANSACT,
    SB_REPLY,
    SB_REF,
    SB_REF_DONE,
    SB_LOOPER,
    SB_DEATH,
    SB_DEAD_DONE,
    SB_WAIT,
    SB_UNWAIT,
    SB_BYE,
    SB_ASYNC_DONE,
    SB_NODE_FREE,

    SB_R_OK = 64,
    SB_R_ERROR,
    SB_R_TRANSACTION,
    SB_R_REPLY,
    SB_R_COMPLETE,
    SB_R_DEAD_REPLY,
    SB_R_FAILED_REPLY,
    SB_R_REF,
    SB_R_SPAWN,
    SB_R_DEAD_BINDER,
    SB_R_CLEAR_DEATH_DONE,
    SB_R_ACK,
};

struct sb_hdr {
    uint32_t len;
    uint16_t type;
    uint16_t nfds;
    uint32_t tid;
    uint32_t flags;
};

struct sb_hello {
    uint32_t pid;
    uint32_t uid;
    uint32_t gid;
    uint32_t first;     /* 1 first worker, 0 another worker, 2 pump */
};

struct sb_txn {
    uint32_t handle;
    uint32_t code;
    uint32_t flags;
    uint32_t sender_pid;
    uint32_t sender_euid;
    uint32_t pad;
    uint64_t node_ptr;
    uint64_t node_cookie;
    uint64_t data_size;
    uint64_t offsets_size;
    /* data_size bytes of data, then offsets_size bytes of uint64 offsets */
};

struct sb_ref {
    uint32_t op;
    uint32_t handle;
};

struct sb_ptr_cookie {
    uint32_t op;
    uint32_t pad;
    uint64_t ptr;
    uint64_t cookie;
};

struct sb_death {
    uint32_t op;
    uint32_t handle;
    uint64_t cookie;
};

#define SB_REF_INCREFS      0
#define SB_REF_ACQUIRE      1
#define SB_REF_RELEASE      2
#define SB_REF_DECREFS      3
#define SB_REF_RELEASE_BUF  4
#define SB_REF_DECREFS_BUF  5

/* 32-bit guest flat_binder_object (protocol 7) as carried in txn data */
struct fbo32 {
    uint32_t type;
    uint32_t flags;
    uint32_t ptr;       /* binder pointer or handle */
    uint32_t cookie;
};

#define BINDER_TYPE_BINDER      0x73622a85u
#define BINDER_TYPE_WEAK_BINDER 0x77622a85u
#define BINDER_TYPE_HANDLE      0x73682a85u
#define BINDER_TYPE_WEAK_HANDLE 0x77682a85u
#define BINDER_TYPE_FD          0x66642a85u
#define BINDER_TYPE_FDA         0x66646185u
#define BINDER_TYPE_PTR         0x70742a85u

#define TF_ONE_WAY 0x01

#endif
