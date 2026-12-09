import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lua_bridge import LuaBridge

b = LuaBridge({"read": lambda a, n=4: "9090"})
print(b.run("local t={} for i=1,3 do t[i]=i*2 end return t[3], #t"))
print(b.run('print("hi", 42); return read(0x5000)'))
try:
    print(b.run("while true do end"))
except Exception as e:
    print(type(e).__name__, str(e)[:120])
try:
    print(b.run("return os"))
except Exception as e:
    print(type(e).__name__, str(e)[:120])
print(b.run("local s=0 for i=1,10000 do s=s+i end return s"))
