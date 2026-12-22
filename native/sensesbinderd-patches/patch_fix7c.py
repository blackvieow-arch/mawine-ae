import os, struct
HERE = os.path.dirname(os.path.abspath(__file__))
SRC=os.path.join(HERE,'libsensesbinderd.fix7b.so')
DST=os.path.join(HERE,'libsensesbinderd.fix7c.so')
data=bytearray(open(SRC,'rb').read()); BASE=0x400000
def rd32(va): return struct.unpack_from('<I',data,va-BASE)[0]
def w32(va,x): struct.pack_into('<I',data,va-BASE,x & 0xffffffff)
def b(pc,target):
    off=target-pc; assert off%4==0 and -(1<<27)<=off<(1<<27),(hex(pc),hex(target))
    return 0x14000000 | ((off>>2)&0x3ffffff)
def bl(pc,target):
    off=target-pc; assert off%4==0 and -(1<<27)<=off<(1<<27),(hex(pc),hex(target))
    return 0x94000000 | ((off>>2)&0x3ffffff)
def bcond(pc,target,cond):
    off=target-pc; assert off%4==0 and -(1<<20)<=off<(1<<20),(hex(pc),hex(target),off)
    return 0x54000000 | (((off>>2)&0x7ffff)<<5) | cond
def cbz(pc,target,rt):
    off=target-pc; assert off%4==0 and -(1<<20)<=off<(1<<20),(hex(pc),hex(target),off)
    return 0xB4000000 | (((off>>2)&0x7ffff)<<5) | rt
def movz64(rd,imm): return 0xD2800000 | ((imm&0xffff)<<5) | rd
def movz32(rd,imm): return 0x52800000 | ((imm&0xffff)<<5) | rd
def mov_x(rd,rm): return 0xAA0003E0 | (rm<<16) | rd
def adrp(pc,target,rd):
    page_pc=pc & ~0xfff; diff=target-page_pc; assert diff%0x1000==0,(hex(pc),hex(target),hex(diff))
    imm=diff>>12; immlo=imm&3; immhi=(imm>>2)&0x7ffff
    return 0x90000000 | (immlo<<29) | (immhi<<5) | rd
def ldr64(pc,rt,rn,imm=0): return 0xF9400000 | (((imm//8)&0xfff)<<10) | (rn<<5) | rt
def str64(rt,rn,imm=0): return 0xF9000000 | (((imm//8)&0xfff)<<10) | (rn<<5) | rt
def str32(rt,rn,imm=0): return 0xB9000000 | (((imm//4)&0xfff)<<10) | (rn<<5) | rt
def cmp64(rn,rm): return 0xEB00001F | (rm<<16) | (rn<<5)
EQ=0; NE=1
assert rd32(0x4035d4)==0xD2800601, hex(rd32(0x4035d4))
CAVE=0x4108a0
w32(0x4035d4, b(0x4035d4,CAVE))
# symbolic block list: (op,args)
prog=[]
def lab(name): prog.append(('label',name))
def op(kind,*args): prog.append((kind,args))
op('movz64',1,0x30)
op('movz64',0,1)
op('bl',0x403ee0)
op('cbz_abs',0,0x403678)
op('adrp',1,0x430000)
op('ldr64',1,1,288)
op('cbz_lab',1,'use_proc')
op('ldr64',2,1,40)
op('cmp64',2,20)
op('bcond_lab',NE,'use_proc')
op('mov_x',4,1)
op('b_lab','got_q')
lab('use_proc')
op('mov_x',4,20)
lab('got_q')
op('movz32',3,3)
op('movz32',2,1)
op('str_xzr',0,0)
op('str32',3,0,8)
op('str64',19,0,24)
op('str32',2,19,48)
op('ldr64',1,4,56)
op('cbz_lab',1,'empty')
op('str64',0,1,0)
op('str64',0,4,56)
op('b_lab','after_link')
lab('empty')
op('str64',0,4,48)
op('str64',0,4,56)
lab('after_link')
op('cmp64',4,20)
op('bcond_lab',NE,'ret')
op('mov_x',0,20)
op('b_abs',0x403628)
lab('ret')
op('b_abs',0x403660)
addr={}; idx=0
for e in prog:
    if e[0]=='label': addr[e[1]]=CAVE+4*idx
    else: idx+=1
pc=CAVE; idx=0
for e in prog:
    if e[0]=='label': continue
    k=e[0]; a=e[1]
    if k=='movz64': w=movz64(a[0],a[1])
    elif k=='movz32': w=movz32(a[0],a[1])
    elif k=='mov_x': w=mov_x(a[0],a[1])
    elif k=='adrp': w=adrp(pc,a[1],a[0])
    elif k=='bl': w=bl(pc,a[0])
    elif k=='b_abs': w=b(pc,a[0])
    elif k=='b_lab': w=b(pc,addr[a[0]])
    elif k=='bcond_lab': w=bcond(pc,addr[a[1]],a[0])
    elif k=='cbz_lab': w=cbz(pc,addr[a[1]],a[0])
    elif k=='cbz_abs': w=cbz(pc,a[1],a[0])
    elif k=='ldr64': w=ldr64(pc,a[0],a[1],a[2])
    elif k=='str64': w=str64(a[0],a[1],a[2])
    elif k=='str32': w=str32(a[0],a[1],a[2])
    elif k=='str_xzr': w=str64(31,a[0],a[1])
    elif k=='cmp64': w=cmp64(a[0],a[1])
    else: raise Exception(k)
    w32(pc,w); pc+=4; idx+=1
open(DST,'wb').write(data); print('wrote',DST)
