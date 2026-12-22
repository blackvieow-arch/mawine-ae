# libsensesbinderd.so binary patches (SENSES, API 23)

The installed `libsensesbinderd.so` is a stripped ELF built from the SENSES binder daemon
(source not in this repo). Fixes are applied as binary patches (powered by capstone).

Chain:

- `libsensesbinderd.orig.so` (sha256 `75480437a55f…`) — stock binary from the AEmulator 0.2.19 APK
- `libsensesbinderd.fix2.base.so` (sha256 `58018e9cb63a8e08afdd583c64d287130ca2bcc4fe0c282fe123d6a58f13ed96`) —
  debug SIGSEGV handler + SB_BYE close/free fix + reverted serialisation patch
- `fix3`…`fix7b` — incremental fixes (see `RetroDroid-handoff.md` / git history)
- `libsensesbinderd.fix7b.so` (sha256 `a4a16b61ab6246b119c3c01a3638574c421e557291555e8cc00e19d60af52a24`)
- `libsensesbinderd.fix7c.so` (sha256 `f2ad466c04db132bcb063a8a766d3b4c1a42d283fe3dd0ec7062cec6af182d6a`) —
  fix7b + `node_work` queues W_NODE (BR_ACQUIRE) to the current sender thread so the
  JavaBBinder is ref-acquired before the sender releases it (fixes UAF in libbinder/libandroid_runtime).

Patch scripts use paths relative to this directory; place the base `.so` files here to re-run:

```
python3 patch_fix7c.py   # reads libsensesbinderd.fix7b.so, writes libsensesbinderd.fix7c.so
```
