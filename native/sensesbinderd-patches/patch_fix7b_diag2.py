import os, struct
HERE = os.path.dirname(os.path.abspath(__file__))
SRC=os.path.join(HERE,'libsensesbinderd.fix7b.so')
DST=os.path.join(HERE,'libsensesbinderd.fix7b_diag2.so')
data=bytearray(open(SRC,'rb').read()); BASE=0x400000
def rd32(va): return struct.unpack_from('<I',data,va-BASE)[0]
def w32(va,x): struct.pack_into('<I',data,va-BASE,x & 0xffffffff)
def b(pc,target):
    off=target-pc; assert off%4==0 and -(1<<27)<=off<(1<<27)
    return 0x14000000 | ((off>>2)&0x3ffffff)
def bcond(pc,target,cond):
    off=target-pc; assert off%4==0 and -(1<<20)<=off<(1<<20)
    return 0x54000000 | (((off>>2)&0x7ffff)<<5) | cond
NOP=0xD503201F; EQ=0
assert rd32(0x402b00)==0x35001f60 and rd32(0x401884)==0x34000162 and rd32(0x4036f8)==0x340001c0
CAVE=0x4107a0
w32(0x400610, b(0x400610,CAVE))
ldrh_w1_sp244 = rd32(0x400ae8)
assert ldrh_w1_sp244 == 0x7941ebe1, hex(ldrh_w1_sp244)
def cmpw(reg,imm): return 0x7100001F | ((imm&0xfff)<<10) | (reg<<5)
ins=[
    ldrh_w1_sp244,
    cmpw(1,4),  bcond(CAVE+8,0x400614,EQ),
    cmpw(1,5),  bcond(CAVE+16,0x400614,EQ),
    cmpw(1,11), bcond(CAVE+24,0x400614,EQ),
    cmpw(1,12), bcond(CAVE+32,0x400614,EQ),
    b(CAVE+36,0x400ae0),
]
for i,x in enumerate(ins): w32(CAVE+4*i,x)
w32(0x402b00, b(0x402b00,0x402eec))
w32(0x401884, NOP)
w32(0x4036f8, NOP)
open(DST,'wb').write(data); print('wrote',DST)
