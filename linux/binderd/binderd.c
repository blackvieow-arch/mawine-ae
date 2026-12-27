// SPDX-License-Identifier: GPL-3.0-or-later
//
// Linux binder daemon for the "sb00" protocol used by our patched QEMU
// (guest_binder.c).  Single-threaded epoll event loop, poll-style transport.
//
//   mawine-binderd <unix-socket-path>
//
// This is our own implementation (no code from the prebuilt Android daemon).

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include "sb_proto.h"

#define MAX_MSG_BODY (8u * 1024 * 1024)
#define NHASH 1024
#define ALIGN8(x) (((x) + 7u) & ~7u)

typedef struct proc proc;
typedef struct conn conn;
typedef struct node node;
typedef struct ref ref;
typedef struct txn txn;
typedef struct work work;
typedef struct outmsg outmsg;
typedef struct wq { work *head, *tail; } wq;

enum work_type {
    W_TXN = 1,
    W_NODE,
    W_DEAD,
    W_CLEAR_DONE,
    W_SPAWN,
    W_FAILED,
    W_DEAD_REPLY,
    W_ACK,
    W_ERROR,
};

struct work {
    work *next;
    int type;
    txn *t;
    node *n;
    uint64_t cookie;
    int32_t err;
};

struct ref {
    proc *p;
    uint32_t desc;
    node *n;
    int strong, weak;
    int has_death;
    int death_sent;
    uint64_t death_cookie;
    ref *next_in_node;
};

struct node {
    proc *owner;
    uint64_t ptr, cookie;
    int internal_strong, local_strong, local_weak, nrefs;
    int has_strong, has_weak, queued;
    int pend_strong, pend_weak;
    ref *refs;
    wq async_q;
    int has_async;
    conn *async_holder;
    uint64_t async_since;
    node *hnext;
};

struct txn {
    conn *from;       /* caller thread (for requests) / replying thread (replies) */
    conn *to;         /* serving thread */
    txn *from_parent;
    txn *to_parent;
    node *target;
    int reply;
    int need_reply;
    uint32_t code, flags;
    int sender_pid;
    uint32_t sender_euid;
    uint64_t data_size;
    uint8_t *data;
    uint64_t noff;
    uint64_t *offs;
    int nfds;
    int *fds;
};

struct outmsg {
    outmsg *next;
    uint8_t *buf;
    size_t len, off;
    int *fds;
    int nfds;
    int fds_sent;
};

struct conn {
    int fd;
    uint32_t seq;
    int dead;
    proc *p;
    int role;          /* 0 worker, 1 pump */
    uint32_t tid;
    int waiting;
    int looper;
    txn *stack;
    node *async_node;
    /* read state */
    uint8_t hdr[16];
    size_t hdrgot;
    int have_hdr;
    uint32_t body_len;
    uint8_t *body;
    size_t bodygot;
    uint32_t mtype, mtid, mflags;
    int pfds[SB_MAXFDS];
    int npfds;
    /* write state */
    outmsg *out_head, *out_tail;
    int out_ep;
    int ep_reg;
    conn *next_all;
    conn *next_thread;
};

struct proc {
    int pid;
    uint32_t uid, gid;
    conn *pump;
    conn *threads;
    uint32_t max_threads, requested, started;
    wq todo;
    ref **refs;
    uint32_t nrefs;
    node *nodes[NHASH];
    int pump_wake_pending;
    proc *next;
};

static proc *procs;
static conn *all_conns;
static node *ctx_mgr;
static conn *cur;          /* connection whose message is processed now */
static int epfd;
static int verbose;
static uint64_t now_ms(void);

static void logf_(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}
#define L(...) do { logf_(__VA_ARGS__); } while (0)
#define V(...) do { if (verbose) logf_(__VA_ARGS__); } while (0)

static uint64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u;
}

static void *xcalloc(size_t n) {
    void *p = calloc(1, n);
    if (!p) { logf_("binderd: out of memory"); exit(1); }
    return p;
}

static void wq_push(wq *q, work *w) {
    w->next = NULL;
    if (q->tail) q->tail->next = w; else q->head = w;
    q->tail = w;
}
static work *wq_pop(wq *q) {
    work *w = q->head;
    if (w) { q->head = w->next; if (!q->head) q->tail = NULL; }
    return w;
}
static work *mkwork(int type) {
    work *w = xcalloc(sizeof *w);
    w->type = type;
    return w;
}

static void close_conn(conn *c);
static void proc_release(proc *p);
static void node_work(node *n);
static void try_dispatch(proc *p);
static void wake_pump(proc *p);
static void dispatch_txn(proc *to, txn *t);
static void txn_free(txn *t);
static void emit_node(conn *c, node *n);
static int send_msg(conn *c, uint16_t type, const void *body, size_t blen,
                    int *fds, int nfds, int more);

/* ------------------------------------------------------------------ output */

static void flush_out(conn *c) {
    while (!c->dead && c->out_head) {
        outmsg *m = c->out_head;
        ssize_t n;
        if (m->nfds > 0 && !m->fds_sent) {
            struct iovec iov = { m->buf + m->off, m->len - m->off };
            char cbuf[CMSG_SPACE(sizeof(int) * SB_MAXFDS)];
            struct msghdr mh;
            memset(&mh, 0, sizeof mh);
            mh.msg_iov = &iov;
            mh.msg_iovlen = 1;
            mh.msg_control = cbuf;
            mh.msg_controllen = CMSG_SPACE(sizeof(int) * (size_t)m->nfds);
            memset(cbuf, 0, mh.msg_controllen);
            struct cmsghdr *cm = CMSG_FIRSTHDR(&mh);
            cm->cmsg_level = SOL_SOCKET;
            cm->cmsg_type = SCM_RIGHTS;
            cm->cmsg_len = CMSG_LEN(sizeof(int) * (size_t)m->nfds);
            memcpy(CMSG_DATA(cm), m->fds, sizeof(int) * (size_t)m->nfds);
            n = sendmsg(c->fd, &mh, MSG_DONTWAIT | MSG_NOSIGNAL);
            if (n < 0 && errno == EINTR) continue;
            if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) break;
            if (n < 0) { c->dead = 1; break; }
            if (n > 0) {
                m->off += (size_t)n;
                m->fds_sent = 1;
                for (int i = 0; i < m->nfds; i++) if (m->fds[i] >= 0) close(m->fds[i]);
                free(m->fds); m->fds = NULL; m->nfds = 0;
            }
        } else {
            n = send(c->fd, m->buf + m->off, m->len - m->off, MSG_DONTWAIT | MSG_NOSIGNAL);
            if (n < 0 && errno == EINTR) continue;
            if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) break;
            if (n < 0) { c->dead = 1; break; }
            m->off += (size_t)n;
        }
        if (m->off >= m->len) {
            c->out_head = m->next;
            if (!c->out_head) c->out_tail = NULL;
            free(m);
        }
    }
    if (c->dead) return;
    int want = c->out_head != NULL;
    if (want != c->out_ep && c->ep_reg) {
        struct epoll_event ev;
        memset(&ev, 0, sizeof ev);
        ev.events = EPOLLIN | (want ? EPOLLOUT : 0);
        ev.data.ptr = c;
        epoll_ctl(epfd, EPOLL_CTL_MOD, c->fd, &ev);
        c->out_ep = want;
    }
}

static int send_msg(conn *c, uint16_t type, const void *body, size_t blen,
                    int *fds, int nfds, int more) {
    if (!c || c->dead) {
        V("binderd: send_msg type=%u dropped: conn=%p dead=%d", type, c, c ? c->dead : -1);
        if (fds) { for (int i = 0; i < nfds; i++) if (fds[i] >= 0) close(fds[i]); free(fds); }
        return -1;
    }
    if (blen > MAX_MSG_BODY) blen = MAX_MSG_BODY;
    outmsg *m = xcalloc(sizeof *m);
    m->len = sizeof(struct sb_hdr) + blen;
    m->buf = xcalloc(m->len);
    struct sb_hdr h = {
        .len = (uint32_t)m->len,
        .type = type,
        .nfds = (uint16_t)nfds,
        .tid = ++c->seq,
        .flags = SB_F_MAGIC | (more ? SB_F_MORE : 0),
    };
    memcpy(m->buf, &h, sizeof h);
    if (blen && body) memcpy(m->buf + sizeof h, body, blen);
    m->fds = fds;
    m->nfds = nfds;
    if (c->out_tail) c->out_tail->next = m; else c->out_head = m;
    c->out_tail = m;
    flush_out(c);
    return 0;
}

static int send_header_only(conn *c, uint16_t type, int more) {
    return send_msg(c, type, NULL, 0, NULL, 0, more);
}

/* ------------------------------------------------------------------- nodes */

static node *node_get(proc *p, uint64_t ptr, uint64_t cookie, int create) {
    node **b = &p->nodes[(ptr >> 4) % NHASH];
    for (node *n = *b; n; n = n->hnext) {
        if (n->ptr == ptr) {
            if (create && n->cookie != cookie) n->cookie = cookie;
            return n;
        }
    }
    if (!create) return NULL;
    node *n = xcalloc(sizeof *n);
    n->owner = p;
    n->ptr = ptr;
    n->cookie = cookie;
    n->hnext = *b;
    *b = n;
    return n;
}

static void node_unlink_from_owner(node *n) {
    if (!n->owner) return;
    node **pp = &n->owner->nodes[(n->ptr >> 4) % NHASH];
    while (*pp && *pp != n) pp = &(*pp)->hnext;
    if (*pp) *pp = n->hnext;
    n->hnext = NULL;
}

static void node_free_if_unused(node *n) {
    if (n->nrefs || n->internal_strong || n->local_strong || n->local_weak ||
        n->queued || n->has_strong || n->has_weak) {
        if (n->owner) return;
        if (n->nrefs || n->local_strong || n->local_weak || n->queued) return;
    }
    node_unlink_from_owner(n);
    if (ctx_mgr == n) ctx_mgr = NULL;
    work *w;
    while ((w = wq_pop(&n->async_q))) {
        if (w->type == W_TXN && w->t) txn_free(w->t);
        free(w);
    }
    free(n);
}

static void send_ref(conn *c, node *n, uint32_t op, int more) {
    struct sb_ptr_cookie pc = { .op = op, .pad = 0, .ptr = n->ptr, .cookie = n->cookie };
    send_msg(c, SB_R_REF, &pc, sizeof pc, NULL, 0, more);
}

static void emit_node(conn *c, node *n) {
    n->queued = 0;
    for (;;) {
        int strong = n->internal_strong || n->local_strong;
        int weak = n->nrefs || n->local_weak || strong;
        if (weak && !n->has_weak) {
            n->has_weak = 1; n->pend_weak = 1; n->local_weak++;
            send_ref(c, n, SB_REF_INCREFS, 0);
            continue;
        }
        if (strong && !n->has_strong) {
            n->has_strong = 1; n->pend_strong = 1; n->local_strong++;
            send_ref(c, n, SB_REF_ACQUIRE, 0);
            continue;
        }
        if (!strong && n->has_strong) {
            n->has_strong = 0;
            send_ref(c, n, SB_REF_RELEASE, 0);
            continue;
        }
        if (!weak && n->has_weak) {
            n->has_weak = 0;
            send_ref(c, n, SB_REF_DECREFS, 0);
            continue;
        }
        break;
    }
    node_free_if_unused(n);
}

static void node_work(node *n) {
    if (!n) return;
    if (!n->owner || n->queued) { node_free_if_unused(n); return; }
    int strong = n->internal_strong || n->local_strong;
    int weak = n->nrefs || n->local_weak || strong;
    if ((weak && !n->has_weak) || (strong && !n->has_strong) ||
        (!strong && n->has_strong) || (!weak && n->has_weak)) {
        if (cur && cur->p == n->owner) {
            emit_node(cur, n);
        } else {
            work *w = mkwork(W_NODE);
            w->n = n;
            n->queued = 1;
            wq_push(&n->owner->todo, w);
            try_dispatch(n->owner);
        }
    } else {
        node_free_if_unused(n);
    }
}

static ref *ref_for_node(proc *p, node *n) {
    for (ref *r = n->refs; r; r = r->next_in_node) if (r->p == p) return r;
    uint32_t d = (n == ctx_mgr) ? 0 : 1;
    for (; d < p->nrefs; d++) {
        if (!p->refs[d] && (d || n == ctx_mgr)) break;
    }
    if (d >= p->nrefs) {
        uint32_t nn = p->nrefs ? p->nrefs * 2 : 64;
        while (nn <= d) nn *= 2;
        p->refs = realloc(p->refs, nn * sizeof *p->refs);
        if (!p->refs) { L("binderd: out of memory (refs)"); exit(1); }
        memset(p->refs + p->nrefs, 0, (nn - p->nrefs) * sizeof *p->refs);
        p->nrefs = nn;
    }
    ref *r = xcalloc(sizeof *r);
    r->p = p; r->desc = d; r->n = n;
    r->next_in_node = n->refs;
    n->refs = r;
    n->nrefs++;
    p->refs[d] = r;
    node_work(n);
    return r;
}

static ref *ref_get(proc *p, uint32_t desc) {
    return desc < p->nrefs ? p->refs[desc] : NULL;
}

static void ref_delete(ref *r) {
    node *n = r->n;
    ref **pp = &n->refs;
    while (*pp && *pp != r) pp = &(*pp)->next_in_node;
    if (*pp) *pp = r->next_in_node;
    n->nrefs--;
    if (r->strong > 0) n->internal_strong--;
    if (r->p && r->desc < r->p->nrefs) r->p->refs[r->desc] = NULL;
    free(r);
    node_work(n);
}

static void ref_inc(ref *r, int strong) {
    if (strong) {
        if (r->strong++ == 0) {
            r->n->internal_strong++;
            node_work(r->n);
        }
    } else {
        r->weak++;
    }
}

static void ref_dec(ref *r, int strong) {
    if (strong) {
        if (r->strong <= 0) return;
        if (--r->strong == 0) {
            r->n->internal_strong--;
            node_work(r->n);
        }
    } else {
        if (r->weak <= 0) return;
        r->weak--;
    }
    if (r->strong == 0 && r->weak == 0) ref_delete(r);
}

/* ------------------------------------------------------------------- txns */

static void txn_free(txn *t) {
    if (!t) return;
    if (t->fds) {
        for (int i = 0; i < t->nfds; i++) if (t->fds[i] >= 0) close(t->fds[i]);
        free(t->fds);
    }
    free(t->data);
    free(t->offs);
    free(t);
}

static void send_txn_msg(conn *c, txn *t, int more) {
    size_t total = sizeof(struct sb_txn) + (size_t)t->data_size + (size_t)(t->noff * 8);
    uint8_t *buf = xcalloc(total ? total : 1);
    struct sb_txn *m = (struct sb_txn *)buf;
    m->code = t->code;
    m->flags = t->flags;
    m->sender_pid = (uint32_t)t->sender_pid;
    m->sender_euid = t->sender_euid;
    m->data_size = t->data_size;
    m->offsets_size = t->noff * 8;
    if (t->reply) {
        m->node_ptr = 0;
        m->node_cookie = 0;
    } else {
        m->node_ptr = t->target ? t->target->ptr : 0;
        m->node_cookie = t->target ? t->target->cookie : 0;
    }
    if (t->data_size) memcpy(buf + sizeof *m, t->data, (size_t)t->data_size);
    if (t->noff) memcpy(buf + sizeof *m + t->data_size, t->offs, (size_t)t->noff * 8);
    uint16_t type = t->reply ? SB_R_REPLY : SB_R_TRANSACTION;
    int *fds = t->fds; int nfds = t->nfds;
    t->fds = NULL; t->nfds = 0;
    send_msg(c, type, buf, total, fds, nfds, more);
    free(buf);
}

static void dispatch_deliver(proc *to, txn *t, conn *target) {
    if (t->from == NULL && t->need_reply) { /* caller gone while queued */
        /* drop request; the txn is owned by this work item now */
        txn_free(t);
        return;
    }
    V("binderd: deliver pid=%d fd=%d tid=%u code=%u reply=%d need=%d oneway=%d", to ? to->pid : -1,
      target->fd, target->tid, t->code, t->reply, t->need_reply, (t->flags & TF_ONE_WAY) != 0);
    int more = 0;
    if (t->need_reply) {
        t->to = target;
        t->to_parent = target->stack;
        target->stack = t;
    }
    if (!t->reply && (t->flags & TF_ONE_WAY) && t->target) {
        target->async_node = t->target;
        t->target->async_holder = target;
        t->target->async_since = now_ms();
    }
    send_txn_msg(target, t, more);
    target->waiting = 0;
    if (!t->need_reply && !t->reply) txn_free(t); /* one-way delivered, txn no longer needed */
    else if (t->reply) txn_free(t);
    (void)to;
}

static void dispatch_txn(proc *to, txn *t) {
    work *w = mkwork(W_TXN);
    w->t = t;
    wq_push(&to->todo, w);
    try_dispatch(to);
}

static int conn_eligible(conn *c, work *w) {
    if (!c || c->dead || c->role != 0 || !c->waiting) return 0;
    if (w->type == W_TXN) {
        txn *t = w->t;
        if (t && t->need_reply && t->to != NULL) return c == t->to; /* targeted */
        if (t && t->reply) return c == t->to;
        /* Never hand work to an arbitrary thread that merely passed through
         * binder ioctl (e.g. EventThread waiting for its one-way ACK while
         * stack == NULL): only real binder pool/looper threads accept work. */
        return c->looper != 0 && c->stack == NULL;
    }
    if (w->type == W_SPAWN) return c->looper != 0;
    return c->looper != 0;
}

/* Ask the guest process to spawn another binder pool thread (BR_SPAWN_LOOPER).
 * Mirrors the kernel: only when no idle thread can take the pending work, and
 * never beyond the process's requested thread-pool maximum. */
static int request_spawn(proc *p) {
    if (!p || p->max_threads == 0) return 0;
    if (p->started + p->requested >= p->max_threads) return 0;
    conn *c = NULL;
    for (conn *t = p->threads; t; t = t->next_thread) {
        if (!t->dead && t->looper) {
            if (!c || t->waiting) c = t;
            if (t->waiting) break;
        }
    }
    if (!c) return 0;
    p->requested++;
    V("binderd: spawn pid=%d requested=%u started=%u max=%u via tid=%u",
      p->pid, p->requested, p->started, p->max_threads, c->tid);
    send_header_only(c, SB_R_SPAWN, 0);
    c->waiting = 0; /* the wait slot was consumed by SB_R_SPAWN */
    return 1;
}

static void try_dispatch(proc *p) {
    if (!p) return;
    for (;;) {
        if (!p->todo.head) { p->pump_wake_pending = 0; break; }
        conn *target = NULL;
        /* find a waiting thread eligible for the head work */
        for (conn *c = p->threads; c; c = c->next_thread) {
            if (conn_eligible(c, p->todo.head)) { target = c; break; }
        }
        if (!target) {
            /* kernel behaviour: pending work and no idle thread -> spawn one */
            int sp = 0;
            if (p->todo.head->type == W_TXN && p->todo.head->t)
                sp = request_spawn(p);
            V("binderd: no target pid=%d head=%d code=%u spawn=%d req=%u started=%u max=%u",
              p->pid, p->todo.head->type,
              p->todo.head->type == W_TXN && p->todo.head->t ? p->todo.head->t->code : 0,
              sp, p->requested, p->started, p->max_threads);
            /* sometimes head is thread-specific for a conn that isn't waiting */
            wake_pump(p);
            break;
        }
        work *w = wq_pop(&p->todo);
        int more = p->todo.head != NULL;
        switch (w->type) {
        case W_TXN: {
            txn *t = w->t;
            if (t->reply || (t->need_reply && !(t->need_reply && t->to))) {
                /* normal */
            }
            dispatch_deliver(p, t, target);
            free(w);
            break;
        }
        case W_NODE:
            emit_node(target, w->n);
            target->waiting = 0;
            free(w);
            break;
        case W_DEAD:
            send_msg(target, SB_R_DEAD_BINDER, &w->cookie, 8, NULL, 0, more);
            target->waiting = 0;
            free(w);
            break;
        case W_CLEAR_DONE:
            send_msg(target, SB_R_CLEAR_DEATH_DONE, &w->cookie, 8, NULL, 0, more);
            target->waiting = 0;
            free(w);
            break;
        case W_SPAWN:
            send_header_only(target, SB_R_SPAWN, more);
            target->waiting = 0;
            free(w);
            break;
        case W_FAILED:
            send_header_only(target, SB_R_FAILED_REPLY, more);
            target->waiting = 0;
            free(w);
            break;
        case W_DEAD_REPLY:
            send_header_only(target, SB_R_DEAD_REPLY, more);
            target->waiting = 0;
            free(w);
            break;
        case W_ACK:
            send_header_only(target, SB_R_ACK, more);
            target->waiting = 0;
            free(w);
            break;
        case W_ERROR:
            send_msg(target, SB_R_ERROR, &w->err, 4, NULL, 0, more);
            target->waiting = 0;
            free(w);
            break;
        default:
            free(w);
            break;
        }
    }
}

static void wake_pump(proc *p) {
    if (!p || !p->pump || p->pump->dead) return;
    if (p->pump_wake_pending) return;
    p->pump_wake_pending = 1;
    send_header_only(p->pump, SB_R_OK, 0);
}

/* ------------------------------------------------------------ translation */

static int translate(conn *th, proc *to, txn *t) {
    proc *p = th->p;
    int fdi = 0;
    for (uint64_t i = 0; i < t->noff; i++) {
        uint64_t off = t->offs[i];
        if ((off & 3) || off > t->data_size || t->data_size - off < sizeof(struct fbo32))
            return -1;
        struct fbo32 *o = (struct fbo32 *)(t->data + off);
        switch (o->type) {
        case BINDER_TYPE_BINDER:
        case BINDER_TYPE_WEAK_BINDER: {
            int strong = (o->type == BINDER_TYPE_BINDER);
            node *n = node_get(p, o->ptr, o->cookie, 1);
            ref *r = ref_for_node(to, n);
            o->type = strong ? BINDER_TYPE_HANDLE : BINDER_TYPE_WEAK_HANDLE;
            o->ptr = r->desc;
            o->cookie = 0;
            ref_inc(r, strong);
            break;
        }
        case BINDER_TYPE_HANDLE:
        case BINDER_TYPE_WEAK_HANDLE: {
            int strong = (o->type == BINDER_TYPE_HANDLE);
            ref *r = ref_get(p, o->ptr);
            if (!r) return -1;
            node *n = r->n;
            if (n->owner == to) {
                o->type = strong ? BINDER_TYPE_BINDER : BINDER_TYPE_WEAK_BINDER;
                o->ptr = (uint32_t)n->ptr;
                o->cookie = (uint32_t)n->cookie;
                if (strong) n->local_strong++; else n->local_weak++;
                node_work(n);
            } else {
                ref *nr = ref_for_node(to, n);
                o->type = strong ? BINDER_TYPE_HANDLE : BINDER_TYPE_WEAK_HANDLE;
                o->ptr = nr->desc;
                o->cookie = 0;
                ref_inc(nr, strong);
            }
            break;
        }
        case BINDER_TYPE_FD:
            if (fdi >= t->nfds) return -1;
            o->ptr = (uint32_t)fdi++;
            break;
        default:
            return -1;
        }
    }
    return 0;
}

/* --------------------------------------------------------------- work out */

static void send_failure(conn *c, int dead) {
    send_header_only(c, dead ? SB_R_DEAD_REPLY : SB_R_FAILED_REPLY, 0);
    send_header_only(c, SB_R_ACK, 0);
}

static void txn_failed(conn *c, int dead) {
    send_failure(c, dead);
}

/* ------------------------------------------------------------------ read */

static void cleanup_dead(void);

static void conn_mark_dead(conn *c) {
    c->dead = 1;
}

static void process_msg(conn *c, uint32_t type, uint8_t *body, size_t blen,
                        int *fds, int nfds);

static void on_readable(conn *c) {
    for (;;) {
        if (!c->have_hdr) {
            struct iovec iov = { c->hdr + c->hdrgot, 16 - c->hdrgot };
            char cbuf[CMSG_SPACE(sizeof(int) * SB_MAXFDS)];
            struct msghdr mh;
            memset(&mh, 0, sizeof mh);
            mh.msg_iov = &iov;
            mh.msg_iovlen = 1;
            mh.msg_control = cbuf;
            mh.msg_controllen = sizeof cbuf;
            ssize_t n = recvmsg(c->fd, &mh, MSG_DONTWAIT | MSG_CMSG_CLOEXEC);
            if (n < 0 && errno == EINTR) continue;
            if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return;
            if (n <= 0) { conn_mark_dead(c); return; }
            for (struct cmsghdr *cm = CMSG_FIRSTHDR(&mh); cm; cm = CMSG_NXTHDR(&mh, cm)) {
                if (cm->cmsg_level == SOL_SOCKET && cm->cmsg_type == SCM_RIGHTS) {
                    int got = (int)((cm->cmsg_len - CMSG_LEN(0)) / sizeof(int));
                    int *arr = (int *)CMSG_DATA(cm);
                    for (int i = 0; i < got; i++) {
                        if (c->npfds < SB_MAXFDS) c->pfds[c->npfds++] = arr[i];
                        else close(arr[i]);
                    }
                }
            }
            c->hdrgot += (size_t)n;
            if (c->hdrgot < sizeof(c->hdr)) continue;
            struct sb_hdr h;
            memcpy(&h, c->hdr, sizeof h);
            if (h.len < sizeof h || h.len > sizeof h + MAX_MSG_BODY ||
                (h.flags & SB_F_MAGIC_MASK) != SB_F_MAGIC) {
                L("binderd: bad header len=%u type=%u flags=0x%x", h.len, h.type, h.flags);
                conn_mark_dead(c);
                return;
            }
            c->have_hdr = 1;
            c->mtype = h.type;
            c->mtid = h.tid;
            c->mflags = h.flags;
            c->body_len = h.len - (uint32_t)sizeof h;
            c->bodygot = 0;
            c->body = c->body_len ? xcalloc(c->body_len) : NULL;
            if (h.nfds != c->npfds) {
                V("binderd: note nfds hdr=%u got=%d", h.nfds, c->npfds);
            }
        }
        if (c->have_hdr && c->bodygot < c->body_len) {
            ssize_t n = recv(c->fd, c->body + c->bodygot, c->body_len - c->bodygot, MSG_DONTWAIT);
            if (n < 0 && errno == EINTR) continue;
            if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return;
            if (n <= 0) { conn_mark_dead(c); return; }
            c->bodygot += (size_t)n;
            if (c->bodygot < c->body_len) continue;
        }
        /* full message */
        int *fds = NULL;
        int nfds = c->npfds;
        if (nfds > 0) {
            fds = xcalloc(sizeof(int) * (size_t)nfds);
            memcpy(fds, c->pfds, sizeof(int) * (size_t)nfds);
            c->npfds = 0;
        }
        uint8_t *body = c->body;
        size_t blen = c->body_len;
        uint32_t mt = c->mtype;
        c->body = NULL; c->body_len = 0; c->bodygot = 0;
        c->hdrgot = 0; c->have_hdr = 0;
        process_msg(c, mt, body, blen, fds, nfds);
        free(body);
        if (c->dead) return;
        if (c->role == 1) {
            /* pump only sends HELLO; ignore further */
        }
    }
}

/* -------------------------------------------------------------- delivery */

static void emit_node_on_conn(conn *c, node *n) {
    /* used for deferred node work */
    emit_node(c, n);
}

/* ------------------------------------------------------------ process msg */

static proc *proc_get_or_create(uint32_t pid, uint32_t uid, uint32_t gid) {
    for (proc *p = procs; p; p = p->next) if (p->pid == (int)pid) return p;
    proc *p = xcalloc(sizeof *p);
    p->pid = (int)pid; p->uid = uid; p->gid = gid;
    p->next = procs; procs = p;
    return p;
}

static void send_ack(conn *c) {
    send_header_only(c, SB_R_ACK, 0);
}

static void build_and_send_reply(conn *c, txn *t, conn *caller) {
    if (!caller || caller->dead) { txn_free(t); send_failure(c, 1); return; }
    t->reply = 1;
    t->need_reply = 0;
    t->to = caller;
    t->from = c;
    /* Translation to caller happens before this function (called with to proc). */
    send_txn_msg(caller, t, 0);
    caller->waiting = 0;
    txn_free(t);
    send_ack(c);
}

static void handle_txn_msg(conn *c, int is_reply, struct sb_txn *m, uint8_t *payload,
                           size_t blen, int *fds, int nfds) {
    proc *p = c->p;
    if (!p) { if (fds) { for (int i = 0; i < nfds; i++) close(fds[i]); free(fds); } return; }
    if (blen < sizeof(*m) || m->offsets_size % 8) {
        if (fds) { for (int i = 0; i < nfds; i++) close(fds[i]); free(fds); }
        send_failure(c, 0);
        return;
    }
    size_t need = sizeof(*m) + (size_t)m->data_size + (size_t)m->offsets_size;
    if (need > blen || m->data_size > (64u * 1024 * 1024)) {
        if (fds) { for (int i = 0; i < nfds; i++) close(fds[i]); free(fds); }
        send_failure(c, 0);
        return;
    }
    txn *t = xcalloc(sizeof *t);
    t->reply = is_reply;
    t->need_reply = 0;
    t->from = c;
    t->sender_pid = p->pid;
    t->sender_euid = p->uid;
    t->code = m->code;
    t->flags = m->flags;
    t->data_size = m->data_size;
    t->noff = m->offsets_size / 8;
    if (t->data_size) {
        t->data = xcalloc((size_t)t->data_size + 1);
        memcpy(t->data, payload + sizeof(*m), (size_t)t->data_size);
    }
    if (t->noff) {
        t->offs = xcalloc(sizeof(uint64_t) * (size_t)t->noff);
        memcpy(t->offs, payload + sizeof(*m) + m->data_size, (size_t)t->noff * 8);
    }
    t->nfds = nfds;
    t->fds = fds;
    if (fds) {
        for (int i = 0; i < nfds; i++) if (fds[i] < 0) fds[i] = -1;
    }
    V("binderd: %s from pid=%d fd=%d tid=%u code=%u flags=0x%x data=%llu off=%llu nfds=%d",
      is_reply ? "REPLY" : "TXN", p->pid, c->fd, c->tid, m->code, m->flags,
      (unsigned long long)m->data_size, (unsigned long long)m->offsets_size, nfds);

    if (is_reply) {
        txn *orig = c->stack;
        if (!orig || orig->to != c) {
            V("binderd: REPLY bad stack pid=%d orig=%p orig_to=%p c=%p", p->pid, orig, orig ? orig->to : NULL, c);
            txn_free(t);
            send_failure(c, 1);
            return;
        }
        V("binderd: REPLY pid=%d tid=%u to orig code=%u from pid=%d", p->pid, c->tid, orig->code, orig->from && orig->from->p ? orig->from->p->pid : -1);
        c->stack = orig->to_parent;
        orig->to = NULL;
        conn *caller = orig->from;
        if (caller) {
            if (caller->stack == orig) {
                /* caller's stack may have nested entries; remove orig by walking */
                if (caller->stack == orig) caller->stack = orig->from_parent;
                else {
                    txn *x = caller->stack;
                    while (x && x->from_parent != orig) x = x->from_parent;
                    if (x) x->from_parent = orig->from_parent;
                }
            }
        }
        proc *to = caller ? caller->p : NULL;
        if (!caller || caller->dead || !to) {
            V("binderd: REPLY caller gone pid=%d caller=%p dead=%d", p->pid, caller, caller ? caller->dead : -1);
            txn_free(orig);
            txn_free(t);
            send_failure(c, 1);
            return;
        }
        if (translate(c, to, t) < 0) {
            V("binderd: REPLY translate failed pid=%d -> caller pid=%d code=%u", p->pid, to->pid, orig->code);
            txn_free(orig);
            txn_free(t);
            send_failure(c, 0);
            return;
        }
        /* original request is no longer needed */
        txn_free(orig);
        t->target = NULL;
        send_txn_msg(caller, t, 0);
        caller->waiting = 0;
        txn_free(t);
        send_ack(c);
        return;
    }

    /* request */
    node *n = NULL;
    if (m->handle == 0) n = ctx_mgr;
    else {
        ref *r = ref_get(p, m->handle);
        if (r) n = r->n;
    }
    if (!n) {
        V("binderd: TXN pid=%d code=%u handle=%u no node", p->pid, m->code, m->handle);
        txn_free(t);
        send_failure(c, 0);
        return;
    }
    if (!n->owner) {
        V("binderd: TXN pid=%d code=%u node owner dead", p->pid, m->code);
        txn_free(t);
        send_failure(c, 1);
        return;
    }
    proc *to = n->owner;
    V("binderd: TXN pid=%d tid=%u code=%u -> pid=%d node=%llx oneway=%d", p->pid, c->tid, m->code, to->pid, (unsigned long long)n->ptr, (m->flags & TF_ONE_WAY) != 0);
    t->target = n;
    t->need_reply = !(t->flags & TF_ONE_WAY);

    /* nested-call target thread lookup */
    conn *target_thread = NULL;
    if (!(t->flags & TF_ONE_WAY)) {
        for (txn *x = c->stack; x; ) {
            if (x->from && x->from->p == to) { target_thread = x->from; break; }
            x = (x->to == c) ? x->to_parent : x->from_parent;
        }
    }

    if (translate(c, to, t) < 0) {
        V("binderd: TXN translate failed pid=%d -> pid=%d code=%u", p->pid, to->pid, m->code);
        txn_free(t);
        send_failure(c, 0);
        return;
    }

    /* caller's stack for synchronous requests */
    if (t->need_reply) {
        t->from = c;
        t->from_parent = c->stack;
        c->stack = t;
    }

    if (t->flags & TF_ONE_WAY) {
        /* serialize one-way per node */
        if (n->has_async) {
            work *w = mkwork(W_TXN);
            w->t = t;
            wq_push(&n->async_q, w);
            /* still ACK the sender */
            send_ack(c);
            return;
        }
        n->has_async = 1;
        n->async_since = now_ms();
        if (target_thread && target_thread->p == to) {
            dispatch_deliver(to, t, target_thread);
        } else {
            dispatch_txn(to, t);
        }
        send_ack(c);
    } else {
        if (target_thread) {
            dispatch_deliver(to, t, target_thread);
        } else {
            dispatch_txn(to, t);
        }
        send_ack(c);
    }
}

static void release_async_node(conn *c) {
    node *n = c->async_node;
    c->async_node = NULL;
    if (!n) return;
    if (n->async_holder == c) n->async_holder = NULL;
    n->has_async = 0;
    if (n->async_q.head) {
        work *w = wq_pop(&n->async_q);
        txn *t = w->t;
        free(w);
        if (!n->owner) {
            txn_free(t);
            return;
        }
        n->has_async = 1;
        n->async_since = now_ms();
        dispatch_txn(n->owner, t);
    }
}

static void handle_ref(conn *c, struct sb_ref *r) {
    proc *p = c->p;
    if (!p) return;
    if (r->op == SB_REF_RELEASE_BUF || r->op == SB_REF_DECREFS_BUF) {
        ref *rf = ref_get(p, r->handle);
        if (!rf) return;
        ref_dec(rf, r->op == SB_REF_RELEASE_BUF);
        return;
    }
    ref *rf = ref_get(p, r->handle);
    if (!rf && r->handle == 0 && ctx_mgr) rf = ref_for_node(p, ctx_mgr);
    if (!rf) return;
    switch (r->op) {
    case SB_REF_INCREFS: ref_inc(rf, 0); break;
    case SB_REF_ACQUIRE:
        if (!rf->strong && !rf->n->internal_strong && rf->n != ctx_mgr) break;
        ref_inc(rf, 1); break;
    case SB_REF_RELEASE: ref_dec(rf, 1); break;
    case SB_REF_DECREFS: ref_dec(rf, 0); break;
    default: break;
    }
}

static void handle_hello(conn *c, struct sb_hello *h) {
    proc *p = proc_get_or_create(h->pid, h->uid, h->gid);
    c->p = p;
    c->tid = c->mtid;
    c->role = (h->first == 2) ? 1 : 0;
    if (c->role == 1) {
        p->pump = c;
        return;
    }
    c->next_thread = p->threads;
    p->threads = c;
    /* confirm HELLO so the shim can start */
    send_header_only(c, SB_R_OK, 0);
}

static void process_msg(conn *c, uint32_t type, uint8_t *body, size_t blen,
                        int *fds, int nfds) {
    cur = c;
    V("binderd: msg pid=%d fd=%d ctid=%u type=%u len=%zu", c->p ? c->p->pid : -1, c->fd, c->tid, type, blen);
    switch (type) {
    case SB_HELLO:
        if (blen >= sizeof(struct sb_hello)) {
            struct sb_hello h;
            memcpy(&h, body, sizeof h);
            handle_hello(c, &h);
        } else if (fds) { for (int i = 0; i < nfds; i++) close(fds[i]); free(fds); }
        break;
    case SB_SET_CTX_MGR:
        if (!c->p) break;
        if (!ctx_mgr) {
            ctx_mgr = node_get(c->p, 0, 0, 1);
            ctx_mgr->local_strong++;
            ctx_mgr->has_strong = ctx_mgr->has_weak = 1;
        }
        send_header_only(c, SB_R_OK, 0);
        break;
    case SB_SET_MAX_THREADS:
        if (c->p && blen >= 4) {
            uint32_t v; memcpy(&v, body, 4);
            V("binderd: pid=%d SET_MAX_THREADS=%u", c->p->pid, v);
            c->p->max_threads = v;
            if (v) try_dispatch(c->p);
        }
        break;
    case SB_TRANSACT:
    case SB_REPLY: {
        if (blen >= sizeof(struct sb_txn)) {
            struct sb_txn m;
            memcpy(&m, body, sizeof m);
            handle_txn_msg(c, type == SB_REPLY, &m, body, blen, fds, nfds);
            fds = NULL; nfds = 0;
        } else {
            send_failure(c, 0);
        }
        break;
    }
    case SB_REF:
        if (blen >= sizeof(struct sb_ref)) {
            struct sb_ref r; memcpy(&r, body, sizeof r);
            handle_ref(c, &r);
        }
        break;
    case SB_REF_DONE:
        if (c->p && blen >= sizeof(struct sb_ptr_cookie)) {
            struct sb_ptr_cookie pc; memcpy(&pc, body, sizeof pc);
            node *n = node_get(c->p, pc.ptr, pc.cookie, 0);
            if (n) {
                if (pc.op == SB_REF_ACQUIRE && n->pend_strong) {
                    n->pend_strong = 0;
                    if (n->local_strong > 0) n->local_strong--;
                }
                if (pc.op == SB_REF_INCREFS && n->pend_weak) {
                    n->pend_weak = 0;
                    if (n->local_weak > 0) n->local_weak--;
                }
                node_work(n);
            }
        }
        break;
    case SB_LOOPER:
        if (blen >= 4) {
            uint32_t op; memcpy(&op, body, 4);
            if (op == 0) {
                c->looper |= 1;
                if (c->p) {
                    if (c->p->requested) c->p->requested--;
                    c->p->started++;
                    V("binderd: pid=%d REGISTER_LOOPER started=%u requested=%u", c->p->pid, c->p->started, c->p->requested);
                    try_dispatch(c->p);
                }
            } else if (op == 1) {
                c->looper |= 2;
                if (c->p) { V("binderd: pid=%d ENTER_LOOPER", c->p->pid); try_dispatch(c->p); }
            } else if (op == 2) {
                if (c->p && (c->looper & 1) && c->p->started) c->p->started--;
                c->looper &= ~3;
            }
        }
        break;
    case SB_DEATH:
        if (c->p && blen >= sizeof(struct sb_death)) {
            struct sb_death d; memcpy(&d, body, sizeof d);
            ref *r = ref_get(c->p, d.handle);
            if (r) {
                if (d.op == 0) {
                    r->has_death = 1;
                    r->death_cookie = d.cookie;
                    if (!r->n->owner) {
                        work *w = mkwork(W_DEAD);
                        w->cookie = d.cookie;
                        wq_push(&c->p->todo, w);
                        try_dispatch(c->p);
                    }
                } else {
                    r->has_death = 0;
                    /* reply clear-done directly */
                    if (c->waiting) {
                        send_msg(c, SB_R_CLEAR_DEATH_DONE, &d.cookie, 8, NULL, 0, 0);
                        c->waiting = 0;
                    } else {
                        work *w = mkwork(W_CLEAR_DONE);
                        w->cookie = d.cookie;
                        wq_push(&c->p->todo, w);
                        try_dispatch(c->p);
                    }
                }
            }
        }
        break;
    case SB_DEAD_DONE:
        break;
    case SB_WAIT:
        if (c->p) {
            c->waiting = 1;
            c->p->pump_wake_pending = 0;
            try_dispatch(c->p);
        }
        break;
    case SB_UNWAIT:
        c->waiting = 0;
        break;
    case SB_ASYNC_DONE:
        release_async_node(c);
        break;
    case SB_NODE_FREE:
        if (c->p && blen >= sizeof(struct sb_ptr_cookie)) {
            struct sb_ptr_cookie pc; memcpy(&pc, body, sizeof pc);
            node *n = node_get(c->p, pc.ptr, pc.cookie, 0);
            if (n) {
                if (pc.op == 1) { if (n->local_strong > 0) n->local_strong--; }
                else { if (n->local_weak > 0) n->local_weak--; }
                node_work(n);
            }
        }
        break;
    case SB_BYE:
        conn_mark_dead(c);
        break;
    default:
        V("binderd: unknown type %u", type);
        break;
    }
    if (fds) {
        for (int i = 0; i < nfds; i++) if (fds[i] >= 0) close(fds[i]);
        free(fds);
    }
    cur = NULL;
}

/* ------------------------------------------------------------- lifetimes */

static void conn_remove_from_proc(conn *c) {
    proc *p = c->p;
    if (!p) return;
    if (p->pump == c) p->pump = NULL;
    conn **pp = &p->threads;
    while (*pp && *pp != c) pp = &(*pp)->next_thread;
    if (*pp) *pp = c->next_thread;
}

static void release_txn_from_stack(conn *c) {
    txn *t = c->stack;
    c->stack = NULL;
    while (t) {
        txn *next;
        if (t->to == c) {
            next = t->to_parent;
            t->to = NULL;
            conn *caller = t->from;
            if (caller) {
                if (caller->stack == t) caller->stack = t->from_parent;
                else {
                    txn *x = caller->stack;
                    while (x && x->from_parent != t) x = x->from_parent;
                    if (x) x->from_parent = t->from_parent;
                }
                if (caller != c && !caller->dead) {
                    send_header_only(caller, SB_R_DEAD_REPLY, 0);
                }
            }
            t->from = NULL;
            txn_free(t);
        } else {
            next = t->from_parent;
            t->from = NULL;
            /* Do NOT free here: if the request is still queued (to == NULL) the
             * W_TXN work item owns it and dispatch_deliver() drops it; if it was
             * already delivered, the serving thread owns it and frees it on
             * reply or death. Freeing either place here causes a double free. */
        }
        t = next;
    }
}

static void close_conn(conn *c) {
    if (!c) return;
    if (c->ep_reg) epoll_ctl(epfd, EPOLL_CTL_DEL, c->fd, NULL);
    if (c->fd >= 0) close(c->fd);
    c->fd = -1;
    for (int i = 0; i < c->npfds; i++) if (c->pfds[i] >= 0) close(c->pfds[i]);
    c->npfds = 0;
    while (c->out_head) {
        outmsg *m = c->out_head;
        c->out_head = m->next;
        if (m->fds) {
            for (int i = 0; i < m->nfds; i++) if (m->fds[i] >= 0) close(m->fds[i]);
            free(m->fds);
        }
        free(m->buf);
        free(m);
    }
    free(c->body);
    conn **pp = &all_conns;
    while (*pp && *pp != c) pp = &(*pp)->next_all;
    if (*pp) *pp = c->next_all;

    release_async_node(c);
    release_txn_from_stack(c);
    proc *p = c->p;
    conn_remove_from_proc(c);
    free(c);
    if (p && !p->threads) {
        proc_release(p);
    } else if (p) {
        try_dispatch(p);
    }
}

static void proc_release(proc *p) {
    V("binderd: pid %d died", p->pid);
    proc **pp = &procs;
    while (*pp && *pp != p) pp = &(*pp)->next;
    if (*pp) *pp = p->next;
    p->next = NULL;

    /* close pump if any */
    if (p->pump) {
        conn *pump = p->pump;
        p->pump = NULL;
        pump->p = NULL;
        conn_mark_dead(pump);
    }

    /* drop pending process work */
    work *w;
    while ((w = wq_pop(&p->todo))) {
        if (w->type == W_TXN && w->t) {
            txn *t = w->t;
            if (t->from && !t->from->dead) {
                if (t->need_reply) {
                    if (t->from->stack == t) t->from->stack = t->from_parent;
                    else {
                        txn *x = t->from->stack;
                        while (x && x->from_parent != t) x = x->from_parent;
                        if (x) x->from_parent = t->from_parent;
                    }
                    send_header_only(t->from, SB_R_DEAD_REPLY, 0);
                }
            }
            txn_free(t);
        } else if (w->type == W_NODE && w->n) {
            w->n->queued = 0;
        }
        free(w);
    }

    /* Refs held by this process on other nodes */
    for (uint32_t i = 0; i < p->nrefs; i++) {
        ref *r = p->refs[i];
        if (!r) continue;
        node *n = r->n;
        ref **rp = &n->refs;
        while (*rp && *rp != r) rp = &(*rp)->next_in_node;
        if (*rp) *rp = r->next_in_node;
        n->nrefs--;
        if (r->strong > 0) n->internal_strong--;
        p->refs[i] = NULL;
        free(r);
        node_work(n);
    }
    free(p->refs);
    p->refs = NULL; p->nrefs = 0;

    /* Nodes owned by this process become ownerless; notify death recipients */
    for (int b = 0; b < NHASH; b++) {
        node *n = p->nodes[b], *nx;
        p->nodes[b] = NULL;
        for (; n; n = nx) {
            nx = n->hnext;
            n->owner = NULL;
            n->hnext = NULL;
            n->queued = 0;
            if (n->pend_strong && n->local_strong > 0) n->local_strong--;
            if (n->pend_weak && n->local_weak > 0) n->local_weak--;
            n->pend_strong = n->pend_weak = 0;
            while ((w = wq_pop(&n->async_q))) {
                if (w->type == W_TXN && w->t) txn_free(w->t);
                free(w);
            }
            for (ref *r = n->refs; r; r = r->next_in_node) {
                if (r->has_death && !r->death_sent && r->p && !r->p->threads && r->p->pump) {
                    r->death_sent = 1;
                    work *dw = mkwork(W_DEAD);
                    dw->cookie = r->death_cookie;
                    wq_push(&r->p->todo, dw);
                    try_dispatch(r->p);
                } else if (r->has_death && !r->death_sent && r->p) {
                    r->death_sent = 1;
                    work *dw = mkwork(W_DEAD);
                    dw->cookie = r->death_cookie;
                    wq_push(&r->p->todo, dw);
                    try_dispatch(r->p);
                }
            }
            if (ctx_mgr == n) ctx_mgr = NULL;
            node_free_if_unused(n);
        }
    }
    free(p);
    for (proc *q = procs; q; q = q->next) try_dispatch(q);
}

static void cleanup_dead(void) {
    for (;;) {
        conn *dead = NULL;
        for (conn *c = all_conns; c; c = c->next_all) if (c->dead) { dead = c; break; }
        if (!dead) break;
        close_conn(dead);
    }
}

/* -------------------------------------------------------------------- main */

static void accept_conns(int ls) {
    for (;;) {
        int fd = accept4(ls, NULL, NULL, SOCK_CLOEXEC | SOCK_NONBLOCK);
        if (fd < 0) {
            if (errno == EINTR) continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK) break;
            break;
        }
        conn *c = xcalloc(sizeof *c);
        c->fd = fd;
        c->next_all = all_conns;
        all_conns = c;
        struct epoll_event ev;
        memset(&ev, 0, sizeof ev);
        ev.events = EPOLLIN;
        ev.data.ptr = c;
        if (epoll_ctl(epfd, EPOLL_CTL_ADD, fd, &ev) == 0) c->ep_reg = 1;
        else c->dead = 1;
    }
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s <socket-path>\n", argv[0]);
        return 2;
    }
    verbose = getenv("MAWINE_BINDERD_VERBOSE") != NULL;
    signal(SIGPIPE, SIG_IGN);
    setvbuf(stderr, NULL, _IOLBF, 0);
    struct rlimit rl;
    if (!getrlimit(RLIMIT_NOFILE, &rl)) {
        rl.rlim_cur = rl.rlim_max;
        setrlimit(RLIMIT_NOFILE, &rl);
    }
    int ls = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (ls < 0) { perror("socket"); return 1; }
    struct sockaddr_un sa;
    memset(&sa, 0, sizeof sa);
    sa.sun_family = AF_UNIX;
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", argv[1]);
    unlink(argv[1]);
    if (bind(ls, (struct sockaddr *)&sa, sizeof sa) < 0) { perror("bind"); return 1; }
    if (listen(ls, 256) < 0) { perror("listen"); return 1; }
    epfd = epoll_create1(EPOLL_CLOEXEC);
    if (epfd < 0) { perror("epoll"); return 1; }
    struct epoll_event ev;
    memset(&ev, 0, sizeof ev);
    ev.events = EPOLLIN;
    ev.data.ptr = NULL;
    epoll_ctl(epfd, EPOLL_CTL_ADD, ls, &ev);
    logf_("mawine-binderd: listening on %s", argv[1]);

    for (;;) {
        struct epoll_event evs[64];
        int n = epoll_wait(epfd, evs, 64, 1000);
        if (n < 0 && errno == EINTR) continue;
        for (int i = 0; i < n; i++) {
            if (evs[i].data.ptr == NULL) {
                accept_conns(ls);
            } else {
                conn *c = (conn *)evs[i].data.ptr;
                if (c->dead) continue;
                if (evs[i].events & (EPOLLERR | EPOLLHUP)) {
                    /* still try to read pending data? mark dead for HUP w/o IN */
                    if (!(evs[i].events & EPOLLIN)) { c->dead = 1; }
                }
                if (!c->dead && (evs[i].events & EPOLLIN)) on_readable(c);
                if (!c->dead && (evs[i].events & EPOLLOUT)) flush_out(c);
            }
        }
        /* async one-way safety timeout (5 s) */
        static uint64_t last_scan;
        uint64_t now = now_ms();
        if (now - last_scan >= 1000) {
            last_scan = now;
            for (proc *p = procs; p; p = p->next) {
                for (int b = 0; b < NHASH; b++) {
                    for (node *nd = p->nodes[b]; nd; nd = nd->hnext) {
                        if (nd->has_async && nd->async_holder && now - nd->async_since > 5000) {
                            V("binderd: async timeout node %llx", (unsigned long long)nd->ptr);
                            conn *holder = nd->async_holder;
                            nd->async_holder = NULL;
                            nd->has_async = 0;
                            if (holder && holder->async_node == nd) holder->async_node = NULL;
                            if (nd->async_q.head) {
                                work *w = wq_pop(&nd->async_q);
                                txn *t = w->t; free(w);
                                nd->has_async = 1; nd->async_since = now;
                                if (nd->owner) dispatch_txn(nd->owner, t); else txn_free(t);
                            }
                        }
                    }
                }
            }
        }
        cleanup_dead();
    }
    return 0;
}
