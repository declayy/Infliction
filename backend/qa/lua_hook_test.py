from lupa import LuaRuntime
l = LuaRuntime()
g = l.globals()
print(l.eval("type(debug.sethook)"))
try:
    print(l.execute(
        "local n=0 "
        "debug.sethook(function() n=n+1 if n>10 then error('budget',0) end end, '', 1) "
        "local s=0 for i=1,100000 do s=s+i end return s"
    ))
except Exception as e:
    print(type(e).__name__, e)
