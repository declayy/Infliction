// @category Infliction
import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.FunctionIterator;
import ghidra.program.model.address.Address;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.symbol.Symbol;
import ghidra.program.model.symbol.SourceType;
import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStreamWriter;
import java.util.List;
import java.nio.charset.StandardCharsets;

public class InflictionDecompile extends GhidraScript {
    private static String esc(String s) {
        if (s == null) return "";
        StringBuilder sb = new StringBuilder(s.length()+16);
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '\\': sb.append("\\\\"); break;
                case '"': sb.append("\\\""); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 32) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
            }
        }
        return sb.toString();
    }

    @Override
    public void run() throws Exception {
        String outPath = "C:\\Users\\Gstv\\Documents\\Default Project\\codepilot\\InflictionAnalysis\\Ghidra\\version-cea99f212af557a9\\decompiled\\page-cea99f212af557a9-0.jsonl";
        String targetName = "";
        String target = targetName.toLowerCase();
        long targetRva = -1L;
        int limit = 500;
        int offset = 0;
        DecompInterface ifc = new DecompInterface();
        ifc.openProgram(currentProgram);
        if (targetName.length() > 0 && targetRva >= 0) {
            Address address = currentProgram.getImageBase().add(targetRva);
            MemoryBlock block = currentProgram.getMemory().getBlock(address);
            if (currentProgram.getMemory().contains(address) && block != null && block.isExecute()) {
                Function targetFunction = currentProgram.getFunctionManager().getFunctionAt(address);
                if (targetFunction == null) targetFunction = currentProgram.getFunctionManager().getFunctionContaining(address);
                try {
                    if (targetFunction != null) {
                        targetFunction.setName(targetName, SourceType.USER_DEFINED);
                    } else {
                    disassemble(address);
                    createFunction(address, targetName);
                    }
                } catch (Exception ignored) {
                }
            }
        }
        if (targetName.length() > 0) {
            List<Symbol> targetSymbols = currentProgram.getSymbolTable().getGlobalSymbols(targetName);
            for (Symbol symbol : targetSymbols) {
                Address address = symbol.getAddress();
                if (!currentProgram.getMemory().contains(address)) continue;
                MemoryBlock block = currentProgram.getMemory().getBlock(address);
                if (block == null || !block.isExecute()) continue;
                Function targetFunction = currentProgram.getFunctionManager().getFunctionAt(address);
                if (targetFunction == null) targetFunction = currentProgram.getFunctionManager().getFunctionContaining(address);
                try {
                    if (targetFunction != null) {
                        targetFunction.setName(symbol.getName(), SourceType.USER_DEFINED);
                    } else {
                        disassemble(address);
                        createFunction(address, symbol.getName());
                    }
                } catch (Exception ignored) {
                }
            }
        }
        int totalFunctions = 0;
        FunctionIterator countIt = currentProgram.getFunctionManager().getFunctions(true);
        while (countIt.hasNext()) {
            Function fn = countIt.next();
            String name = fn.getName();
            if (target.length() > 0 && !name.toLowerCase().contains(target)) continue;
            totalFunctions++;
        }
        FunctionIterator it = currentProgram.getFunctionManager().getFunctions(true);
        File f = new File(outPath);
        File parent = f.getParentFile();
        if (parent != null) parent.mkdirs();
        try (OutputStreamWriter fw = new OutputStreamWriter(new FileOutputStream(f, false), StandardCharsets.UTF_8)) {
            fw.write("{\"kind\":\"meta\",\"total_functions\":" + totalFunctions
                + ",\"offset\":" + offset + ",\"limit\":" + limit + "}\n");
            fw.flush();
            int count = 0;
            int matched = 0;
            while (it.hasNext()) {
                Function fn = it.next();
                String name = fn.getName();
                if (target.length() > 0 && !name.toLowerCase().contains(target)) continue;
                if (matched < offset) { matched++; continue; }
                if (count >= limit) { matched++; continue; }
                String decomp = "";
                String decompileStatus = "failed";
                String decompileError = "";
                if (fn.isExternal()) {
                    decompileStatus = "external";
                    decompileError = "External function; implementation is outside the target binary.";
                } else {
                    try {
                        DecompileResults res = ifc.decompileFunction(fn, 60, monitor);
                        if (res != null && res.decompileCompleted() && res.getDecompiledFunction() != null) {
                            decomp = res.getDecompiledFunction().getC();
                            if (decomp.length() > 0) {
                                decompileStatus = "decompiled";
                            } else {
                                decompileStatus = "empty";
                                decompileError = "Ghidra completed without pseudocode.";
                            }
                        } else {
                            decompileError = res == null ? "No decompile result." : res.getErrorMessage();
                        }
                    } catch (Exception ex) {
                        decompileError = ex.getClass().getSimpleName() + ": " + ex.getMessage();
                    }
                }
                Function thunkTarget = fn.isThunk() ? fn.getThunkedFunction(true) : null;
                String thunkTargetName = thunkTarget == null ? "" : thunkTarget.getName();
                fw.write("{\"name\":\""); fw.write(esc(name));
                fw.write("\",\"entry\":\""); fw.write(esc(fn.getEntryPoint().toString()));
                fw.write("\",\"sig\":\""); fw.write(esc(fn.getSignature(true).getPrototypeString()));
                fw.write("\",\"is_thunk\":"); fw.write(Boolean.toString(fn.isThunk()));
                fw.write(",\"thunk_target\":\""); fw.write(esc(thunkTargetName));
                fw.write("\",\"decompile_status\":\""); fw.write(decompileStatus);
                fw.write("\",\"decompile_error\":\""); fw.write(esc(decompileError));
                fw.write("\",\"decompiled\":\""); fw.write(esc(decomp));
                fw.write("\"}\n");
                fw.flush();
                count++; matched++;
            }
        }
    }
}
