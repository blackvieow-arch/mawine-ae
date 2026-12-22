import os, struct
HERE = os.path.dirname(os.path.abspath(__file__))
SRC=os.path.join(HERE,'libsensesbinderd.fix4.so')
DST=os.path.join(HERE,'libsensesbinderd.fix7b.so')
data=bytearray(open(SRC,'rb').read())
BASE=0x400000
def rd32(va): return struct.unpack_from('<I',data,va-BASE)[0]
def w32(va,x): struct.pack_into('<I',data,va-BASE,x & 0xffffffff)
def b(pc,target):
    off=target-pc; assert off%4==0 and -(1<<27)<=off<(1<<27)
    return 0x14000000 | ((off>>2)&0x3ffffff)
def bcond(pc,target,cond):
    off=target-pc; assert off%4==0 and -(1<<20)<=off<(1<<20)
    return 0x54000000 | (((off>>2)&0x7ffff)<<5) | cond
def cbz(pc,target,rt):
    off=target-pc; assert off%4==0 and -(1<<20)<=off<(1<<20)
    return 0xB4000000 | (((off>>2)&0x7ffff)<<5) | rt
def cbnz(pc,target,rt):
    off=target-pc; assert off%4==0 and -(1<<20)<=off<(1<<20)
    return 0xB5000000 | (((off>>2)&0x7ffff)<<5) | rt
def ldr64(rt,rn,imm=0): return 0xF9400000 | (((imm//8)&0xfff)<<10) | (rn<<5) | rt
def ldr32(rt,rn,imm=0): return 0xB9400000 | (((imm//4)&0xfff)<<10) | (rn<<5) | rt
def cmp32_imm(rn,imm): return 0x7100001F | ((imm&0xfff)<<10) | (rn<<5)
def cmp64(rn,rm): return 0xEB00001F | (rm<<16) | (rn<<5)
def movz(rd,imm=0): return 0xD2800000 | ((imm&0xffff)<<5) | rd
EQ=0; NE=1
# sanity base fix4
assert rd32(0x4032d0)==b(0x4032d0,0x4109c0) and rd32(0x40343c)==ldr64(0,20,48) and rd32(0x402a84)==cbnz(0x402a84,0x402e94,20), [hex(rd32(x)) for x in (0x4032d0,0x40343c,0x402a84)]

# 1) RCAVE_v2 @0x4109c0: preserve x2, use x3/x4
RCAVE=0x4109c0
rc=[
    cbz(RCAVE,0x4032d4,1),            # stack==NULL -> ok
    ldr64(3,20,48),                   # x3 = p->todo.head
    cbz(RCAVE+8,0x4032b4,3),          # empty -> skip
    ldr32(4,3,8),                     # work->type
    cmp32_imm(4,1),                   # W_TXN?
    bcond(RCAVE+20,0x4032b4,EQ),      # txn -> skip
    ldr64(3,1,0),                     # stack->from
    cmp64(3,0),                       # == th?
    bcond(RCAVE+32,0x4032b4,NE),      # not outgoing -> skip
    b(RCAVE+36,0x4032d4),             # ok
]
for i,x in enumerate(rc): w32(RCAVE+4*i,x)

# 2) FALLBACK_ONEWAY_SKIP @0x410740 (hook 0x40343c)
w32(0x40343c, b(0x40343c, 0x410740))
FC=0x410740
fc=[
    ldr64(0,20,48),                   # p->todo.head
    cbz(FC+4,0x403468,0),             # empty -> return
    ldr32(1,0,8),                     # work->type
    cmp32_imm(1,1),                   # W_TXN?
    bcond(FC+16,FC+40,NE),            # not txn -> allow fallback (FC+40=0x410768)
    ldr64(1,0,16),                    # work->t
    cbz(FC+24,FC+40,1),               # null guard -> allow
    ldr32(1,1,52),                    # txn->flags
    0x12000021,                       # and w1,w1,#1
    cbnz(FC+36,0x403468,1),           # oneway -> skip fallback
    ldr64(0,20,32),                   # p->threads
    cbz(FC+44,0x403468,0),            # null -> return
    b(FC+48,0x40344c),                # resume fallback loop
]
for i,x in enumerate(fc): w32(FC+4*i,x)

# 3) DELIVER_LOOP_GUARD @0x410780 (hook 0x402a84)
w32(0x402a84, b(0x402a84, 0x410780))
GC=0x410780
gc=[
    cbz(GC,0x402a88,20),              # proc->todo empty -> proceed (x20=0)
    ldr64(0,19,64),                   # th->stack
    cbz(GC+8,0x402e94,0),             # idle thread -> deliver
    ldr32(1,20,8),                    # work->type
    cmp32_imm(1,1),                   # W_TXN?
    bcond(GC+20,0x402e94,NE),         # non-txn -> deliver
    movz(20,0),                       # clear x20 (no txn)
    b(GC+28,0x402a88),                # stop loop; don't pop W_TXN into stack!=NULL thread
]
for i,x in enumerate(gc): w32(GC+4*i,x)
assert len(data)==len(open(SRC,'rb').read())
open(DST,'wb').write(data)
print('wrote',DST)
