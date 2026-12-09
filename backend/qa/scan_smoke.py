import struct, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime_analysis import ProcessReader, MEM_COMMIT, MEM_PRIVATE
from scan_workflows import ScanWorkflow

class R(ProcessReader):
    def __init__(self):
        self.mem = {0x5000: struct.pack("<ii", 111, 222) + b"\0"*56,
                    0x401000: struct.pack("<Q", 0x5000) + b"\0"*56,
                    0x6000: struct.pack("<Q", 0x5000) + b"\0"*56}
    def list_processes(self): return [{"pid":1,"name":"x"}]
    def list_modules(self, pid): return [{"name":"x.exe","base":0x400000,"size":0x10000}]
    def query_regions(self, pid): return [{"base":0x5000,"size":64,"state":MEM_COMMIT,"protect":4,"type":MEM_PRIVATE},{"base":0x6000,"size":64,"state":MEM_COMMIT,"protect":4,"type":MEM_PRIVATE}]
    def read(self, pid, address, size):
        for base, raw in self.mem.items():
            if base <= address < base+len(raw):
                return raw[address-base:address-base+size]
        raise Exception("bad")

r=R(); w=ScanWorkflow()
res=w.first_scan(r,1,value_type="i32",value=222)
print(res)
sid=res["scan_id"]
r.mem[0x5000]=struct.pack("<ii",111,333)+b"\0"*56
print(w.next_scan(r,sid,mode="changed"))
print(w.resolve_chain(r,1,0x1000,[0x1000],module="x.exe"))
print(w.pointer_map(r,1,0x5000,depth=2))
